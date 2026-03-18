"""MCP tool integration for nanobot.

This module provides a Tool class that wraps MCP server tools,
making them available to the nanobot agent.
"""

import json
import logging
from typing import Any

from pydantic import BaseModel

from nanobot.agent.tools.base import Tool
from nanobot.mcp.client_manual import ManualMCPClient

logger = logging.getLogger(__name__)


class MCPToolConfig(BaseModel):
    """Configuration for an MCP tool."""

    server_name: str
    tool_name: str
    description: str
    parameters_schema: dict[str, Any]


class MCPTool(Tool):
    """Tool that wraps an MCP server tool."""

    def __init__(self, config: MCPToolConfig):
        super().__init__(
            name=f"mcp__{config.server_name}__{config.tool_name}",
            description=config.description,
        )
        self.config = config

    def validate_params(self, params: dict[str, Any]) -> list[str]:
        """Validate parameters against the tool's schema.

        Args:
            params: Parameters to validate.

        Returns:
            List of validation error messages (empty if valid).
        """
        errors = []

        # Check required parameters
        schema = self.config.parameters_schema
        required = schema.get("required", [])

        for param_name in required:
            if param_name not in params:
                errors.append(f"Missing required parameter: {param_name}")

        # Check parameter types (basic validation)
        properties = schema.get("properties", {})
        for param_name, param_value in params.items():
            if param_name in properties:
                param_schema = properties[param_name]
                param_type = param_schema.get("type")

                if param_type == "string" and not isinstance(param_value, str):
                    errors.append(f"Parameter '{param_name}' should be a string")
                elif param_type == "number" and not isinstance(param_value, (int, float)):
                    errors.append(f"Parameter '{param_name}' should be a number")
                elif param_type == "integer" and not isinstance(param_value, int):
                    errors.append(f"Parameter '{param_name}' should be an integer")
                elif param_type == "boolean" and not isinstance(param_value, bool):
                    errors.append(f"Parameter '{param_name}' should be a boolean")
                elif param_type == "array" and not isinstance(param_value, list):
                    errors.append(f"Parameter '{param_name}' should be an array")

        return errors

    def __init__(self, config: MCPToolConfig, client=None):
        super().__init__(
            name=f"mcp__{config.server_name}__{config.tool_name}",
            description=config.description,
        )
        self.config = config
        self._mcp_client = client

    async def execute(self, **params) -> str:
        """Execute the MCP tool.

        Args:
            **params: Tool parameters.

        Returns:
            Tool execution result.

        Raises:
            RuntimeError: If MCP client is not initialized.
        """
        if self._mcp_client is None:
            raise RuntimeError("MCP client not initialized")
        client = self._mcp_client

        try:
            result = await client.call_tool(
                server_name=self.config.server_name,
                tool_name=self.config.tool_name,
                arguments=params,
            )
            return result
        except Exception as e:
            logger.error(f"Error calling MCP tool {self.name}: {e}")
            raise

    def to_schema(self) -> dict[str, Any]:
        """Convert tool to OpenAI tool schema format.

        Returns:
            Tool schema dictionary.
        """
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.config.parameters_schema,
            },
        }


async def create_mcp_tools_from_client(client) -> list[MCPTool]:
    """Create MCP tool wrappers from all connected servers.

    Args:
        client: ManualMCPClient instance.

    Returns:
        List of MCPTool instances.
    """
    tools = []

    all_tools = client.get_all_tools()
    for server_name, tool_list in all_tools.items():
        for tool_def in tool_list:
            # Convert MCP tool definition to our config format
            config = MCPToolConfig(
                server_name=server_name,
                tool_name=tool_def["name"],
                description=tool_def.get("description", ""),
                parameters_schema=tool_def.get("inputSchema", {}),
            )
            tools.append(MCPTool(config, client=client))

    return tools