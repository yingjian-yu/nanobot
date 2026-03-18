"""DingTalk/DingDing channel implementation using Stream Mode."""

import asyncio
import json
import re
import time
from typing import Any

from loguru import logger
import httpx

from nanobot.bus.events import OutboundMessage
from nanobot.bus.queue import MessageBus
from nanobot.channels.base import BaseChannel
from nanobot.config.schema import DingTalkConfig

try:
    from dingtalk_stream import (
        DingTalkStreamClient,
        Credential,
        ChatbotHandler,
        CallbackMessage,
        AckMessage,
        EventHandler,
        EventMessage,
    )
    from dingtalk_stream.chatbot import ChatbotMessage

    DINGTALK_AVAILABLE = True
except ImportError:
    DINGTALK_AVAILABLE = False
    # Fallback so class definitions don't crash at module level
    ChatbotHandler = object  # type: ignore[assignment,misc]
    EventHandler = object  # type: ignore[assignment,misc]
    CallbackMessage = None  # type: ignore[assignment,misc]
    AckMessage = None  # type: ignore[assignment,misc]
    ChatbotMessage = None  # type: ignore[assignment,misc]
    EventMessage = None  # type: ignore[assignment,misc]


def markdown_to_text(markdown: str) -> str:
    """Convert markdown text to plain text."""
    if not markdown:
        return ""
    # Remove markdown headers
    text = re.sub(r'^#{1,6}\s+', '', markdown, flags=re.MULTILINE)
    # Remove bold/italic markers
    text = re.sub(r'\*\*([^*]+)\*\*', r'\1', text)  # **bold**
    text = re.sub(r'\*([^*]+)\*', r'\1', text)  # *italic*
    text = re.sub(r'__([^_]+)__', r'\1', text)  # __bold__
    text = re.sub(r'_([^_]+)_', r'\1', text)  # _italic_
    # Remove inline code
    text = re.sub(r'`([^`]+)`', r'\1', text)
    # Remove links but keep text
    text = re.sub(r'\[([^\]]+)\]\([^\)]+\)', r'\1', text)
    # Remove horizontal rules
    text = re.sub(r'^---+\s*$', '', text, flags=re.MULTILINE)
    text = re.sub(r'^\*\*\*\s*$', '', text, flags=re.MULTILINE)
    # Remove list markers
    text = re.sub(r'^\s*[-*+]\s+', '', text, flags=re.MULTILINE)
    text = re.sub(r'^\s*\d+\.\s+', '', text, flags=re.MULTILINE)
    # Clean up extra whitespace
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


class NanobotDingTalkHandler(ChatbotHandler):
    """
    Standard DingTalk Stream SDK Chatbot Handler.
    Parses incoming messages and forwards them to the Nanobot channel.
    """

    def __init__(self, channel: "DingTalkChannel"):
        super().__init__()
        self.channel = channel

    async def process(self, message: CallbackMessage):
        """Process incoming stream message."""
        try:
            # Parse using SDK's ChatbotMessage for robust handling
            chatbot_msg = ChatbotMessage.from_dict(message.data)
            logger.info(f"[DEBUG] raw message.data: {message.data}")

            # Extract text content; fall back to raw dict if SDK object is empty
            content = ""
            if chatbot_msg.text:
                content = chatbot_msg.text.content.strip()
            if not content:
                content = message.data.get("text", {}).get("content", "").strip()

            if not content:
                logger.warning(
                    f"Received empty or unsupported message type: {chatbot_msg.message_type}"
                )
                return AckMessage.STATUS_OK, "OK"

            sender_id = chatbot_msg.sender_staff_id or chatbot_msg.sender_id
            sender_name = chatbot_msg.sender_nick or "Unknown"
            conversation_id = getattr(chatbot_msg, 'conversation_id', None) or message.data.get("conversationId")
            # conversationType: "1" = private chat, "2" = group chat
            conversation_type = getattr(chatbot_msg, 'conversation_type', None) or message.data.get("conversationType")
            is_group = conversation_type == "2"

            logger.info(f"Received DingTalk message from {sender_name} ({sender_id}) in conversation {conversation_id} (type={conversation_type}, is_group={is_group}): {content}")

            # Forward to Nanobot via _on_message (non-blocking).
            # Store reference to prevent GC before task completes.
            # Pass conversation_id and is_group to support group chat replies
            task = asyncio.create_task(
                self.channel._on_message(content, sender_id, sender_name, conversation_id, is_group)
            )
            self.channel._background_tasks.add(task)
            task.add_done_callback(self.channel._background_tasks.discard)

            return AckMessage.STATUS_OK, "OK"

        except Exception as e:
            logger.error(f"Error processing DingTalk message: {e}")
            # Return OK to avoid retry loop from DingTalk server
            return AckMessage.STATUS_OK, "Error"


