"""手动实现的 MCP 客户端 - 避免使用 stdio_client"""
import asyncio
import json
import logging
from typing import Any, AsyncIterator

logger = logging.getLogger(__name__)


class MCPServerConfig:
    """Configuration for a single MCP server."""

    def __init__(
        self,
        name: str,
        command: str,
        args: list[str],
        env: dict[str, str] | None = None,
    ):
        self.name = name
        self.command = command
        self.args = args
        self.env = env or {}


class ManualMCPClient:
    """手动实现的 MCP 客户端."""

    def __init__(self):
        self._sessions: dict[str, Any] = {}  # server_name -> process
        self._server_configs: dict[str, MCPServerConfig] = {}
        self._tools_cache: dict[str, list[dict[str, Any]]] = {}
        self._next_id = 1

    async def _send_request(self, process: asyncio.subprocess.Process, request: dict, timeout: float = 30.0) -> dict:
        """发送 JSON-RPC 请求并返回响应"""
        request["jsonrpc"] = "2.0"
        if "id" not in request:
            request["id"] = self._next_id
            self._next_id += 1
        
        # 发送请求
        process.stdin.write((json.dumps(request) + "\n").encode())
        await process.stdin.drain()
        
        # 读取响应
        response_line = await asyncio.wait_for(process.stdout.readline(), timeout=timeout)
        response = json.loads(response_line.decode())
        
        if "error" in response:
            raise Exception(f"MCP Error: {response['error']}")
        
        return response

    async def add_server(self, config: MCPServerConfig) -> None:
        """添加并连接到 MCP 服务器"""
        print(f"[DEBUG] ManualMCPClient.add_server() called for '{config.name}'")
        self._server_configs[config.name] = config

        try:
            logger.info(f"Connecting to MCP server '{config.name}' with command: {config.command} {' '.join(config.args)}")

            # 创建子进程
            env = config.env if config.env else {}
            proc = await asyncio.create_subprocess_exec(
                config.command,
                *config.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env
            )

            logger.info(f"Process started: PID={proc.pid} for '{config.name}'")

            # 发送 initialize 请求
            init_request = {
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {
                        "roots": {"listChanged": True}
                    },
                    "implementation": {
                        "name": "nanobot",
                        "version": "1.0.0"
                    },
                    "clientInfo": {
                        "name": "nanobot",
                        "version": "1.0.0"
                    }
                }
            }
            
            logger.info(f"Initializing MCP session for '{config.name}'...")
            init_response = await asyncio.wait_for(
                self._send_request(proc, init_request, timeout=60.0),
                timeout=60.0
            )
            
            logger.info(f"MCP session initialized for '{config.name}'")
            server_info = init_response.get('result', {}).get('serverInfo', {})
            logger.info(f"Server: {server_info.get('name')} v{server_info.get('version')}")

            # 发送 initialized 通知
            initialized_notification = {
                "method": "notifications/initialized"
            }
            proc.stdin.write((json.dumps(initialized_notification) + "\n").encode())
            await proc.stdin.drain()

            # 请求工具列表
            tools_request = {
                "method": "tools/list"
            }
            
            logger.info(f"Listing tools for '{config.name}'...")
            tools_response = await asyncio.wait_for(
                self._send_request(proc, tools_request, timeout=30.0),
                timeout=30.0
            )
            
            tools = tools_response.get('result', {}).get('tools', [])
            self._tools_cache[config.name] = tools
            
            # 存储进程
            self._sessions[config.name] = proc
            
            logger.info(f"Connected to MCP server '{config.name}' with {len(tools)} tools")

        except asyncio.TimeoutError:
            logger.error(f"Timeout connecting to MCP server '{config.name}'")
            if config.name in self._sessions:
                proc = self._sessions[config.name]
                proc.terminate()
                await proc.wait()
                del self._sessions[config.name]
            raise
        except Exception as e:
            logger.error(f"Failed to connect to MCP server '{config.name}': {e}", exc_info=True)
            if config.name in self._sessions:
                proc = self._sessions[config.name]
                proc.terminate()
                await proc.wait()
                del self._sessions[config.name]
            raise

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> str:
        """调用 MCP 工具"""
        if server_name not in self._sessions:
            raise ValueError(f"Server '{server_name}' not connected")

        proc = self._sessions[server_name]

        # 验证工具存在
        tools = self._tools_cache.get(server_name, [])
        tool_names = [tool.get("name") for tool in tools]
        if tool_name not in tool_names:
            raise ValueError(f"Tool '{tool_name}' not found in server '{server_name}'. Available: {tool_names}")

        # 调用工具
        call_request = {
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": arguments
            }
        }

        response = await self._send_request(proc, call_request, timeout=30.0)
        
        # 格式化结果
        result = response.get('result', {})
        if isinstance(result, dict) and 'content' in result:
            content_parts = []
            for content_item in result['content']:
                if isinstance(content_item, dict):
                    if 'text' in content_item:
                        content_parts.append(content_item['text'])
                    elif 'data' in content_item:
                        content_parts.append(json.dumps(content_item['data']))
                    else:
                        content_parts.append(str(content_item))
                else:
                    content_parts.append(str(content_item))
            return "\n".join(content_parts)
        else:
            return str(result)

    async def list_tools(self, server_name: str) -> list[dict[str, Any]]:
        """列出可用工具"""
        if server_name not in self._sessions:
            raise ValueError(f"Server '{server_name}' not connected")
        return self._tools_cache.get(server_name, [])

    async def list_resources(self, server_name: str) -> list[dict[str, Any]]:
        """列出可用资源（未实现）"""
        if server_name not in self._sessions:
            raise ValueError(f"Server '{server_name}' not connected")
        return []

    async def list_prompts(self, server_name: str) -> list[dict[str, Any]]:
        """列出可用提示（未实现）"""
        if server_name not in self._sessions:
            raise ValueError(f"Server '{server_name}' not connected")
        return []

    def get_all_tools(self) -> dict[str, list[dict[str, Any]]]:
        """获取所有工具"""
        return self._tools_cache.copy()

    async def close(self) -> None:
        """关闭所有连接"""
        for name, proc in self._sessions.items():
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception as e:
                logger.warning(f"Error closing MCP server '{name}': {e}")
                try:
                    proc.kill()
                    await proc.wait()
                except:
                    pass

        self._sessions.clear()
        self._tools_cache.clear()
