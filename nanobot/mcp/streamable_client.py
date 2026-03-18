"""
StreamableHTTP MCP Client for Nanobot

This module implements an MCP client that uses utoo-proxy to handle IAM authentication
for Alipay internal MCP services.
"""

import asyncio
import json
import logging
from typing import Any

logger = logging.getLogger(__name__)


class StreamableHTTPMCPClient:
    """MCP client using utoo-proxy for authentication."""

    def __init__(self):
        self.servers: dict[str, Any] = {}
        self.tools: dict[str, Any] = {}
        # Per-server process tracking
        self._processes: dict[str, Any] = {}
        # Tool name → server name mapping
        self._tool_to_server: dict[str, str] = {}
        self.utoo_proxy_path = "/Users/yuyingjian/.utoo-proxy/utoo-proxy"

    async def add_server(self, config: dict):
        """Add a server configuration."""
        name = config.get("name", "unknown")
        url = config.get("url")

        logger.info(f"[DEBUG] StreamableHTTPMCPClient.add_server() called for '{name}'")
        logger.info(f"[DEBUG] URL: {url}")

        if not url:
            logger.error(f"No URL provided for MCP server '{name}'")
            return

        # Store server config for later use
        self.servers[name] = config

        try:
            # Use utoo-proxy to handle IAM authentication
            logger.info(f"[DEBUG] Starting utoo-proxy for URL: {url}")

            # Prepare utoo-proxy command
            transport_type = config.get("type", "STREAMABLE_HTTP")
            utoo_cmd = [
                self.utoo_proxy_path,
                url,
                "-t", transport_type,
                "-l", "debug"
            ]

            logger.info(f"[DEBUG] Running command: {' '.join(utoo_cmd)}")

            # Create subprocess for utoo-proxy
            proc = await asyncio.create_subprocess_exec(
                *utoo_cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE
            )

            logger.info(f"[DEBUG] utoo-proxy started with PID: {proc.pid} for server '{name}'")

            # Store the process per server name
            self._processes[name] = proc

            # Send initialize request
            initialize_request_dict = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {
                        "roots": {"listChanged": True}
                    },
                    "clientInfo": {
                        "name": "nanobot",
                        "version": "1.0.0"
                    }
                }
            }

            # Send request
            request_line = json.dumps(initialize_request_dict) + "\n"
            proc.stdin.write(request_line.encode())
            await proc.stdin.drain()
            logger.info(f"[DEBUG] Sent initialize request")

            # Wait for response
            try:
                response_line = await asyncio.wait_for(
                    proc.stdout.readline(),
                    timeout=30.0
                )
                if not response_line:
                    raise RuntimeError("utoo-proxy closed connection")

                response = json.loads(response_line.decode())
                logger.info(f"[DEBUG] Received initialize response")

                if "error" in response:
                    raise RuntimeError(f"MCP Error: {response['error']}")

                # Send initialized notification
                initialized_notification_dict = {
                    "jsonrpc": "2.0",
                    "method": "notifications/initialized"
                }
                notification_line = json.dumps(initialized_notification_dict) + "\n"
                proc.stdin.write(notification_line.encode())
                await proc.stdin.drain()

                await asyncio.sleep(0.1)

                # Request tools list
                tools_request_dict = {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/list"
                }
                tools_request_line = json.dumps(tools_request_dict) + "\n"
                proc.stdin.write(tools_request_line.encode())
                await proc.stdin.drain()

                logger.info(f"[DEBUG] Sent tools/list request")

                # Wait for tools response
                tools_response_line = await asyncio.wait_for(
                    proc.stdout.readline(),
                    timeout=30.0
                )
                if not tools_response_line:
                    raise RuntimeError("utoo-proxy closed connection")

                tools_response = json.loads(tools_response_line.decode())
                logger.info(f"[DEBUG] Received tools response")

                if "error" in tools_response:
                    raise RuntimeError(f"MCP Error: {tools_response['error']}")

                # Extract tools
                result = tools_response.get("result", {})
                tools_data = result.get("tools", [])

                for tool_dict in tools_data:
                    tool_name = tool_dict.get("name")
                    if tool_name:
                        self.tools[tool_name] = tool_dict
                        self._tool_to_server[tool_name] = name
                        logger.info(f"Loaded MCP tool: {tool_name} (from server '{name}')")

                logger.info(f"Successfully loaded {len(tools_data)} tools from MCP server '{name}'")

            except asyncio.TimeoutError:
                logger.error(f"Timeout connecting to MCP server '{name}'")
                if name in self._processes:
                    self._processes[name].terminate()
                    await self._processes[name].wait()
                    del self._processes[name]
                raise

        except Exception as e:
            logger.error(f"Error connecting to MCP server '{name}': {e}", exc_info=True)
            raise

    async def call_tool(self, tool_name: str, arguments: dict) -> str:
        """Call a tool on the MCP server."""
        if tool_name not in self.tools:
            raise ValueError(f"Tool '{tool_name}' not found. Available: {list(self.tools.keys())}")

        # Look up which server owns this tool
        server_name = self._tool_to_server.get(tool_name)
        if not server_name:
            raise RuntimeError(f"Cannot find server for tool '{tool_name}'")

        proc = self._processes.get(server_name)
        if not proc:
            raise RuntimeError(f"No process found for server '{server_name}'")

        logger.info(f"[DEBUG] Calling tool '{tool_name}' via server '{server_name}' (pid={proc.pid})")

        try:
            # Create tool call request
            tool_call_request_dict = {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": tool_name,
                    "arguments": arguments
                }
            }

            request_line = json.dumps(tool_call_request_dict) + "\n"
            proc.stdin.write(request_line.encode())
            await proc.stdin.drain()

            logger.info(f"[DEBUG] Sent tool call request for '{tool_name}'")

            # Wait for response
            response_line = await asyncio.wait_for(
                proc.stdout.readline(),
                timeout=30.0
            )
            if not response_line:
                raise RuntimeError("utoo-proxy closed connection")

            response = json.loads(response_line.decode())
            logger.info(f"[DEBUG] Received tool call response")

            if "error" in response:
                error_msg = response['error'].get('message', str(response['error']))
                raise RuntimeError(f"MCP Tool Error: {error_msg}")

            # Extract result
            result_str = ""
            result = response.get("result", {})
            if "content" in result:
                content_parts = []
                for content_item in result["content"]:
                    if isinstance(content_item, dict):
                        if "text" in content_item:
                            content_parts.append(content_item["text"])
                        elif "data" in content_item:
                            content_parts.append(str(content_item["data"]))
                        else:
                            content_parts.append(str(content_item))
                    else:
                        content_parts.append(str(content_item))
                result_str = "\n".join(content_parts)
            else:
                result_str = str(result)

            return result_str or "Tool executed successfully"

        except asyncio.TimeoutError:
            logger.error(f"Timeout calling MCP tool '{tool_name}'")
            raise
        except Exception as e:
            logger.error(f"Error calling MCP tool '{tool_name}': {e}", exc_info=True)
            raise

    def get_all_tools(self) -> dict[str, Any]:
        """Get all available tools."""
        return self.tools.copy()

    async def close(self):
        """Close all server connections."""
        for name, proc in list(self._processes.items()):
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
        self._processes.clear()
