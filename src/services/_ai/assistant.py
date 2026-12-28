"""AI 助手对象与管理器。"""

import asyncio
import json
from abc import ABC, abstractmethod
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, PokeNotifyEvent, PrivateMessageEvent

from src.support.ai import SpeechGenerator
from src.support.core import ServerType, make_dict

from .api_runtime import AIAssistantApiRuntimeMixin
from .common import (
    BASE_MENU_ITEMS,
    CHARACTER_SWITCHING_ENABLED,
    LOCKED_CHARACTER_NAME,
    MenuItem,
    PRIVATE_MENU_ITEMS,
    Character,
)
from .dialog_runtime import AIAssistantBaseRuntimeMixin
from .group_runtime import GroupAIAssistantRuntimeMixin
from .speech_guard import SpeechGuard
from .tool_runtime import AIAssistantToolRuntimeMixin

try:
    from src.vendors.nonebot_plugin_werewolf.player_registry import PlayerRegistry
except Exception:
    PlayerRegistry = None

class AIAssistant(
    AIAssistantBaseRuntimeMixin,
    AIAssistantApiRuntimeMixin,
    AIAssistantToolRuntimeMixin,
    ABC,
):
    """AI 助手基类，提供角色、配置和消息状态。"""

    def __init__(self, server_id: int, data_path: Path, server_type: str, bot_self_id: Any = None):
        self.server_id = server_id
        self.server_type = server_type
        self.bot_self_id = str(bot_self_id) if bot_self_id not in (None, "") else ""
        self._runtime_bot_self_id = self.bot_self_id
        self._runtime_bot = None
        self.config_path = data_path / f"{server_type}_{server_id}.json"

        self._config = self._load_config()
        self.character: Optional[Character] = None
        self.character_dict: Dict[str, Character] = {}
        self.speech_generator: Optional[SpeechGenerator] = None
        self._init_characters()

        self.msg_list: List[Dict] = []
        self.client = self._init_client()

        current_char_name = (
            self._config.get("current_character", LOCKED_CHARACTER_NAME)
            if CHARACTER_SWITCHING_ENABLED else LOCKED_CHARACTER_NAME
        )
        if current_char_name in self.character_dict:
            self.set_character(self.character_dict[current_char_name])
        else:
            self.set_character(self.character_dict[LOCKED_CHARACTER_NAME])

    @abstractmethod
    async def reply(self, event: Any):
        pass


class GroupAIAssistant(GroupAIAssistantRuntimeMixin, AIAssistant):
    CHAT_BUFFER_MAX_MESSAGES = 10
    CHAT_BUFFER_MAX_LENGTH = 1500

    def __init__(self, group_id: int, data_path: Path, bot_self_id: Any = None):
        super().__init__(group_id, data_path, ServerType.GROUP.value, bot_self_id=bot_self_id)
        self.user_reply_history = defaultdict(list)
        self.is_searching = False
        self._chat_buffer: List[Dict[str, Any]] = []
        self._image_registry: Dict[str, str] = {}
        self._image_counter: int = 0
        self._video_registry: Dict[str, str] = {}
        self._video_counter: int = 0
        self._media_cache_dir = data_path / "media_cache" / f"group_{group_id}"
        self._media_cache_dir.mkdir(parents=True, exist_ok=True)
        self._media_cache_files: List[Path] = []
        self._recorded_assistant_message_ids: set[int] = set()
        self._recorded_assistant_message_order: List[int] = []
        self._pending_media_description_tasks: Dict[tuple[str, str, str], asyncio.Task[Any]] = {}
        self._pending_media_description_meta: Dict[tuple[str, str, str], Dict[str, str]] = {}
        self._completed_media_description_results: Dict[tuple[str, str, str], str] = {}
        self._completed_media_description_meta: Dict[tuple[str, str, str], Dict[str, str]] = {}
        self._completed_media_description_order: List[tuple[str, str, str]] = []


