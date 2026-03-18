"""Tool for @mentioning users in group chats."""

from typing import Any, Callable, Awaitable

from nanobot.agent.tools.base import Tool
from nanobot.bus.events import OutboundMessage


class AtUserTool(Tool):
    """Tool to @mention specific users in a group chat."""
    
    def __init__(
        self,
        send_callback: Callable[[OutboundMessage], Awaitable[None]] | None = None,
        default_channel: str = "",
        default_chat_id: str = "",
        default_conversation_id: str = "",
        is_group: bool = False,
    ):
        self._send_callback = send_callback
        self._default_channel = default_channel
        self._default_chat_id = default_chat_id
        self._default_conversation_id = default_conversation_id
        self._is_group = is_group
    
    def set_context(
        self,
        channel: str,
        chat_id: str,
        conversation_id: str | None = None,
        is_group: bool = False,
    ) -> None:
        """Set the current message context."""
        self._default_channel = channel
        self._default_chat_id = chat_id
        self._default_conversation_id = conversation_id or ""
        self._is_group = is_group
    
    def set_send_callback(self, callback: Callable[[OutboundMessage], Awaitable[None]]) -> None:
        """Set the callback for sending messages."""
        self._send_callback = callback
    
    @property
    def name(self) -> str:
        return "at_user"
    
    @property
    def description(self) -> str:
        return """在群聊中艾特(@)指定用户。使用场景：
- 需要引起特定用户的注意
- 回复特定用户的问题
- 通知特定用户

参数：
- user_ids: 要艾特的用户ID列表（钉钉的staffId）
- message: 要发送的消息内容

注意：这个工具只能在群聊中使用，私聊无效。"""
    
    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "user_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "要艾特的用户ID列表（钉钉staffId）"
                },
                "message": {
                    "type": "string",
                    "description": "要发送的消息内容"
                }
            },
            "required": ["user_ids", "message"]
        }
    
    async def execute(
        self,
        user_ids: list[str],
        message: str,
        **kwargs: Any
    ) -> str:
        if not self._is_group:
            return "错误：艾特功能只能在群聊中使用，私聊无法艾特用户。"
        
        if not self._send_callback:
            return "错误：消息发送功能未配置"
        
        if not user_ids:
            return "错误：请提供要艾特的用户ID"
        
        msg = OutboundMessage(
            channel=self._default_channel,
            chat_id=self._default_chat_id,
            content=message,
            at_user_ids=user_ids,
            metadata={
                "conversation_id": self._default_conversation_id,
                "is_group": True,
            }
        )
        
        try:
            await self._send_callback(msg)
            return f"已发送消息并艾特用户: {user_ids}"
        except Exception as e:
            return f"艾特发送失败: {str(e)}"