class NanobotEventHandler(EventHandler):
    """
    DingTalk Stream SDK Event Handler.
    Handles events like member join/leave group, etc.
    """

    def __init__(self, channel: "DingTalkChannel"):
        super().__init__()
        self.channel = channel

    async def process(self, message: CallbackMessage):
        """Process incoming event message."""
        try:
            event_type = message.headers.get("eventType", "")
            event_data = message.data

            logger.info(f"Received DingTalk event: {event_type}, data: {json.dumps(event_data, ensure_ascii=False)}")

            # Handle member join group event
            if event_type == "chat_add_member":
                await self._handle_member_join(event_data)
            # Handle member leave group event
            elif event_type == "chat_remove_member":
                await self._handle_member_leave(event_data)

            return AckMessage.STATUS_OK, "OK"

        except Exception as e:
            logger.error(f"Error processing DingTalk event: {e}")
            return AckMessage.STATUS_OK, "Error"

    async def _handle_member_join(self, data: dict) -> None:
        """Handle member join group event."""
        try:
            conversation_id = data.get("openConversationId", "")
            operator_id = data.get("operatorUnionId", "") or data.get("operator", "")
            # New members can be in different fields depending on API version
            new_members = data.get("userIds", []) or data.get("users", [])
            chat_id = data.get("chatId", "")

            logger.info(f"Member(s) joined group {conversation_id}: {new_members}, operator: {operator_id}")

            # Notify via message bus - the agent can then decide how to respond
            # Forward to _on_event for processing
            task = asyncio.create_task(
                self.channel._on_event("member_join", {
                    "conversation_id": conversation_id,
                    "chat_id": chat_id,
                    "operator_id": operator_id,
                    "new_members": new_members,
                    "raw_data": data,
                })
            )
            self.channel._background_tasks.add(task)
            task.add_done_callback(self.channel._background_tasks.discard)

        except Exception as e:
            logger.error(f"Error handling member join event: {e}")

    async def _handle_member_leave(self, data: dict) -> None:
        """Handle member leave group event."""
        try:
            conversation_id = data.get("openConversationId", "")
            operator_id = data.get("operatorUnionId", "") or data.get("operator", "")
            left_members = data.get("userIds", []) or data.get("users", [])
            chat_id = data.get("chatId", "")

            logger.info(f"Member(s) left group {conversation_id}: {left_members}, operator: {operator_id}")

            task = asyncio.create_task(
                self.channel._on_event("member_leave", {
                    "conversation_id": conversation_id,
                    "chat_id": chat_id,
                    "operator_id": operator_id,
                    "left_members": left_members,
                    "raw_data": data,
                })
            )
            self.channel._background_tasks.add(task)
            task.add_done_callback(self.channel._background_tasks.discard)

        except Exception as e:
            logger.error(f"Error handling member leave event: {e}")