class PrivateAIAssistant(AIAssistant):
    def __init__(self, user_id: int, data_path: Path, bot_self_id: Any = None):
        super().__init__(user_id, data_path, ServerType.PRIVATE.value, bot_self_id=bot_self_id)

    def _get_menu_items(self) -> List[MenuItem]:
        return BASE_MENU_ITEMS + PRIVATE_MENU_ITEMS

    def _history_scope(self):
        from src.services._memory.runtime import assistant_bot_id
        return assistant_bot_id(self), str(self.server_id)

    def _restore_private_history(self):
        from src.services._memory.runtime import get_memory_db
        bot_id, scope_id = self._history_scope()
        system = self.msg_list[0] if self.msg_list and self.msg_list[0].get("role") == "system" else None
        turns = get_memory_db().recent_turns(bot_id, "private", scope_id, limit=20)
        self.msg_list = ([system] if system else []) + [
            {"role": item["role"], "content": item["text"]} for item in turns
        ]

    def _persist_private_turn(self, role, text, message_id=0, attachments=None):
        from src.services._memory.runtime import get_memory_db
        bot_id, scope_id = self._history_scope()
        get_memory_db().append_turn(
            bot_id, "private", scope_id, role, text, message_id, attachments=attachments,
        )

    def clear_private_history(self):
        from src.services._memory.runtime import get_memory_db, invalidate_summary
        bot_id, scope_id = self._history_scope()
        get_memory_db().clear_turns(bot_id, "private", scope_id)
        invalidate_summary(bot_id, "private", scope_id, 0)

    def _private_continuation_context(self, event):
        from src.services._memory.runtime import get_memory_db
        from .task_state import get_task_state, recent_task_states

        bot_id, scope_id = self._history_scope()
        states = recent_task_states(
            private=True,
            bot_id=event.self_id,
            user_id=event.user_id,
            limit=16,
            include_terminal=True,
        )
        turns = get_memory_db().recent_turns(
            bot_id,
            "private",
            scope_id,
            limit=40,
        )
        current_message_id = int(getattr(event, "message_id", 0) or 0)
        unmatched_turns = [
            item for item in turns
            if item.get("role") == "user"
            and int(item.get("message_id") or 0) > 0
            and int(item.get("message_id") or 0) != current_message_id
        ]
        used_message_ids = set()
        history = []
        by_source = {}
        by_response = {}
        for summary in reversed(list(states)):
            task_id = str(summary.get("task_id") or "")
            if not task_id:
                continue
            state = get_task_state(task_id, private=True) or {}
            status = str(summary.get("status") or state.get("status") or "")
            if status in {"failed", "cancelled", "expired"}:
                continue
            requirement = str(
                state.get("original_requirement")
                or state.get("requirement")
                or summary.get("requirement")
                or ""
            )[:1000]
            if not requirement:
                continue
            source_id = int(state.get("source_message_id") or 0)
            if not source_id:
                match = next((
                    item for item in reversed(unmatched_turns)
                    if int(item.get("message_id") or 0) not in used_message_ids
                    and str(item.get("text") or "")[:1000] == requirement
                ), None)
                source_id = int((match or {}).get("message_id") or 0)
            if not source_id or source_id in by_source:
                continue
            used_message_ids.add(source_id)
            entry = {
                "id": source_id,
                "request": requirement[:500],
                "goal": str(state.get("goal") or requirement)[:500],
                "result": "",
            }
            record = {
                "task_id": task_id,
                "original_requirement": requirement,
                "source_message_id": source_id,
            }
            history.append(entry)
            by_source[str(source_id)] = record
            response_ids = {
                int(value or 0)
                for value in [
                    state.get("response_id"),
                    *(state.get("response_ids") or []),
                    *((state.get("delivery") or {}).get("message_ids") or []),
                ]
                if str(value or "").lstrip("-").isdigit()
            }
            for response_id in response_ids:
                if response_id:
                    by_response[response_id] = record
        return history, by_source, by_response

    @staticmethod
    def _receipt_message_id(receipt):
        if isinstance(receipt, dict):
            value = receipt.get("message_id")
        else:
            value = getattr(receipt, "message_id", None)
        try:
            return int(value) if value not in (None, "") else 0
        except (TypeError, ValueError):
            return 0

    async def reply(self, event: PrivateMessageEvent):
        from .context_retrieval import build_private_retrieval_manifest, normalize_attachments
        from .message_utils import build_message_record
        self._restore_private_history()
        message_id = getattr(event, "message_id", 0)
        parsed = build_message_record(event.get_message()) if hasattr(event, "get_message") else {}
        attachments = normalize_attachments({"message_id": message_id, **parsed})
        user_input = event.get_message().extract_plain_text()
        if event.reply:
            user_input = f"对于你所说的：{event.reply.message.extract_plain_text()}，我的回复是：{user_input}"
        if not user_input.strip() and attachments:
            user_input = "[图片]" if any(item["type"] == "image" for item in attachments) else "[视频]"
        self.add_message(make_dict("user", user_input))
        self._persist_private_turn("user", user_input, message_id, attachments=attachments)
        from src.services._memory.runtime import (
            inject_memory_messages,
            maybe_update_summary,
            record_participation,
        )

        summary_records = []
        pending_user = ""
        for item in self.msg_list[-40:]:
            if item.get("role") == "user":
                pending_user = str(item.get("content") or "")
            elif item.get("role") == "assistant" and pending_user:
                summary_records.append({
                    "message_id": 0,
                    "text": pending_user,
                    "reply": str(item.get("content") or ""),
                })
                pending_user = ""
        if pending_user:
            summary_records.append({
                "message_id": getattr(event, "message_id", 0),
                "text": pending_user,
                "reply": "",
            })
        await maybe_update_summary(
            assistant=self,
            db=None,
            records=summary_records,
            current_text=user_input,
        )
        inject_memory_messages(self.msg_list, self, user_input)
        from src.services._memory.runtime import get_memory_db
        from src.support.authorization import pending_for_scope
        bot_id, scope_id = self._history_scope()
        try:
            pending_confirmations = pending_for_scope(event, limit=6)
        except Exception:
            pending_confirmations = []
        try:
            from .task_state import recent_task_states
            requirement_states = recent_task_states(
                private=True,
                bot_id=event.self_id,
                user_id=event.user_id,
                limit=6,
            )
        except Exception:
            requirement_states = []
        manifest = build_private_retrieval_manifest(
            get_memory_db().recent_turns(bot_id, "private", scope_id, limit=20),
            pending_confirmations=pending_confirmations,
            requirement_states=requirement_states,
        )
        self.msg_list.append(make_dict(
            "system",
            "[私聊检索目录，仅作检索入口与未加载句柄，不代表已看过内容]\n"
            + json.dumps(manifest, ensure_ascii=False),
        ))
        from .model_requests import model_run, ModelRun, task_id_for_event
        from .task_context import merge_task
        history, by_source, by_response = self._private_continuation_context(event)
        current_task_id = task_id_for_event("private", event)
        run = ModelRun(
            None,
            "private",
            user_input,
            task_id=current_task_id,
        )
        run.persistent_private = True
        run.user_id, run.bot_id = event.user_id, event.self_id
        reply_id = int(getattr(getattr(event, "reply", None), "message_id", 0) or 0)
        inherited = (
            by_response.get(reply_id) or by_source.get(str(reply_id))
            if reply_id
            else None
        )
        if inherited:
            run.rebind_task_id(inherited["task_id"])
            run.original_requirement = inherited["original_requirement"]
        elif history:
            current_text = event.get_message().extract_plain_text().strip()
            run.defer_task_state = True
            try:
                with model_run(run):
                    merged = await merge_task(self, history, current_text)
            finally:
                run.defer_task_state = False
            source = str((merged or {}).get("source") or "")
            inherited = by_source.get(source)
            if inherited:
                run.rebind_task_id(inherited["task_id"])
                run.original_requirement = inherited["original_requirement"]
        if not run.original_requirement:
            run.original_requirement = user_input
        context = {"user_id": event.user_id, "group_id": 0, "self_id": event.self_id,
                   "message_id": event.message_id, "message": user_input, "event": event,
                   "_task_id": run.task_id,
                   "_task_state_private": True,
                   "bot": self._get_runtime_bot(), "service_manager": self._get_service_manager(),
                   "ai_assistant": self, "group_db": None}
        context["reply_message_obj"] = getattr(event.reply, "message", None)
        sent = False
        fixed_failure = False
        receipt = None
        try:
            with model_run(run):
                response = await self.call_api(context)
                if response:
                    receipt = await self.send(response)
                    sent = receipt is not None
                    from .api_runtime import is_fixed_failure_reply
                    fixed_failure = is_fixed_failure_reply(response)
                    if sent and not fixed_failure:
                        self._persist_private_turn("assistant", response)
        finally:
            run.finish(sent=sent and not fixed_failure)
        if sent and not fixed_failure:
            from .task_state import get_task_state, update_task_state

            response_id = self._receipt_message_id(receipt)
            persisted = get_task_state(run.task_id, private=True) or {}
            response_ids = [
                int(value) for value in persisted.get("response_ids") or []
                if str(value or "").lstrip("-").isdigit()
            ]
            if response_id and response_id not in response_ids:
                response_ids.append(response_id)
            update_task_state(
                run.task_id,
                private=True,
                bot_id=str(event.self_id),
                group_id=0,
                user_id=int(event.user_id),
                requirement=str(
                    persisted.get("original_requirement")
                    or run.original_requirement
                    or user_input
                )[:1000],
                status="delivered",
                delivery={"sent": True},
                source_message_id=int(
                    persisted.get("source_message_id")
                    or (inherited or {}).get("source_message_id")
                    or message_id
                ),
                original_requirement=str(
                    persisted.get("original_requirement")
                    or run.original_requirement
                    or user_input
                )[:1000],
                response_id=response_id or persisted.get("response_id"),
                response_ids=response_ids[-20:],
            )
            from src.support.achievements import (
                format_new_achievements,
                record_chat_interaction,
            )

            achievement_unlocks = record_chat_interaction(
                event.user_id,
                group_id=getattr(event, "group_id", None),
            )
            if achievement_unlocks:
                await self.send(format_new_achievements(
                    achievement_unlocks,
                    {event.user_id: '你'},
                ))
            record_participation(
                self,
                text=user_input,
                reply=response,
                message_id=getattr(event, "message_id", 0),
            )


