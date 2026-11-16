"""AI 服务消息与通知处理。"""

import random
from types import SimpleNamespace
from typing import Any

import nonebot
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message, MessageEvent, PokeNotifyEvent

from src.services.base import service_message, service_notice
from src.support.group import get_group_member_identity

from .assistant import extract_video_urls, is_player_in_werewolf_game


def _is_essence_reaction_message(event: GroupMessageEvent) -> bool:
    if not getattr(event, "reply", None):
        return False

    message = event.get_message()
    if len(message) != 1:
        return False

    segment: Any = message[0]
    if getattr(segment, "type", None) != "face":
        return False

    try:
        return int((getattr(segment, "data", None) or {}).get("id", -1)) == 63
    except (TypeError, ValueError):
        return False


def _build_member_identity_fallback(event: GroupMessageEvent) -> dict[str, Any]:
    sender = getattr(event, "sender", None)
    user_id = int(getattr(event, "user_id", 0) or 0)
    display_name = (
        getattr(sender, "card", None)
        or getattr(sender, "nickname", None)
        or f"QQ:{user_id}"
    )
    role_code = str(getattr(sender, "role", None) or "member").strip().lower() or "member"
    role_name_map = {
        "owner": "群主",
        "admin": "管理员",
        "member": "成员",
    }
    return {
        "user_id": user_id,
        "display_name": str(display_name),
        "nickname": str(getattr(sender, "nickname", None) or display_name),
        "card": str(getattr(sender, "card", None) or ""),
        "role_code": role_code,
        "role_name": role_name_map.get(role_code, role_code or "成员"),
        "title": str(getattr(sender, "title", None) or ""),
    }


class AIServiceHandlerMixin:
    def _get_trigger_character_name(self, msg_text: str, ai_assistant) -> str | None:
        for name in ai_assistant.get_character_names():
            if msg_text.startswith(name):
                return name
        return None

    @service_message(desc="处理群聊对话与受限插话", priority=30, block=False)
    async def handle_ai_message(self, event: GroupMessageEvent, bot: Bot | None = None):
        from .conversation_runtime import handle_group_message

        return await handle_group_message(self, event, bot)




    async def handle_poke(self, event: PokeNotifyEvent, matcher=None, bot: Bot | None = None):
        if not getattr(event, "group_id", None) or event.target_id != event.self_id or event.user_id == event.self_id:
            return
        from src.services.registry import service_manager
        from src.support.core import tool_registry

        try:
            identity = await get_group_member_identity(bot, event)
        except Exception:
            identity = {}
        origin = SimpleNamespace(
            self_id=event.self_id, group_id=event.group_id, user_id=event.user_id,
            sender=SimpleNamespace(role=identity.get("role_code", "member")),
            get_message=lambda: Message(),
        )
        await tool_registry.execute_tool('show_feature_menu', {}, {
            'event': origin, 'matcher': matcher, 'bot': bot, 'service_manager': service_manager,
            'group_id': origin.group_id, 'user_id': origin.user_id, 'self_id': origin.self_id,
        })


__all__ = ["AIServiceHandlerMixin"]