class DingTalkChannel(BaseChannel):
    """
    DingTalk channel using Stream Mode.

    Uses WebSocket to receive events via `dingtalk-stream` SDK.
    Uses direct HTTP API to send messages (SDK is mainly for receiving).

    Supports both private (1:1) chat and group chat replies.
    """

    name = "dingtalk"

    def __init__(self, config: DingTalkConfig, bus: MessageBus):
        super().__init__(config, bus)
        self.config: DingTalkConfig = config
        self._client: Any = None
        self._http: httpx.AsyncClient | None = None

        # Access Token management for sending messages
        self._access_token: str | None = None
        self._token_expiry: float = 0

        # Hold references to background tasks to prevent GC
        self._background_tasks: set[asyncio.Task] = set()
        
        # Reconnection support
        self._should_reconnect = True
        self._reconnect_delay = 5  # seconds
        self._max_reconnect_attempts = 100

    async def start(self) -> None:
        """Start the DingTalk bot with Stream Mode with auto-reconnect."""
        reconnect_attempts = 0

        while self._should_reconnect and reconnect_attempts < self._max_reconnect_attempts:
            try:
                if not DINGTALK_AVAILABLE:
                    logger.error(
                        "DingTalk Stream SDK not installed. Run: pip install dingtalk-stream"
                    )
                    return

                if not self.config.client_id or not self.config.client_secret:
                    logger.error("DingTalk client_id and client_secret not configured")
                    return

                self._running = True
                if not self._http:
                    self._http = httpx.AsyncClient()

                logger.info(
                    f"Initializing DingTalk Stream Client with Client ID: {self.config.client_id}..."
                )
                credential = Credential(self.config.client_id, self.config.client_secret)
                self._client = DingTalkStreamClient(credential)

                # Register standard handler
                handler = NanobotDingTalkHandler(self)
                self._client.register_callback_handler(ChatbotMessage.TOPIC, handler)

                # Register event handler for group events (member join/leave, etc.)
                event_handler = NanobotEventHandler(self)
                self._client.register_callback_handler(EventMessage.TYPE, event_handler)

                logger.info("DingTalk bot started with Stream Mode (with auto-reconnect)")

                # Reset reconnect attempt on successful connection
                reconnect_attempts = 0

                # client.start() is an async infinite loop handling the websocket connection
                # This will block until connection is closed
                await self._client.start()

                # If we get here, the connection was closed
                logger.warning("DingTalk connection closed, will attempt to reconnect...")

            except asyncio.CancelledError:
                logger.info("DingTalk channel startup cancelled")
                break
            except Exception as e:
                logger.exception(f"Failed to start DingTalk channel: {e}")

            # Reconnect logic
            if self._should_reconnect:
                reconnect_attempts += 1
                if reconnect_attempts <= self._max_reconnect_attempts:
                    logger.info(f"Reconnecting in {self._reconnect_delay} seconds... (attempt {reconnect_attempts}/{self._max_reconnect_attempts})")
                    await asyncio.sleep(self._reconnect_delay)
                else:
                    logger.error(f"Max reconnection attempts ({self._max_reconnect_attempts}) reached, giving up")
                    break
            else:
                logger.info("DingTalk channel stopped, not reconnecting")
                break

    async def stop(self) -> None:
        """Stop the DingTalk bot."""
        self._running = False
        self._should_reconnect = False  # Prevent auto-reconnect
        # Close the shared HTTP client
        if self._http:
            await self._http.aclose()
            self._http = None
        # Cancel outstanding background tasks
        for task in self._background_tasks:
            task.cancel()
        self._background_tasks.clear()

    async def _get_access_token(self) -> str | None:
        """Get or refresh Access Token."""
        if self._access_token and time.time() < self._token_expiry:
            return self._access_token

        url = "https://api.dingtalk.com/v1.0/oauth2/accessToken"
        data = {
            "appKey": self.config.client_id,
            "appSecret": self.config.client_secret,
        }

        if not self._http:
            logger.warning("DingTalk HTTP client not initialized, cannot refresh token")
            return None

        try:
            resp = await self._http.post(url, json=data)
            if resp.status_code != 200:
                logger.error(f"Failed to get DingTalk access token: HTTP {resp.status_code} - {resp.text}")
                return None
            res_data = resp.json()
            self._access_token = res_data.get("accessToken")
            # Expire 60s early to be safe
            self._token_expiry = time.time() + int(res_data.get("expireIn", 7200)) - 60
            logger.debug(f"DingTalk access token refreshed, expires in {res_data.get('expireIn', 7200)}s")
            return self._access_token
        except Exception as e:
            logger.error(f"Failed to get DingTalk access token: {type(e).__name__}: {e}")
            return None

    async def send(self, msg: OutboundMessage) -> None:
        """Send a message through DingTalk.

        Supports both private chat (1:1) and group chat replies.
        """
        token = await self._get_access_token()
        if not token:
            return

        if not self._http:
            logger.warning("DingTalk HTTP client not initialized, cannot send")
            return

        headers = {"x-acs-dingtalk-access-token": token}

        # Check if this is a group chat reply using is_group flag
        conversation_id = msg.metadata.get("conversation_id") if msg.metadata else None
        is_group = msg.metadata.get("is_group", False) if msg.metadata else False

        if is_group and conversation_id:
            # Group chat reply - use robot/groupMessages/send API
            # https://open.dingtalk.com/document/orgapp/the-robot-sends-a-group-message
            url = "https://api.dingtalk.com/v1.0/robot/groupMessages/send"

            # 构建消息参数，支持艾特
            msg_param = {
                "title": "message",
                "text": markdown_to_text(msg.content) or "message",
                "markdown": msg.content,
            }
            
            # 添加艾特用户
            if msg.at_user_ids:
                msg_param["atUserIds"] = msg.at_user_ids
            
            data = {
                "robotCode": self.config.client_id,
                "openConversationId": conversation_id,
                "msgKey": "sampleMarkdown",
                "msgParam": json.dumps(msg_param),
            }

            try:
                resp = await self._http.post(url, json=data, headers=headers)
                if resp.status_code != 200:
                    logger.error(f"DingTalk group message send failed: {resp.text}")
                else:
                    logger.debug(f"DingTalk group message sent to conversation {conversation_id}")
            except Exception as e:
                logger.error(f"Error sending DingTalk group message: {e}")
        else:
            # Private chat reply - use oToMessages/batchSend API
            # https://open.dingtalk.com/document/orgapp/robot-batch-send-messages
            url = "https://api.dingtalk.com/v1.0/robot/oToMessages/batchSend"

            data = {
                "robotCode": self.config.client_id,
                "userIds": [msg.chat_id],  # chat_id is the user's staffId
                "msgKey": "sampleMarkdown",
                "msgParam": json.dumps({
                    "title": "message",
                    "text": markdown_to_text(msg.content) or "message",
                    "markdown": msg.content,
                }),
            }

            try:
                resp = await self._http.post(url, json=data, headers=headers)
                if resp.status_code != 200:
                    logger.error(f"DingTalk private message send failed: {resp.text}")
                else:
                    logger.debug(f"DingTalk private message sent to {msg.chat_id}")
            except Exception as e:
                logger.error(f"Error sending DingTalk private message: {e}")

    async def _on_message(self, content: str, sender_id: str, sender_name: str, conversation_id: str = None, is_group: bool = False) -> None:
        """Handle incoming message (called by NanobotDingTalkHandler).

        Delegates to BaseChannel._handle_message() which enforces allow_from
        permission checks before publishing to the bus.

        Args:
            content: Message text content
            sender_id: Sender's staff ID
            sender_name: Sender's display name
            conversation_id: Conversation ID (for group chat support)
            is_group: Whether this is a group chat message
        """
        try:
            logger.info(f"DingTalk inbound: {content} from {sender_name} (conv: {conversation_id}, is_group: {is_group})")
            await self._handle_message(
                sender_id=sender_id,
                chat_id=sender_id,  # chat_id is used for private chat replies
                content=str(content),
                metadata={
                    "sender_name": sender_name,
                    "platform": "dingtalk",
                    "conversation_id": conversation_id,  # Store for group chat reply
                    "is_group": is_group,  # Store group flag
                },
            )
        except Exception as e:
            logger.error(f"Error publishing DingTalk message: {e}")

    async def _on_event(self, event_type: str, data: dict) -> None:
        """Handle incoming event (called by NanobotEventHandler).

        Args:
            event_type: Type of event (member_join, member_leave, etc.)
            data: Event data
        """
        try:
            logger.info(f"DingTalk event: {event_type}, data: {data}")

            if event_type == "member_join":
                # Get new member info and send welcome message
                conversation_id = data.get("conversation_id")
                new_members = data.get("new_members", [])

                if conversation_id and new_members:
                    # Get member details
                    member_names = []
                    for member_id in new_members:
                        # Try to get member info (might need additional API call)
                        member_names.append(member_id)

                    welcome_msg = f"欢迎新成员加入群聊: {', '.join(member_names)}"
                    logger.info(f"Would send welcome message to {conversation_id}: {welcome_msg}")

                    # Optionally auto-send welcome message
                    # await self._send_group_message(conversation_id, welcome_msg)

        except Exception as e:
            logger.error(f"Error handling DingTalk event: {e}")

    async def get_group_members(self, open_conversation_id: str) -> list[dict]:
        """Get list of members in a group - 机器人专用版本.
        
        Args:
            open_conversation_id: The openConversationId of the group
            
        Returns:
            List of member info dicts
        """
        # 机器人应用使用不同的API
        token = await self._get_access_token()
        if not token or not self._http:
            return []

        # 使用机器人专用API
        url = "https://api.dingtalk.com/v1.0/robot/groupMembers/query"
        
        headers = {
            "x-acs-dingtalk-access-token": token,
            "Content-Type": "application/json"
        }

        try:
            data = {
                "openConversationId": open_conversation_id,
                "maxResults": 100,
                "nextToken": "0"
            }
            
            resp = await self._http.post(url, json=data, headers=headers)
            if resp.status_code != 200:
                logger.warning(f"Failed to get group members: {resp.text}")
                return []

            result = resp.json()
            # 机器人API响应格式
            if result.get("success") and result.get("result"):
                members = result["result"].get("list", [])
                member_list = []
                for member in members:
                    member_info = {
                        "userId": member.get("userid", ""),
                        "name": member.get("name", member.get("userid", ""))
                    }
                    member_list.append(member_info)
                
                logger.info(f"Got {len(member_list)} members from group {open_conversation_id}")
                return member_list
            else:
                error_msg = result.get("errorMsg", "Unknown error")
                logger.warning(f"API returned error: {error_msg}")
                return []

        except Exception as e:
            logger.warning(f"Error getting group members: {e}")
            return []

    async def _send_group_message(self, conversation_id: str, content: str) -> bool:
        """Send a message to a group.

        Args:
            conversation_id: The openConversationId of the group
            content: Message content

        Returns:
            True if sent successfully
        """
        token = await self._get_access_token()
        if not token or not self._http:
            return False

        headers = {"x-acs-dingtalk-access-token": token}
        url = "https://api.dingtalk.com/v1.0/robot/groupMessages/send"

        data = {
            "robotCode": self.config.client_id,
            "openConversationId": conversation_id,
            "msgKey": "sampleText",
            "msgParam": json.dumps({"content": content}),
        }

        try:
            resp = await self._http.post(url, json=data, headers=headers)
            if resp.status_code != 200:
                logger.error(f"Failed to send group message: {resp.text}")
                return False
            logger.debug(f"Group message sent to {conversation_id}")
            return True
        except Exception as e:
            logger.error(f"Error sending group message: {e}")
            return False