class AIAssistantManager:
    _data_path = Path("data") / "ai_assistant"

    def __init__(self):
        self.group_dict: Dict[tuple[int, str | None], GroupAIAssistant] = {}
        self.user_dict: Dict[tuple[int, str | None], PrivateAIAssistant] = {}
        self._data_path.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _bot_key(self_id: Any | None):
        return str(self_id) if self_id not in (None, "") else None

    def get_group_server(self, group_id: int, self_id: Any = None) -> GroupAIAssistant:
        key = (int(group_id), self._bot_key(self_id))
        if key not in self.group_dict:
            self.group_dict[key] = GroupAIAssistant(
                int(group_id), self._data_path, bot_self_id=key[1],
            )
        return self.group_dict[key]

    def get_private_server(self, private_id: int, self_id: Any = None) -> PrivateAIAssistant:
        key = (int(private_id), self._bot_key(self_id))
        if key not in self.user_dict:
            self.user_dict[key] = PrivateAIAssistant(
                int(private_id), self._data_path, bot_self_id=key[1],
            )
        return self.user_dict[key]

    def get_client(self, event):
        self_id = getattr(event, "self_id", None)
        if isinstance(event, GroupMessageEvent):
            return (
                self.get_group_server(event.group_id, self_id=self_id)
                if self_id not in (None, "")
                else self.get_group_server(event.group_id)
            )
        if isinstance(event, PokeNotifyEvent):
            if event.group_id:
                return (
                    self.get_group_server(event.group_id, self_id=self_id)
                    if self_id not in (None, "")
                    else self.get_group_server(event.group_id)
                )
            return (
                self.get_private_server(event.user_id, self_id=self_id)
                if self_id not in (None, "")
                else self.get_private_server(event.user_id)
            )
        if isinstance(event, PrivateMessageEvent):
            return (
                self.get_private_server(event.user_id, self_id=self_id)
                if self_id not in (None, "")
                else self.get_private_server(event.user_id)
            )
        group_id = getattr(event, "group_id", None)
        user_id = getattr(event, "user_id", None)
        if group_id:
            return (
                self.get_group_server(group_id, self_id=self_id)
                if self_id not in (None, "")
                else self.get_group_server(group_id)
            )
        if user_id:
            return (
                self.get_private_server(user_id, self_id=self_id)
                if self_id not in (None, "")
                else self.get_private_server(user_id)
            )
        return None


_shared_ai_manager: Optional[AIAssistantManager] = None


def get_ai_assistant_manager() -> AIAssistantManager:
    global _shared_ai_manager
    if _shared_ai_manager is None:
        _shared_ai_manager = AIAssistantManager()
    return _shared_ai_manager


def extract_image_urls(message: Message) -> List[str]:
    urls = []
    for seg in message:
        if seg.type == "image":
            url = seg.data.get("url") or seg.data.get("file")
            if url:
                urls.append(url)
    return urls


def extract_video_urls(message: Message) -> List[str]:
    urls = []
    for seg in message:
        if seg.type == "video":
            url = seg.data.get("url") or seg.data.get("file")
            if url:
                urls.append(url)
    return urls


def is_player_in_werewolf_game(user_id: int) -> bool:
    if PlayerRegistry is None:
        return False
    try:
        return PlayerRegistry().is_player_in_game(user_id)
    except Exception:
        return False




__all__ = [
    "AIAssistant",
    "AIAssistantManager",
    "GroupAIAssistant",
    "PrivateAIAssistant",
    "SpeechGuard",
    "extract_image_urls",
    "extract_video_urls",
    "get_ai_assistant_manager",
    "is_player_in_werewolf_game",
]
