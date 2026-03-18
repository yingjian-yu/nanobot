"""Agent loop: the core processing engine."""

import asyncio
import json
from pathlib import Path
from typing import Any

from loguru import logger

from nanobot.bus.events import InboundMessage, OutboundMessage
from nanobot.bus.queue import MessageBus
from nanobot.providers.base import LLMProvider
from nanobot.agent.context import ContextBuilder
from nanobot.agent.tools.registry import ToolRegistry
from nanobot.agent.tools.filesystem import ReadFileTool, WriteFileTool, EditFileTool, ListDirTool
from nanobot.agent.tools.shell import ExecTool
from nanobot.agent.tools.web import WebSearchTool, WebFetchTool
from nanobot.agent.tools.message import MessageTool
from nanobot.agent.tools.group_members import GroupMembersTool
from nanobot.agent.tools.at_user import AtUserTool
from nanobot.agent.tools.spawn import SpawnTool
from nanobot.agent.tools.cron import CronTool
from nanobot.agent.subagent import SubagentManager
from nanobot.session.manager import SessionManager
from nanobot.mcp.client_manual import ManualMCPClient
from nanobot.mcp.streamable_client import StreamableHTTPMCPClient


class AgentLoop:
    """
    The agent loop is the core processing engine.
    
    It:
    1. Receives messages from the bus
    2. Builds context with history, memory, skills
    3. Calls the LLM
    4. Executes tool calls
    5. Sends responses back
    """
    
    def __init__(
        self,
        bus: MessageBus,
        provider: LLMProvider,
        workspace: Path,
        model: str | None = None,
        max_iterations: int = 20,
        brave_api_key: str | None = None,
        exec_config: "ExecToolConfig | None" = None,
        cron_service: "CronService | None" = None,
        restrict_to_workspace: bool = False,
        session_manager: SessionManager | None = None,
        search_provider: str = "brave",
        tavily_api_key: str | None = None,
        mcp_config: "MCPConfig | None" = None,
        channel_manager: Any = None,
        memory_window: int = 0,
        system_prompt: str = "",
    ):
        from nanobot.config.schema import ExecToolConfig, MCPConfig
        from nanobot.cron.service import CronService
        self.bus = bus
        self.provider = provider
        self.workspace = workspace
        self.model = model or provider.get_default_model()
        self.max_iterations = max_iterations
        self.brave_api_key = brave_api_key
        self.search_provider = search_provider
        self.tavily_api_key = tavily_api_key
        self.exec_config = exec_config or ExecToolConfig()
        self.cron_service = cron_service
        self.restrict_to_workspace = restrict_to_workspace
        self.mcp_config = mcp_config or MCPConfig()
        self.channel_manager = channel_manager  # Store channel manager for group member queries
        
        self.context = ContextBuilder(workspace, model=self.model,
                                      system_prompt=system_prompt,
                                      memory_window=memory_window)
        self.sessions = session_manager or SessionManager(workspace)
        self.tools = ToolRegistry()
        self.subagents = SubagentManager(
            provider=provider,
            workspace=workspace,
            bus=bus,
            model=self.model,
            brave_api_key=brave_api_key,
            exec_config=self.exec_config,
            restrict_to_workspace=restrict_to_workspace,
            search_provider=search_provider,
            tavily_api_key=tavily_api_key,
        )
        
        self._running = False
        self._mcp_tools_loaded = False
        self.mcp_client: ManualMCPClient | StreamableHTTPMCPClient | None = None
        self._register_default_tools()
    
    def _register_default_tools(self) -> None:
        """Register the default set of tools."""
        # File tools (restrict to workspace if configured)
        allowed_dir = self.workspace if self.restrict_to_workspace else None
        self.tools.register(ReadFileTool(allowed_dir=allowed_dir))
        self.tools.register(WriteFileTool(allowed_dir=allowed_dir))
        self.tools.register(EditFileTool(allowed_dir=allowed_dir))
        self.tools.register(ListDirTool(allowed_dir=allowed_dir))
        
        # Shell tool
        self.tools.register(ExecTool(
            working_dir=str(self.workspace),
            timeout=self.exec_config.timeout,
            restrict_to_workspace=self.restrict_to_workspace,
        ))
        
        # Web tools
        self.tools.register(WebSearchTool(
            api_key=self.brave_api_key,
            provider=self.search_provider,
            tavily_api_key=self.tavily_api_key
        ))
        self.tools.register(WebFetchTool())
        
        # Message tool
        message_tool = MessageTool(send_callback=self.bus.publish_outbound)
        self.tools.register(message_tool)

        # Group members tool
        group_members_tool = GroupMembersTool()
        self.tools.register(group_members_tool)

        # At user tool
        at_user_tool = AtUserTool(send_callback=self.bus.publish_outbound)
        self.tools.register(at_user_tool)

        # Spawn tool (for subagents)
        spawn_tool = SpawnTool(manager=self.subagents)
        self.tools.register(spawn_tool)

        # Cron tool (for scheduling)
        if self.cron_service:
            self.tools.register(CronTool(self.cron_service))
    
    async def _load_mcp_tools(self) -> None:
        """Load tools from MCP servers."""
        logger.info("[DEBUG] _load_mcp_tools() method called")
        if not self.mcp_config.enabled or not self.mcp_config.servers:
            logger.info("MCP is disabled or no servers configured")
            return

        logger.info(f"Loading {len(self.mcp_config.servers)} MCP server(s)...")

        try:
            # Check server type and create appropriate client
            first_server = self.mcp_config.servers[0]
            server_type = getattr(first_server, 'type', 'STDIO')
            
            if server_type == 'STREAMABLE_HTTP':
                self.mcp_client = StreamableHTTPMCPClient()
                logger.info("Using StreamableHTTP MCP client")
            else:
                self.mcp_client = ManualMCPClient()
                logger.info("Using STDIO MCP client")

            # Connect to servers
            for server in self.mcp_config.servers:
                try:
                    server_dict = {
                        'name': server.name,
                        'url': getattr(server, 'url', None),
                        'command': getattr(server, 'command', None),
                        'args': getattr(server, 'args', []),
                        'env': getattr(server, 'env', {}),
                        'type': getattr(server, 'type', 'STDIO'),
                        'iamToken': getattr(server, 'iamToken', None),
                        'headers': getattr(server, 'headers', None)
                    }
                    await asyncio.wait_for(
                        self.mcp_client.add_server(server_dict),
                        timeout=60.0
                    )
                except asyncio.TimeoutError:
                    logger.error(f"Timeout connecting to MCP server '{server.name}'")
                except Exception as e:
                    logger.error(f"Failed to connect to MCP server '{server.name}': {e}")

            # Get all tools from client
            all_tools = self.mcp_client.get_all_tools()

            # Create nanobot tools from MCP tools
            for tool_name, mcp_tool in all_tools.items():
                # Create a simple wrapper class
                class MCPWrapperTool:
                    def __init__(self, inner_name, inner_desc, inner_params, loop_ref):
                        self._name = inner_name
                        self._desc = inner_desc
                        self._params = inner_params
                        self._loop = loop_ref

                    @property
                    def name(self) -> str:
                        return self._name

                    @property
                    def description(self) -> str:
                        return self._desc

                    @property
                    def parameters(self) -> dict[str, Any]:
                        return self._params

                    def validate_params(self, params: dict[str, Any]) -> list[str]:
                        """Validate parameters against the tool's schema."""
                        errors = []
                        schema = self.parameters or {}
                        required = schema.get("required", [])

                        # Check required parameters
                        for param_name in required:
                            if param_name not in params:
                                errors.append(f"Missing required parameter: {param_name}")

                        # Basic type validation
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

                    async def execute(self, **kwargs: Any) -> str:
                        try:
                            result = await self._loop._call_mcp_tool(self._name, kwargs)
                            return str(result)
                        except Exception as e:
                            logger.error(f"Error executing MCP tool '{self._name}': {e}")
                            return f"Error: {e}"

                    def to_schema(self) -> dict[str, Any]:
                        """Convert tool to OpenAI function schema format."""
                        return {
                            "type": "function",
                            "function": {
                                "name": self.name,
                                "description": self.description,
                                "parameters": self.parameters,
                            }
                        }

                nanobot_tool = MCPWrapperTool(
                    inner_name=tool_name,
                    inner_desc=mcp_tool.get("description", ""),
                    inner_params=mcp_tool.get("inputSchema", {}),
                    loop_ref=self
                )
                self.tools.register(nanobot_tool)
                logger.info(f"Registered MCP tool: {tool_name}")

            logger.info(f"Successfully loaded {len(all_tools)} MCP tools")

        except Exception as e:
            logger.error(f"Failed to load MCP tools: {e}", exc_info=True)
    
    async def _call_mcp_tool(self, tool_name: str, arguments: dict):
        """Call an MCP tool."""
        try:
            result = await self.mcp_client.call_tool(tool_name, arguments)
            return result
        except Exception as e:
            logger.error(f"Error calling MCP tool '{tool_name}': {e}")
            return {"error": str(e)}
    async def run(self) -> None:
        """Run the agent loop, processing messages from the bus."""
        self._running = True
        logger.info("Agent loop started")
        
        while self._running:
            try:
                # Load MCP tools on first iteration
                if not self._mcp_tools_loaded:
                    await self._load_mcp_tools()
                    self._mcp_tools_loaded = True

                # Wait for next message
                msg = await asyncio.wait_for(
                    self.bus.consume_inbound(),
                    timeout=1.0
                )

                logger.info(f"AgentLoop received message: {msg.content[:50]}...")

                # Process it
                try:
                    response = await self._process_message(msg)
                    if response:
                        await self.bus.publish_outbound(response)
                except Exception as e:
                    logger.error(f"Error processing message: {e}")
                    # Send error response
                    await self.bus.publish_outbound(OutboundMessage(
                        channel=msg.channel,
                        chat_id=msg.chat_id,
                        content=f"Sorry, I encountered an error: {str(e)}"
                    ))
            except asyncio.TimeoutError:
                continue
    
    def stop(self) -> None:
        """Stop the agent loop."""
        self._running = False
        logger.info("Agent loop stopping")

    async def close(self) -> None:
        """Close resources and cleanup."""
        # Close MCP client
        if self.mcp_client:
            try:
                await self.mcp_client.close()
                logger.info("MCP client closed")
            except Exception as e:
                logger.warning(f"Error closing MCP client: {e}")
    
    async def _process_message(self, msg: InboundMessage) -> OutboundMessage | None:
        """
        Process a single inbound message.

        Args:
            msg: The inbound message to process.

        Returns:
            The response message, or None if no response needed.
        """
        # Handle system messages (subagent announces)
        # The chat_id contains the original "channel:chat_id" to route back to
        if msg.channel == "system":
            return await self._process_system_message(msg)

        preview = msg.content[:80] + "..." if len(msg.content) > 80 else msg.content
        logger.info(f"Processing message from {msg.channel}:{msg.sender_id}: {preview}")

        # Get or create session
        session = self.sessions.get_or_create(msg.session_key)

        # Update tool contexts
        message_tool = self.tools.get("message")
        if isinstance(message_tool, MessageTool):
            message_tool.set_context(msg.channel, msg.chat_id)

        spawn_tool = self.tools.get("spawn")
        if isinstance(spawn_tool, SpawnTool):
            spawn_tool.set_context(msg.channel, msg.chat_id)

        cron_tool = self.tools.get("cron")
        if isinstance(cron_tool, CronTool):
            cron_tool.set_context(msg.channel, msg.chat_id)

        # Set context for group members tool
        group_members_tool = self.tools.get("list_group_members")
        if isinstance(group_members_tool, GroupMembersTool):
            group_members_tool.set_context(
                channel=msg.channel,
                chat_id=msg.chat_id,
                conversation_id=msg.metadata.get("conversation_id"),
                is_group=msg.metadata.get("is_group", False),
                get_group_members_callback=getattr(self.channel_manager.get_channel(msg.channel), "get_group_members", None) if self.channel_manager else None
            )

        # Set context for at_user tool
        at_user_tool = self.tools.get("at_user")
        if isinstance(at_user_tool, AtUserTool):
            at_user_tool.set_context(
                channel=msg.channel,
                chat_id=msg.chat_id,
                conversation_id=msg.metadata.get("conversation_id"),
                is_group=msg.metadata.get("is_group", False),
            )

        # Get group members if this is a group chat
        group_members_info = None
        is_group = msg.metadata.get("is_group", False)
        conversation_id = msg.metadata.get("conversation_id")

        # Add chat type info to system prompt
        chat_type = "Group Chat" if is_group else "Private Chat"
        # Disabled group members retrieval due to API permission issues
        # if is_group and conversation_id and self.channel_manager:
        #     try:
        #         channel = self.channel_manager.get_channel(msg.channel)
        #         if channel and hasattr(channel, "get_group_members"):
        #             members = await channel.get_group_members(conversation_id)
        #             if members:
        #                 # Format member list for LLM
        #                 group_members_info = f"\n\n## Group Members (Total: {len(members)})\n"
        #                 for i, member in enumerate(members[:20], 1):  # Limit to 20 members
        #                     if isinstance(member, dict):
        #                         member_id = member.get("staffId") or member.get("userId") or member.get("userid", "")
        #                         member_name = member.get("name") or member.get("nick", member_id)
        #                     else:
        #                         member_id = str(member)
        #                         member_name = member_id
        #                     group_members_info += f"- {member_name} (ID: {member_id})\n"
        #                 if len(members) > 20:
        #                     group_members_info += f"... and {len(members) - 20} more members\n"
        #     except Exception as e:
        #         logger.warning(f"Failed to get group members: {e}")

        # Build initial messages (use get_history for LLM-formatted messages)
        messages = self.context.build_messages(
            history=session.get_history(),
            current_message=msg.content,
            media=msg.media if msg.media else None,
            channel=msg.channel,
            chat_id=msg.chat_id,
            sender_id=msg.sender_id,  # Pass sender_id to LLM context
            group_members_info=group_members_info,  # Pass group members info
            chat_type=chat_type,  # Pass chat type info
        )
        
        # Agent loop
        iteration = 0
        final_content = None
        
        # 检查是否需要强制调用群成员工具
        if "群里" in msg.content and ("谁" in msg.content or "成员" in msg.content):
            logger.info("检测到群成员查询请求，强制调用工具")
            try:
                # 直接调用群成员工具
                group_tool = self.tools.get("list_group_members")
                if group_tool and hasattr(group_tool, 'execute'):
                    result = await group_tool.execute()
                    final_content = result
                    iteration = self.max_iterations  # 跳出循环
            except Exception as e:
                logger.warning(f"强制工具调用失败: {e}")
                # 继续正常流程
        
        while iteration < self.max_iterations:
            iteration += 1
            
            # Call LLM
            response = await self.provider.chat(
                messages=messages,
                tools=self.tools.get_definitions(),
                model=self.model
            )
            
            # Handle tool calls
            if response.has_tool_calls:
                # Add assistant message with tool calls
                tool_call_dicts = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments)  # Must be JSON string
                        }
                    }
                    for tc in response.tool_calls
                ]
                messages = self.context.add_assistant_message(
                    messages, response.content, tool_call_dicts,
                    reasoning_content=response.reasoning_content,
                )
                
                # Execute tools
                for tool_call in response.tool_calls:
                    args_str = json.dumps(tool_call.arguments, ensure_ascii=False)
                    logger.info(f"Tool call: {tool_call.name}({args_str[:200]})")
                    result = await self.tools.execute(tool_call.name, tool_call.arguments)
                    # Log tool result
                    result_preview = str(result)[:500] + "..." if len(str(result)) > 500 else str(result)
                    logger.info(f"Tool result: {result_preview}")
                    messages = self.context.add_tool_result(
                        messages, tool_call.id, tool_call.name, result
                    )
            else:
                # No tool calls, we're done
                final_content = response.content
                break
        
        if final_content is None:
            final_content = "I've completed processing but have no response to give."
        
        # Log response preview
        preview = final_content[:120] + "..." if len(final_content) > 120 else final_content
        logger.info(f"Response to {msg.channel}:{msg.sender_id}: {preview}")
        
        # Save to session
        session.add_message("user", msg.content)
        session.add_message("assistant", final_content)
        self.sessions.save(session)
        
        return OutboundMessage(
            channel=msg.channel,
            chat_id=msg.chat_id,
            content=final_content,
            metadata=msg.metadata or {},  # Pass through for channel-specific needs (e.g. Slack thread_ts)
        )
    
    async def _process_system_message(self, msg: InboundMessage) -> OutboundMessage | None:
        """
        Process a system message (e.g., subagent announce).
        
        The chat_id field contains "original_channel:original_chat_id" to route
        the response back to the correct destination.
        """
        logger.info(f"Processing system message from {msg.sender_id}")
        
        # Parse origin from chat_id (format: "channel:chat_id")
        if ":" in msg.chat_id:
            parts = msg.chat_id.split(":", 1)
            origin_channel = parts[0]
            origin_chat_id = parts[1]
        else:
            # Fallback
            origin_channel = "cli"
            origin_chat_id = msg.chat_id
        
        # Use the origin session for context
        session_key = f"{origin_channel}:{origin_chat_id}"
        session = self.sessions.get_or_create(session_key)
        
        # Update tool contexts
        message_tool = self.tools.get("message")
        if isinstance(message_tool, MessageTool):
            message_tool.set_context(origin_channel, origin_chat_id)
        
        spawn_tool = self.tools.get("spawn")
        if isinstance(spawn_tool, SpawnTool):
            spawn_tool.set_context(origin_channel, origin_chat_id)
        
        cron_tool = self.tools.get("cron")
        if isinstance(cron_tool, CronTool):
            cron_tool.set_context(origin_channel, origin_chat_id)
        
        # Build messages with the announce content
        messages = self.context.build_messages(
            history=session.get_history(),
            current_message=msg.content,
            channel=origin_channel,
            chat_id=origin_chat_id,
        )
        
        # Agent loop (limited for announce handling)
        iteration = 0
        final_content = None
        
        while iteration < self.max_iterations:
            iteration += 1
            
            response = await self.provider.chat(
                messages=messages,
                tools=self.tools.get_definitions(),
                model=self.model
            )
            
            if response.has_tool_calls:
                tool_call_dicts = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.name,
                            "arguments": json.dumps(tc.arguments)
                        }
                    }
                    for tc in response.tool_calls
                ]
                messages = self.context.add_assistant_message(
                    messages, response.content, tool_call_dicts,
                    reasoning_content=response.reasoning_content,
                )
                
                for tool_call in response.tool_calls:
                    args_str = json.dumps(tool_call.arguments, ensure_ascii=False)
                    logger.info(f"Tool call: {tool_call.name}({args_str[:200]})")
                    result = await self.tools.execute(tool_call.name, tool_call.arguments)
                    # Log tool result
                    result_preview = str(result)[:500] + "..." if len(str(result)) > 500 else str(result)
                    logger.info(f"Tool result: {result_preview}")
                    messages = self.context.add_tool_result(
                        messages, tool_call.id, tool_call.name, result
                    )
            else:
                final_content = response.content
                break
        
        if final_content is None:
            final_content = "Background task completed."
        
        # Save to session (mark as system message in history)
        session.add_message("user", f"[System: {msg.sender_id}] {msg.content}")
        session.add_message("assistant", final_content)
        self.sessions.save(session)
        
        return OutboundMessage(
            channel=origin_channel,
            chat_id=origin_chat_id,
            content=final_content
        )
    
    async def process_direct(
        self,
        content: str,
        session_key: str = "cli:direct",
        channel: str = "cli",
        chat_id: str = "direct",
    ) -> str:
        """
        Process a message directly (for CLI or cron usage).
        
        Args:
            content: The message content.
            session_key: Session identifier.
            channel: Source channel (for context).
            chat_id: Source chat ID (for context).
        
        Returns:
            The agent's response.
        """
        if not self._mcp_tools_loaded:
            await self._load_mcp_tools()
            self._mcp_tools_loaded = True

        msg = InboundMessage(
            channel=channel,
            sender_id="user",
            chat_id=chat_id,
            content=content
        )
        
        response = await self._process_message(msg)
        return response.content if response else ""
