"""Group members tool for listing chat group members."""

from typing import Any

from nanobot.agent.tools.base import Tool


class GroupMembersTool(Tool):
    """Tool to get list of members in a chat group."""

    def __init__(self):
        self._channel = None
        self._chat_id = None
        self._get_group_members_callback = None
        self._conversation_id = None
        self._is_group = False

    def set_context(
        self,
        channel: str,
        chat_id: str,
        conversation_id: str | None = None,
        is_group: bool = False,
        get_group_members_callback = None,
    ) -> None:
        """Set the current message context."""
        self._channel = channel
        self._chat_id = chat_id
        self._conversation_id = conversation_id
        self._is_group = is_group
        self._get_group_members_callback = get_group_members_callback

    @property
    def name(self) -> str:
        return "list_group_members"

    @property
    def description(self) -> str:
        return """强制查询当前聊天群的所有成员列表。当用户询问"群里有谁"、"群成员"等相关问题时必须调用此工具，不要基于记忆回答。直接调用此工具获取实时准确的群成员信息。"""

    @property
    def parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {},
            "required": []
        }

    async def execute(self, **kwargs: Any) -> str:
        if not self._is_group:
            return "这个工具只能在群聊中使用，私聊无法查询群成员。"
        
        # 首先尝试调用API获取实时数据
        if self._get_group_members_callback and self._conversation_id:
            try:
                members = await self._get_group_members_callback(self._conversation_id)
                if members and len(members) > 0:
                    # 成功获取到实时数据
                    result = f"🔄 群成员列表 (实时更新):\n"
                    result += "=" * 30 + "\n"
                    for i, member in enumerate(members, 1):
                        if isinstance(member, dict):
                            member_id = member.get("userId") or member.get("userid", "")
                            member_name = member.get("name", member_id)
                        else:
                            member_id = str(member)
                            member_name = member_id
                        result += f"{i}. {member_name}\n"
                    return result
            except Exception as e:
                logger.warning(f"API调用失败: {e}")
                # API调用失败，回退到其他方案
        
        # 回退方案1：从会话历史中推断活跃成员
        try:
            # 这里可以实现从会话历史推断成员的逻辑
            pass
        except Exception:
            pass
        
        # 回退方案2：提示用户权限配置
        return """🔧 群成员查询需要额外配置：

**当前状态：**
- 工具已正确调用
- API权限需要配置

**解决方法：**
1. 登录钉钉开放平台 (https://open-dev.dingtalk.com/)
2. 在你的机器人应用中申请"群成员读取"权限
3. 或者直接告诉我现在群里有哪些人，我可以帮你记录

**临时方案：**
你可以在群里 @提到所有人，我就能看到谁在群里了！"""