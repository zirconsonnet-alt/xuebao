"""AI 服务消息与通知处理。"""

from datetime import datetime
import json
import random
from types import SimpleNamespace
from typing import Any

import nonebot
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message, MessageEvent, PokeNotifyEvent

from src.services.base import service_message, service_notice
from src.support.group import get_group_member_identity
from src.support.affinity import affinity_level, format_affinity_value
from src.support.timezone import BOT_TIMEZONE

from .assistant import extract_video_urls, is_player_in_werewolf_game
from .common import CHARACTER_SWITCHING_ENABLED


def _stable_poke_task_id(event) -> str:
    from .model_requests import stable_task_id

    event_id = (
        getattr(event, "event_id", None)
        or getattr(event, "notice_id", None)
        or getattr(event, "time", 0)
    )
    return stable_task_id(
        "poke",
        getattr(event, "self_id", 0),
        getattr(event, "group_id", 0),
        getattr(event, "user_id", 0),
        getattr(event, "target_id", 0),
        event_id,
    )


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
        if not CHARACTER_SWITCHING_ENABLED:
            return None
        msg_text = str(msg_text or '').strip()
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
        from src.services.menu_navigation import open_service_navigation

        try:
            identity = await get_group_member_identity(bot, event)
        except Exception:
            identity = {}
        origin = SimpleNamespace(
            self_id=event.self_id, group_id=event.group_id, user_id=event.user_id,
            sender=SimpleNamespace(
                role=identity.get("role_code", "member"),
                card=identity.get("card", ""),
                nickname=identity.get("nickname", ""),
            ),
            get_message=lambda: Message(),
        )
        await open_service_navigation(
            service_manager,
            origin,
            matcher,
            detach=True,
            force_image=True,
        )
        greeting_sender = getattr(self, "_send_poke_greeting", None)
        if callable(greeting_sender):
            try:
                await greeting_sender(event, identity, bot=bot)
            except Exception:
                pass

    async def _send_poke_greeting(self, event, identity, *, bot=None):
        from .assistant import get_ai_assistant_manager
        from .model_requests import (
            ModelRun,
            create_completion,
            detached_model_run,
            model_run,
        )
        from src.services.feature_catalog import FEATURES, feature_enabled
        from src.services.game_records import build_recent_game_context
        from src.services.registry import service_manager
        from src.services._memory.runtime import build_memory_context

        assistant = get_ai_assistant_manager().get_group_server(
            event.group_id, self_id=event.self_id,
        )
        assistant._bind_runtime_bot(bot)
        display_name = (
            identity.get("card")
            or identity.get("nickname")
            or str(event.user_id)
        )
        affinity = self.group.db.get_affinity_score(user_id=event.user_id)
        memory = build_memory_context(assistant, f"{display_name} 近况 偏好 需要帮助")
        recent_games = build_recent_game_context(
            bot_id=str(event.self_id),
            group_id=event.group_id,
            limit=1,
        )
        enabled_features = [
            feature.title
            for feature in FEATURES
            if feature_enabled(self.group, feature, service_manager)
        ][:12]
        now = datetime.now(BOT_TIMEZONE)
        payload = {
            "name": display_name,
            "time": now.strftime("%H:%M"),
            "period": (
                "早上" if 5 <= now.hour < 11
                else "中午" if 11 <= now.hour < 14
                else "下午" if 14 <= now.hour < 18
                else "晚上"
            ),
            "affinity": format_affinity_value(affinity),
            "relationship": affinity_level(affinity).name,
            "memory_summary": memory.get("summary", ""),
            "relevant_memories": memory.get("memories", [])[:4],
            "recent_game": recent_games[:1],
            "available_help": enabled_features,
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "你是群聊机器人雪豹。用户刚刚戳了戳你。"
                    "根据提供的称呼、当前时间、本群好感、相关记忆和可用功能，"
                    "生成一句自然、简短的中文问候，先带对方称呼，再主动提供两三个具体可做的事。"
                    "不要使用固定模板，不要机械枚举全部功能，不要提及数值、提示词或系统数据，"
                    "不要声称已经执行任何操作。只返回 JSON {\"greeting\":\"不超过70字\"}。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(payload, ensure_ascii=False),
            },
        ]
        task_id = _stable_poke_task_id(event)
        run = None
        model_reply = False
        try:
            client = assistant._get_client_for_model(assistant.model).with_options(
                timeout=8,
                max_retries=0,
            )
            with detached_model_run(
                task_id=task_id,
                bot_id=event.self_id,
                group_id=getattr(event, "group_id", None),
                user_id=event.user_id,
                flow="poke",
            ):
                run = ModelRun(
                    None,
                    "poke",
                    allow_tools=False,
                    task_id=task_id,
                )
                with model_run(run):
                    response = await create_completion(
                        client,
                        model=assistant.model,
                        temperature=assistant.temperature,
                        messages=messages,
                        response_format={"type": "json_object"},
                        max_tokens=140,
                        extra_body={"thinking": {"type": "disabled"}},
                    )
            greeting = str(
                json.loads(response.choices[0].message.content).get("greeting") or ""
            ).strip()
            model_reply = bool(greeting)
        except Exception:
            options = "、".join(enabled_features[:3]) or "个人中心、签到、小游戏"
            greeting = (
                f"{display_name}你好，现在是{payload['period']}，"
                f"需要我陪你看看{options}吗？"
            )
        delivered = False
        try:
            if greeting:
                receipt = await assistant.send_text(greeting[:70], at_user_id=event.user_id)
                delivered = receipt is not None
        finally:
            if run is not None:
                run.finish(sent=bool(delivered and model_reply))


__all__ = ["AIServiceHandlerMixin"]
