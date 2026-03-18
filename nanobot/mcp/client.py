"""MCP client for nanobot.

This module provides MCP (Model Context Protocol) client functionality
to connect to external MCP servers and use their tools, resources, and prompts.
"""

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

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


class MCPClient:
    """MCP client for nanobot.

    Manages connections to multiple MCP servers and provides
    methods to interact with their tools, resources, and prompts.
    """

    def __init__(self):
        self._sessions: dict[str, ClientSession] = {}
        self._server_configs: dict[str, MCPServerConfig] = {}
        self._tools_cache: dict[str, list[dict[str, Any]]] = {}
        self._resources_cache: dict[str, list[dict[str, Any]]] = {}
        self._prompts_cache: dict[str, list[dict[str, Any]]] = {}
        self._streams: dict[str, tuple[Any, Any]] = {}  # Store streams to keep connections alive
        self._contexts: dict[str, Any] = {}  # Store context managers to keep them alive

    async def add_server(self, config: MCPServerConfig) -> None:
        """Add and connect to an MCP server.

        Args:
            config: Server configuration.
        """
        self._server_configs[config.name] = config

        # Create server parameters
        server_params = StdioServerParameters(
            command=config.command,
            args=config.args,
            env=config.env,
        )

        try:
            logger.info(f"Connecting to MCP server '{config.name}' with command: {config.command}")
            
            # Connect to server using proper async context manager
            # Store the context manager to keep streams alive
            client_context = stdio_client(server_params)
            logger.info(f"Starting stdio_client for '{config.name}'...")
            read_stream, write_stream = await client_context.__aenter__()
            self._contexts[config.name] = client_context  # Keep context alive
            logger.info(f"Streams connected for '{config.name}'")

            # Create and initialize session with timeout
            session = ClientSession(read_stream, write_stream)
            logger.info(f"Initializing MCP session for '{config.name}'...")
            await asyncio.wait_for(session.initialize(), timeout=60.0)
            logger.info(f"MCP session initialized for '{config.name}'")

            # Store streams and session
            self._streams[config.name] = (read_stream, write_stream)
            self._sessions[config.name] = session

            # Cache available tools, resources, and prompts with timeout
            logger.info(f"Listing tools for '{config.name}'...")
            tools = await asyncio.wait_for(session.list_tools(), timeout=30.0)
            self._tools_cache[config.name] = tools
            logger.info(f"Connected to MCP server '{config.name}' with {len(tools)} tools")

        except asyncio.TimeoutError:
            logger.error(f"Timeout connecting to MCP server '{config.name}'")
            raise
        except Exception as e:
            logger.error(f"Failed to connect to MCP server '{config.name}': {e}")
            # Clean up if connection failed
            if config.name in self._contexts:
                try:
                    await self._contexts[config.name].__aexit__(None, None, None)
                except Exception:
                    pass
                del self._contexts[config.name]
            raise

    async def call_tool(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> str:
        """Call a tool on an MCP server.

        Args:
            server_name: Name of the MCP server.
            tool_name: Name of the tool to call.
            arguments: Arguments to pass to the tool.

        Returns:
            Tool execution result as string.

        Raises:
            ValueError: If server or tool not found.
        """
        if server_name not in self._sessions:
            raise ValueError(f"Server '{server_name}' not connected")

        session = self._sessions[server_name]

        # Verify tool exists
        tools = self._tools_cache.get(server_name, [])
        tool_names = [tool["name"] for tool in tools]
        if tool_name not in tool_names:
            raise ValueError(f"Tool '{tool_name}' not found in server '{server_name}'. Available: {tool_names}")

        # Call the tool
        result = await session.call_tool(tool_name, arguments)

        # Format result
        if hasattr(result, "content"):
            # MCP result format
            content_parts = []
            for content_item in result.content:
                if hasattr(content_item, "text"):
                    content_parts.append(content_item.text)
                elif hasattr(content_item, "data"):
                    content_parts.append(json.dumps(content_item.data))
                else:
                    content_parts.append(str(content_item))
            return "\n".join(content_parts)
        else:
            return str(result)

    async def list_tools(self, server_name: str) -> list[dict[str, Any]]:
        """List available tools from an MCP server.

        Args:
            server_name: Name of the MCP server.

        Returns:
            List of tool definitions.
        """
        if server_name not in self._sessions:
            raise ValueError(f"Server '{server_name}' not connected")

        return self._tools_cache.get(server_name, [])

    async def list_resources(self, server_name: str) -> list[dict[str, Any]]:
        """List available resources from an MCP server.

        Args:
            server_name: Name of the MCP server.

        Returns:
            List of resource definitions.
        """
        if server_name not in self._sessions:
            raise ValueError(f"Server '{server_name}' not connected")

        return self._resources_cache.get(server_name, [])

    async def list_prompts(self, server_name: str) -> list[dict[str, Any]]:
        """List available prompts from an MCP server.

        Args:
            server_name: Name of the MCP server.

        Returns:
            List of prompt definitions.
        """
        if server_name not in self._sessions:
            raise ValueError(f"Server '{server_name}' not connected")

        return self._prompts_cache.get(server_name, [])

    def get_all_tools(self) -> dict[str, list[dict[str, Any]]]:
        """Get all tools from all connected servers.

        Returns:
            Dictionary mapping server names to their tool lists.
        """
        return self._tools_cache.copy()

    async def close(self) -> None:
        """Close all MCP server connections."""
        # Close all sessions
        for session in self._sessions.values():
            try:
                await session.close()
            except Exception as e:
                logger.warning(f"Error closing MCP session: {e}")

        # Close all context managers
        for context in self._contexts.values():
            try:
                await context.__aexit__(None, None, None)
            except Exception as e:
                logger.warning(f"Error closing MCP context: {e}")

        self._sessions.clear()
        self._tools_cache.clear()
        self._resources_cache.clear()
        self._prompts_cache.clear()
        self._contexts.clear()


@asynccontextmanager
async def mcp_client_context(servers: list[MCPServerConfig]) -> AsyncIterator[MCPClient]:
    """Context manager for MCP client with automatic cleanup.

    Args:
        servers: List of server configurations to connect to.

    Yields:
        MCPClient instance with all servers connected.
    """
    client = MCPClient()

    try:
        # Connect to all servers
        for config in servers:
            await client.add_server(config)

        yield client
    finally:
        await client.close()


# Global MCP client instance
_mcp_client: MCPClient | None = None


def get_mcp_client() -> MCPClient | None:
    """Get the global MCP client instance.

    Returns:
        MCPClient instance or None if not initialized.
    """
    return _mcp_client


def set_mcp_client(client: MCPClient) -> None:
    """Set the global MCP client instance.

    Args:
        client: MCPClient instance to set as global.
    """
    global _mcp_client
    _mcp_client = client
