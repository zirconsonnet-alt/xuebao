"""群聊 AI 助手状态管理。"""

import asyncio
import hashlib
from io import BytesIO
import json
from pathlib import Path
import shutil
import time
from typing import Any, Dict, List, Optional
import uuid

from src.support.ai import config
from src.support.cache_cleanup import cleanup_ai_media_cache
from src.support.core import make_dict
from src.support.storage_guard import ensure_optional_write_allowed

from .common import BASE_MENU_ITEMS, GROUP_MENU_ITEMS, MenuItem
from .message_utils import resolve_local_media_path, to_file_uri


class GroupStateMixin:
    MEDIA_CACHE_MAX_FILES = 24
    COMPLETED_MEDIA_DESCRIPTION_MAX = 12
    RECORDED_ASSISTANT_MESSAGE_ID_MAX = 200
    MEDIA_DESCRIPTION_STATE_SERVICE = "ai"
    MEDIA_DESCRIPTION_STATE_SCOPE = "media_description_tasks"
    MEDIA_DESCRIPTION_RECOVERY_LIMIT = 1

    @staticmethod
    def _normalize_media_prompt(prompt: str = "") -> str:
        return " ".join((prompt or "").split())

    @staticmethod
    def _normalize_inline_text(text: str) -> str:
        normalized = " ".join(str(text or "").split())
        return normalized or "[空消息]"

    def _build_group_user_message(
        self,
        identity: Dict[str, Any],
        message_text: str,
        *,
        reply_text: str = "",
    ) -> str:
        display_name = str(identity.get("display_name") or f"QQ:{identity.get('user_id', 0)}")
        nickname = str(identity.get("nickname") or "").strip()
        role_name = str(identity.get("role_name") or "成员").strip() or "成员"

        lines = [
            "[群消息]",
            f"发送者：{display_name}",
        ]
        if nickname and nickname != display_name:
            lines.append(f"昵称：{nickname}")
        lines.append(f"QQ：{identity.get('user_id', 0)}")
        lines.append(f"群角色：{role_name}")

        normalized_reply_text = self._normalize_inline_text(reply_text) if reply_text else ""
        if normalized_reply_text:
            lines.append(f"回复内容：{normalized_reply_text}")
        lines.append(f"内容：{self._normalize_inline_text(message_text)}")
        return "\n".join(lines)

    def _normalize_group_buffer_identity(
        self,
        nickname: str,
        user_id: int,
        member_identity: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        identity = dict(member_identity or {})
        normalized_user_id = int(identity.get("user_id") or user_id or 0)
        display_name = str(identity.get("display_name") or nickname or f"QQ:{normalized_user_id}")
        nickname_text = str(identity.get("nickname") or display_name)
        role_name = str(identity.get("role_name") or "成员").strip() or "成员"
        return {
            "user_id": normalized_user_id,
            "display_name": display_name,
            "nickname": nickname_text,
            "role_name": role_name,
        }

    @staticmethod
    def _coerce_media_bytes(media_bytes: Any) -> bytes:
        if isinstance(media_bytes, bytes):
            return media_bytes
        if isinstance(media_bytes, bytearray):
            return bytes(media_bytes)
        if isinstance(media_bytes, memoryview):
            return media_bytes.tobytes()
        if isinstance(media_bytes, BytesIO):
            return media_bytes.getvalue()
        raise TypeError("media_bytes must be bytes-like or BytesIO")

    def _load_config(self) -> Dict[str, Any]:
        default_config = super()._load_config()
        group_defaults = {
            "group_mode": True,
            "rate_limit_enabled": config.default_rate_limit_enabled,
            "rate_limit_per_hour": config.default_rate_limit_per_hour,
            "rate_limit_warning": config.default_rate_limit_warning,
            "redirect_group": config.default_redirect_group,
        }
        for key, value in group_defaults.items():
            if key not in default_config:
                default_config[key] = value
        return default_config

    @property
    def group_mode(self) -> bool:
        return self._config.get("group_mode", True)

    @group_mode.setter
    def group_mode(self, value: bool):
        self._config["group_mode"] = value
        self._save_config()

    @property
    def rate_limit_enabled(self) -> bool:
        return self._config.get("rate_limit_enabled", True)

    @rate_limit_enabled.setter
    def rate_limit_enabled(self, value: bool):
        self._config["rate_limit_enabled"] = value
        self._save_config()

    @property
    def rate_limit_per_hour(self) -> int:
        return self._config.get("rate_limit_per_hour", 3)

    @rate_limit_per_hour.setter
    def rate_limit_per_hour(self, value: int):
        self._config["rate_limit_per_hour"] = value
        self._save_config()

    @property
    def rate_limit_warning(self) -> str:
        return self._config.get("rate_limit_warning", config.default_rate_limit_warning)

    @rate_limit_warning.setter
    def rate_limit_warning(self, value: str):
        self._config["rate_limit_warning"] = value
        self._save_config()

    @property
    def redirect_group(self) -> int:
        return self._config.get("redirect_group", config.default_redirect_group)

    @redirect_group.setter
    def redirect_group(self, value: int):
        self._config["redirect_group"] = value
        self._save_config()

    def _get_menu_items(self) -> List[MenuItem]:
        return BASE_MENU_ITEMS + GROUP_MENU_ITEMS

    def _has_recorded_assistant_message_id(self, message_id: Any) -> bool:
        try:
            normalized_message_id = int(message_id)
        except (TypeError, ValueError):
            return False
        return normalized_message_id in getattr(self, "_recorded_assistant_message_ids", set())

    def _remember_recorded_assistant_message_id(self, message_id: Any):
        try:
            normalized_message_id = int(message_id)
        except (TypeError, ValueError):
            return

        recorded_ids = getattr(self, "_recorded_assistant_message_ids", None)
        recorded_order = getattr(self, "_recorded_assistant_message_order", None)
        if recorded_ids is None or recorded_order is None:
            return

        if normalized_message_id in recorded_ids:
            return

        recorded_ids.add(normalized_message_id)
        recorded_order.append(normalized_message_id)
        while len(recorded_order) > self.RECORDED_ASSISTANT_MESSAGE_ID_MAX:
            expired_message_id = recorded_order.pop(0)
            recorded_ids.discard(expired_message_id)

    def _prune_media_cache_files(self, cache_dir: Path, cache_files: List[Path], protected_path: Path | None = None):
        """按磁盘实际文件数清理缓存，重启后之前的内存列表清空也不会突破上限。"""
        try:
            files = sorted(
                [path for path in Path(cache_dir).iterdir() if path.is_file()],
                key=lambda path: path.stat().st_mtime,
            )
        except Exception:
            files = []
        keep = set(files[-self.MEDIA_CACHE_MAX_FILES:])
        if protected_path is not None:
            keep.add(protected_path)
        for expired in files:
            if expired in keep:
                continue
            try:
                expired.unlink()
            except Exception:
                pass
        cache_files[:] = [path for path in files if path.exists()][-self.MEDIA_CACHE_MAX_FILES:]
        if protected_path is not None and protected_path not in cache_files:
            cache_files.append(protected_path)

    def _cache_media_file(self, media_url: str, media_type: str) -> str:
        local_path = resolve_local_media_path(media_url)
        if local_path is None:
            return str(media_url)
        if not local_path.exists():
            return str(media_url)

        cache_dir = getattr(self, "_media_cache_dir", None)
        cache_files = getattr(self, "_media_cache_files", None)
        if cache_dir is None or cache_files is None:
            return str(media_url)

        try:
            resolved_local_path = local_path.resolve(strict=False)
        except Exception:
            resolved_local_path = Path(local_path)

        try:
            resolved_cache_dir = Path(cache_dir).resolve(strict=False)
            if resolved_local_path.parent == resolved_cache_dir:
                return to_file_uri(resolved_local_path)
        except Exception:
            pass

        suffix = resolved_local_path.suffix or (".mp4" if media_type == "video" else ".jpg")
        cached_path = Path(cache_dir) / f"{media_type}_{uuid.uuid4().hex}{suffix}"
        try:
            expected_bytes = resolved_local_path.stat().st_size
        except OSError:
            expected_bytes = None
        decision = ensure_optional_write_allowed(
            "AI 媒体缓存写入",
            cached_path,
            expected_bytes=expected_bytes,
        )
        if not decision.allowed:
            print(decision.message)
            return str(media_url)
        shutil.copy2(resolved_local_path, cached_path)
        cache_files.append(cached_path)
        self._prune_media_cache_files(Path(cache_dir), cache_files, protected_path=cached_path)
        cleanup_ai_media_cache(protected_paths=[cached_path])
        return to_file_uri(cached_path)

    def cache_media_bytes(
        self,
        media_bytes: Any,
        media_type: str,
        *,
        suffix: str = "",
    ) -> str:
        cache_dir = getattr(self, "_media_cache_dir", None)
        cache_files = getattr(self, "_media_cache_files", None)
        if cache_dir is None or cache_files is None:
            raise RuntimeError("AI 媒体缓存目录未初始化")

        normalized_suffix = str(suffix or "").strip()
        if normalized_suffix and not normalized_suffix.startswith("."):
            normalized_suffix = f".{normalized_suffix}"
        if not normalized_suffix:
            normalized_suffix = ".mp4" if media_type == "video" else ".png"

        normalized_media_bytes = self._coerce_media_bytes(media_bytes)
        cached_path = Path(cache_dir) / f"{media_type}_{uuid.uuid4().hex}{normalized_suffix}"
        decision = ensure_optional_write_allowed(
            "AI 媒体字节缓存写入",
            cached_path,
            expected_bytes=len(normalized_media_bytes),
        )
        if not decision.allowed:
            raise RuntimeError(decision.message)
        cached_path.write_bytes(normalized_media_bytes)
        cache_files.append(cached_path)
        self._prune_media_cache_files(Path(cache_dir), cache_files, protected_path=cached_path)
        cleanup_ai_media_cache(protected_paths=[cached_path])
        return to_file_uri(cached_path)

    def _normalize_registry_media_url(self, media_url: str, media_type: str) -> str:
        normalized_url = str(media_url or "").strip()
        if not normalized_url:
            return normalized_url
        try:
            return self._cache_media_file(normalized_url, media_type)
        except Exception:
            return normalized_url

    def register_image(self, url: str) -> str:
        self._image_counter += 1
        image_id = f"img_{self._image_counter:03d}"
        self._image_registry[image_id] = self._normalize_registry_media_url(url, "image")
        return image_id

    def get_image_url(self, image_id: str) -> Optional[str]:
        return self._image_registry.get(image_id)

    def clear_image_registry(self):
        self._image_registry.clear()
        self._image_counter = 0

    def register_video(self, url: str) -> str:
        self._video_counter += 1
        video_id = f"vid_{self._video_counter:03d}"
        self._video_registry[video_id] = self._normalize_registry_media_url(url, "video")
        return video_id

    def get_video_url(self, video_id: str) -> Optional[str]:
        return self._video_registry.get(video_id)

    def clear_video_registry(self):
        self._video_registry.clear()
        self._video_counter = 0

    def _media_description_db(self):
        db = getattr(self, "_assistant_group_db", None)
        if db is None:
            db = getattr(self, "db", None)
        required = (
            "get_service_state_entry",
            "upsert_service_state_entry",
        )
        if db is not None and all(hasattr(db, name) for name in required):
            return db

        server_id = getattr(self, "server_id", None)
        if server_id in (None, "", 0):
            return None
        try:
            from src.support.group import GroupManager

            group = GroupManager.get_group(
                int(server_id),
                self_id=getattr(self, "bot_self_id", None),
            )
            db = getattr(group, "db", None)
        except Exception:
            return None
        return db if db is not None and all(hasattr(db, name) for name in required) else None

    def _media_description_group(self):
        group = getattr(self, "_assistant_group", None) or getattr(self, "group", None)
        if group is not None and getattr(group, "db", None) is not None:
            return group
        server_id = getattr(self, "server_id", None)
        if server_id in (None, "", 0):
            return None
        try:
            from src.support.group import GroupManager

            return GroupManager.get_group(
                int(server_id),
                self_id=getattr(self, "bot_self_id", None),
            )
        except Exception:
            return None

    def _media_description_entry_key(self, key: tuple[str, str, str]) -> str:
        media_type, media_url, prompt = key
        payload = [
            str(getattr(self, "bot_self_id", "") or ""),
            str(media_type or ""),
            str(media_url or ""),
            self._normalize_media_prompt(prompt),
        ]
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    @staticmethod
    def _media_request_int(*values: Any) -> int:
        for value in values:
            try:
                normalized = int(value or 0)
            except (TypeError, ValueError):
                continue
            if normalized:
                return normalized
        return 0

    def _normalize_media_request_context(
        self,
        request_context: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        context = dict(request_context or {}) if isinstance(request_context, dict) else {}
        event = context.get("event")
        service_config = context.get("service_config") or {}
        task_id = str(context.get("_task_id") or context.get("task_id") or "").strip()
        if not task_id:
            try:
                from .model_requests import current_task_id

                task_id = str(current_task_id() or "").strip()
            except Exception:
                task_id = ""
        request_text = (
            service_config.get("_conversation_user_text")
            or context.get("message")
            or context.get("request_text")
            or ""
        )
        return {
            "self_id": self._media_request_int(
                context.get("self_id"),
                getattr(event, "self_id", 0),
                getattr(self, "bot_self_id", 0),
            ),
            "group_id": self._media_request_int(
                context.get("group_id"),
                getattr(event, "group_id", 0),
                getattr(self, "server_id", 0),
            ),
            "user_id": self._media_request_int(
                context.get("user_id"),
                getattr(event, "user_id", 0),
            ),
            "message_id": self._media_request_int(
                context.get("message_id"),
                getattr(event, "message_id", 0),
            ),
            "task_id": task_id,
            "request_text": " ".join(str(request_text or "").split())[:1000],
        }

    def _media_description_state_matches_bot(self, state: Dict[str, Any]) -> bool:
        bot_id = str(getattr(self, "bot_self_id", "") or "")
        state_bot_id = str(
            state.get("self_id")
            or (state.get("request") or {}).get("self_id")
            or ""
        )
        return not bot_id or not state_bot_id or bot_id == state_bot_id

    def _load_media_description_state(
        self,
        key: tuple[str, str, str],
    ) -> Optional[Dict[str, Any]]:
        db = self._media_description_db()
        if db is None:
            return None
        entry_key = self._media_description_entry_key(key)
        try:
            value = db.get_service_state_entry(
                self.MEDIA_DESCRIPTION_STATE_SERVICE,
                self.MEDIA_DESCRIPTION_STATE_SCOPE,
                entry_key,
            )
        except Exception:
            return None
        if not isinstance(value, dict) or not self._media_description_state_matches_bot(value):
            return None
        state = dict(value)
        state["entry_key"] = entry_key
        return state

    def _list_media_description_states(self) -> List[Dict[str, Any]]:
        db = self._media_description_db()
        if db is None or not hasattr(db, "list_service_state_entries"):
            return []
        try:
            rows = db.list_service_state_entries(
                self.MEDIA_DESCRIPTION_STATE_SERVICE,
                self.MEDIA_DESCRIPTION_STATE_SCOPE,
            )
        except Exception:
            return []
        states: List[Dict[str, Any]] = []
        for row in rows:
            value = row.get("value") if isinstance(row, dict) else None
            if not isinstance(value, dict) or not self._media_description_state_matches_bot(value):
                continue
            state = dict(value)
            state["entry_key"] = str(row.get("entry_key") or state.get("entry_key") or "")
            states.append(state)
        states.sort(
            key=lambda item: float(item.get("updated_at") or 0),
            reverse=True,
        )
        return states

    def _save_media_description_state(self, state: Dict[str, Any]) -> None:
        db = self._media_description_db()
        entry_key = str(state.get("entry_key") or "")
        if db is None or not entry_key:
            return
        state["updated_at"] = time.time()
        try:
            db.upsert_service_state_entry(
                self.MEDIA_DESCRIPTION_STATE_SERVICE,
                self.MEDIA_DESCRIPTION_STATE_SCOPE,
                entry_key,
                state,
            )
        except Exception as exc:
            print(f"[AI媒体任务] 状态保存失败: {type(exc).__name__}")

    def _remember_completed_media_description(
        self,
        key: tuple[str, str, str],
        result: str,
        *,
        media_type: str,
        media_id: str,
        prompt: str = "",
    ) -> None:
        results = getattr(self, "_completed_media_description_results", None)
        meta_map = getattr(self, "_completed_media_description_meta", None)
        order = getattr(self, "_completed_media_description_order", None)
        if results is None or meta_map is None or order is None:
            return
        if key in order:
            order.remove(key)
        order.append(key)
        results[key] = result
        meta_map[key] = {
            "media_type": media_type,
            "media_id": media_id,
            "prompt": self._normalize_media_prompt(prompt),
        }
        while len(order) > self.COMPLETED_MEDIA_DESCRIPTION_MAX:
            expired_key = order.pop(0)
            results.pop(expired_key, None)
            meta_map.pop(expired_key, None)

    def _media_request_has_identity(self, request: Dict[str, Any] | None) -> bool:
        return bool(request and (request.get("user_id") or request.get("message_id")))

    def _mark_media_description_interrupted(
        self,
        key: tuple[str, str, str],
        state: Dict[str, Any] | None = None,
    ) -> Optional[Dict[str, Any]]:
        current = dict(state or self._load_media_description_state(key) or {})
        if not current or current.get("status") not in {"running", "submitting", "recovering"}:
            return current or None
        current.update(
            entry_key=current.get("entry_key") or self._media_description_entry_key(key),
            status="interrupted",
            delivery_status=(
                current.get("delivery_status")
                if self._media_request_has_identity(current.get("request"))
                else "none"
            ),
            interrupted_at=time.time(),
            error="process_restarted_before_completion",
        )
        self._save_media_description_state(current)
        pending_meta = getattr(self, "_pending_media_description_meta", None)
        if isinstance(pending_meta, dict):
            pending_meta.setdefault(
                key,
                {
                    "media_type": current.get("media_type") or key[0],
                    "media_id": current.get("media_id") or "",
                    "prompt": current.get("prompt") or key[2],
                },
            )["status"] = "interrupted"
        return current

    def _cleanup_pending_media_description_tasks(self):
        tasks = getattr(self, "_pending_media_description_tasks", None)
        if not tasks:
            return

        stale_keys = [
            key for key, task in tasks.items()
            if getattr(task, "done", lambda: False)()
        ]
        for key in stale_keys:
            tasks.pop(key, None)
            meta = getattr(self, "_pending_media_description_meta", {}).get(key)
            if not isinstance(meta, dict) or meta.get("status") != "interrupted":
                getattr(self, "_pending_media_description_meta", {}).pop(key, None)

    def get_completed_media_description(
        self,
        key: tuple[str, str, str],
    ) -> Optional[str]:
        results = getattr(self, "_completed_media_description_results", None)
        if results and results.get(key):
            return results[key]
        state = self._load_media_description_state(key)
        if not state or state.get("status") not in {
            "completed", "delivering", "delivered", "delivery_unknown",
        }:
            return None
        result = str(state.get("result") or "").strip()
        if not result:
            return None
        self._remember_completed_media_description(
            key,
            result,
            media_type=str(state.get("media_type") or key[0]),
            media_id=str(state.get("media_id") or ""),
            prompt=str(state.get("prompt") or key[2]),
        )
        return result

    def set_completed_media_description(
        self,
        key: tuple[str, str, str],
        result: str,
        *,
        media_type: str,
        media_id: str,
        prompt: str = "",
        request_context: Dict[str, Any] | None = None,
    ):
        normalized_result = str(result or "").strip()
        if not normalized_result:
            return

        self._remember_completed_media_description(
            key,
            normalized_result,
            media_type=media_type,
            media_id=media_id,
            prompt=prompt,
        )

        state = dict(self._load_media_description_state(key) or {})
        request = dict(state.get("request") or {})
        if request_context:
            normalized_context = self._normalize_media_request_context(request_context)
            if any(normalized_context.values()):
                request.update({k: v for k, v in normalized_context.items() if v})
        now = time.time()
        was_delivered = (
            state.get("status") in {"delivering", "delivered", "delivery_unknown"}
            and state.get("result") == normalized_result
        )
        state.update(
            {
                "entry_key": state.get("entry_key") or self._media_description_entry_key(key),
                "key": list(key),
                "media_type": media_type,
                "media_id": media_id,
                "prompt": self._normalize_media_prompt(prompt),
                "result": normalized_result,
                "request": request,
                "completed_at": state.get("completed_at") or now,
            }
        )
        if not was_delivered:
            state.update(
                status="completed",
                delivery_status="pending" if self._media_request_has_identity(request) else "none",
                error="",
            )
        self._save_media_description_state(state)
        self._prune_delivered_media_description_states()

    def _prune_delivered_media_description_states(self) -> None:
        db = self._media_description_db()
        if db is None or not hasattr(db, "delete_service_state_entry"):
            return
        delivered = [
            item for item in self._list_media_description_states()
            if item.get("status") in {"delivered", "delivery_unknown"}
        ]
        delivered.sort(key=lambda item: float(item.get("updated_at") or 0))
        for item in delivered[:-self.COMPLETED_MEDIA_DESCRIPTION_MAX]:
            entry_key = str(item.get("entry_key") or "")
            if not entry_key:
                continue
            try:
                db.delete_service_state_entry(
                    self.MEDIA_DESCRIPTION_STATE_SERVICE,
                    self.MEDIA_DESCRIPTION_STATE_SCOPE,
                    entry_key,
                )
            except Exception:
                pass

    def build_media_description_key(
        self,
        media_type: str,
        media_url: str,
        prompt: str = "",
    ) -> tuple[str, str, str]:
        return (
            (media_type or "").strip(),
            (media_url or "").strip(),
            self._normalize_media_prompt(prompt),
        )

    def get_pending_media_description_task(
        self,
        key: tuple[str, str, str],
    ) -> Optional[asyncio.Task]:
        self._cleanup_pending_media_description_tasks()
        tasks = getattr(self, "_pending_media_description_tasks", None) or {}
        task = tasks.get(key)
        if task is not None:
            return task
        state = self._load_media_description_state(key)
        if state and state.get("status") in {"running", "submitting"}:
            self._mark_media_description_interrupted(key, state)
        return None

    def set_pending_media_description_task(
        self,
        key: tuple[str, str, str],
        task: asyncio.Task,
        *,
        media_type: str,
        media_id: str,
        prompt: str = "",
        request_context: Dict[str, Any] | None = None,
    ):
        tasks = getattr(self, "_pending_media_description_tasks", None)
        if tasks is None:
            tasks = {}
            self._pending_media_description_tasks = tasks
        pending_meta = getattr(self, "_pending_media_description_meta", None)
        if pending_meta is None:
            pending_meta = {}
            self._pending_media_description_meta = pending_meta
        normalized_request = self._normalize_media_request_context(request_context)
        now = time.time()
        tasks[key] = task
        pending_meta[key] = {
            "media_type": media_type,
            "media_id": media_id,
            "prompt": self._normalize_media_prompt(prompt),
            "status": "running",
            "request": normalized_request,
        }
        existing = self._load_media_description_state(key) or {}
        request = dict(existing.get("request") or {})
        if any(normalized_request.values()):
            request.update({k: v for k, v in normalized_request.items() if v})
        state = {
            **existing,
            "entry_key": existing.get("entry_key") or self._media_description_entry_key(key),
            "key": list(key),
            "media_type": media_type,
            "media_id": media_id,
            "prompt": self._normalize_media_prompt(prompt),
            "status": "running",
            "delivery_status": "none",
            "result": "",
            "request": request,
            "self_id": normalized_request.get("self_id") or request.get("self_id") or 0,
            "recovery_attempts": 0,
            "recovery_started_at": None,
            "started_at": now,
            "completed_at": None,
            "delivered_at": None,
            "error": "",
        }
        state.setdefault("created_at", now)
        self._save_media_description_state(state)

    def clear_pending_media_description_task(self, key: tuple[str, str, str]):
        getattr(self, "_pending_media_description_tasks", {}).pop(key, None)
        getattr(self, "_pending_media_description_meta", {}).pop(key, None)

    def media_description_submission_blocked(
        self,
        key: tuple[str, str, str],
        *,
        request_context: Dict[str, Any] | None = None,
    ) -> bool:
        state = self._load_media_description_state(key)
        if not state:
            return False
        if state.get("status") == "recovering":
            return True
        if state.get("status") in {"running", "submitting"}:
            task = (getattr(self, "_pending_media_description_tasks", None) or {}).get(key)
            if task is not None and not getattr(task, "done", lambda: False)():
                return True
            state = self._mark_media_description_interrupted(key, state)
        if not state or state.get("status") != "interrupted":
            return False
        current = self._normalize_media_request_context(request_context)
        saved = dict(state.get("request") or {})
        current_message_id = int(current.get("message_id") or 0)
        saved_message_id = int(saved.get("message_id") or 0)
        if not current_message_id or not saved_message_id:
            return True
        return current_message_id == saved_message_id

    def mark_media_description_failed(
        self,
        key: tuple[str, str, str],
        error: Any,
    ) -> None:
        state = self._load_media_description_state(key)
        if not state or state.get("status") in {"delivered", "delivering", "delivery_unknown"}:
            return
        state.update(
            status="failed",
            error=f"{type(error).__name__}: {error}"[:500] if error is not None else "failed",
        )
        self._save_media_description_state(state)

    def list_media_description_tasks(
        self,
        *,
        include_delivered: bool = False,
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        states = self._list_media_description_states()
        rows: List[Dict[str, Any]] = []
        pending_tasks = getattr(self, "_pending_media_description_tasks", None) or {}
        for state in states:
            status = str(state.get("status") or "")
            if not status or (status == "delivered" and not include_delivered):
                continue
            row = dict(state)
            key = tuple(row.get("key") or ())
            task = pending_tasks.get(key) if key else None
            if status == "running" and (
                task is None or getattr(task, "done", lambda: False)()
            ):
                if key:
                    row = self._mark_media_description_interrupted(key, row) or row
                status = "interrupted"
            row["status"] = status
            rows.append(row)
        states_by_key = {
            tuple(row.get("key") or ()): row
            for row in rows if isinstance(row.get("key"), list)
        }
        pending_meta = getattr(self, "_pending_media_description_meta", None) or {}
        for key, meta in pending_meta.items():
            if not isinstance(meta, dict) or key in states_by_key:
                continue
            rows.append(
                {
                    "key": list(key),
                    "media_type": meta.get("media_type") or key[0],
                    "media_id": meta.get("media_id") or "",
                    "prompt": meta.get("prompt") or key[2],
                    "status": meta.get("status") or "running",
                    "result": "",
                    "request": dict(meta.get("request") or {}),
                }
            )
        max_items = max(1, int(limit or 1))
        return rows[:max_items]

    def _media_request_was_delivered(self, state: Dict[str, Any]) -> bool:
        request = dict(state.get("request") or {})
        message_id = int(request.get("message_id") or 0)
        if not message_id:
            return False
        db = self._media_description_db()
        self_id = int(request.get("self_id") or getattr(self, "bot_self_id", 0) or 0)
        if db is None or not self_id:
            return False
        try:
            tasks = db.get_service_state_entry("ai", "conversation", f"{self_id}:tasks")
        except Exception:
            return False
        if not isinstance(tasks, list):
            return False
        for task in tasks:
            if not isinstance(task, dict) or not task.get("delivered"):
                continue
            source_ids = {
                int(value or 0)
                for field in ("message_id", "source_message_ids", "replied_message_ids")
                for value in (
                    task.get(field)
                    if isinstance(task.get(field), (list, tuple, set))
                    else [task.get(field)]
                )
                if str(value or "").lstrip("-").isdigit()
            }
            if message_id in source_ids:
                return True
        return False

    @staticmethod
    def _media_receipt_message_id(receipt: Any) -> Optional[int]:
        if isinstance(receipt, dict):
            value = receipt.get("message_id")
        else:
            value = getattr(receipt, "message_id", None)
        try:
            return int(value) if value not in (None, "") else None
        except (TypeError, ValueError):
            return None

    def _record_recovered_media_conversation(
        self,
        state: Dict[str, Any],
        result: str,
        response_id: Optional[int],
    ) -> None:
        request = dict(state.get("request") or {})
        group = self._media_description_group()
        if group is None:
            return
        self_id = int(request.get("self_id") or getattr(self, "bot_self_id", 0) or 0)
        user_id = int(request.get("user_id") or 0)
        message_id = int(request.get("message_id") or 0)
        if not self_id or not user_id or not message_id:
            return
        try:
            from .conversation_state import get_conversation_state

            conversation = get_conversation_state(group, self_id)
            conversation.complete_media(
                message_id=message_id,
                user_id=user_id,
                request=str(request.get("request_text") or ""),
                kind="图片" if state.get("media_type") == "image" else "视频",
                reply=result[:1600],
                response_id=response_id,
            )
        except Exception as exc:
            print(f"[AI媒体任务] 补记对话结果失败: {type(exc).__name__}")

    async def _deliver_recovered_media_description(self, state: Dict[str, Any]) -> bool:
        request = dict(state.get("request") or {})
        result = str(state.get("result") or "").strip()
        if not result or not self._media_request_has_identity(request):
            return False
        state.update(status="delivering", delivery_status="sending")
        self._save_media_description_state(state)
        message_id = int(request.get("message_id") or 0)
        user_id = int(request.get("user_id") or 0)
        receipt = None
        if message_id and callable(getattr(self, "send_quoted_text", None)):
            try:
                receipt = await self.send_quoted_text(result[:1800], message_id)
            except Exception:
                receipt = None
        if receipt is None:
            sender = getattr(self, "send_text", None) or getattr(self, "send", None)
            if not callable(sender):
                state.update(status="completed", delivery_status="pending")
                self._save_media_description_state(state)
                return False
            try:
                try:
                    receipt = await sender(result[:1800], at_user_id=user_id, record_history=True)
                except TypeError:
                    receipt = await sender(result[:1800])
            except Exception:
                receipt = None
        if receipt is None:
            state.update(status="completed", delivery_status="pending")
            self._save_media_description_state(state)
            return False
        response_id = self._media_receipt_message_id(receipt)
        state.update(
            status="delivered",
            delivery_status="delivered",
            response_id=response_id,
            delivered_at=time.time(),
            error="",
        )
        self._save_media_description_state(state)
        self._record_recovered_media_conversation(state, result, response_id)
        return True

    async def recover_media_description_tasks(self, *, describe_func=None) -> Dict[str, int]:
        summary = {
            "interrupted": 0,
            "already_delivered": 0,
            "recovered": 0,
            "delivered": 0,
            "delivery_unknown": 0,
            "failed": 0,
        }
        active_keys = set((getattr(self, "_pending_media_description_tasks", None) or {}).keys())
        for state in self._list_media_description_states():
            key = tuple(state.get("key") or ())
            status = state.get("status")
            recovery_attempts = int(state.get("recovery_attempts") or 0)
            recoverable_interrupted = (
                status == "interrupted"
                and recovery_attempts < self.MEDIA_DESCRIPTION_RECOVERY_LIMIT
                and state.get("error") == "process_restarted_before_completion"
            )
            if status in {"running", "submitting", "recovering"} or recoverable_interrupted:
                if key and key in active_keys:
                    continue
                if (
                    not callable(describe_func)
                    or len(key) != 3
                    or not str(key[1] or "").strip()
                    or recovery_attempts >= self.MEDIA_DESCRIPTION_RECOVERY_LIMIT
                ):
                    if key:
                        self._mark_media_description_interrupted(key, state)
                    else:
                        state.update(status="interrupted", error="process_restarted_before_completion")
                        self._save_media_description_state(state)
                    summary["interrupted"] += 1
                    continue
                state.update(
                    status="recovering",
                    stage="recovering",
                    recovery_attempts=recovery_attempts + 1,
                    recovery_started_at=time.time(),
                    delivery_status="running",
                    error="",
                )
                self._save_media_description_state(state)
                try:
                    result = await describe_func(key[0], key[1], str(key[2] or "") or None)
                except Exception as exc:
                    current = self._load_media_description_state(key) or state
                    current.update(
                        status="failed",
                        stage="failed",
                        error=f"{type(exc).__name__}: {exc}"[:500],
                    )
                    self._save_media_description_state(current)
                    summary["failed"] += 1
                    continue
                result_text = str(result or "").strip()
                if not result_text or result_text.startswith((
                    "❌", "识别失败", "分析失败", "视频分析失败", "图片分析失败",
                    "视频识别失败", "图片识别失败", "未找到可在线", "无法识别",
                )):
                    current = self._load_media_description_state(key) or state
                    current.update(
                        status="failed",
                        stage="failed",
                        error="recovered_media_description_invalid",
                    )
                    self._save_media_description_state(current)
                    summary["failed"] += 1
                    continue
                self.set_completed_media_description(
                    key,
                    result_text,
                    media_type=str(state.get("media_type") or key[0]),
                    media_id=str(state.get("media_id") or ""),
                    prompt=str(state.get("prompt") or key[2] or ""),
                    request_context=dict(state.get("request") or {}),
                )
                current = self._load_media_description_state(key) or state
                summary["recovered"] += 1
                if await self._deliver_recovered_media_description(current):
                    summary["delivered"] += 1
                else:
                    summary["failed"] += 1
                continue
            if status == "delivering":
                state.update(
                    status="delivery_unknown",
                    delivery_status="unknown",
                    error="delivery_state_unknown_after_restart",
                )
                self._save_media_description_state(state)
                summary["delivery_unknown"] += 1
                continue
            if status != "completed" or not str(state.get("result") or "").strip():
                continue
            if self._media_request_was_delivered(state):
                state.update(
                    status="delivered",
                    delivery_status="delivered",
                    delivered_at=state.get("delivered_at") or time.time(),
                )
                self._save_media_description_state(state)
                summary["already_delivered"] += 1
                continue
            if await self._deliver_recovered_media_description(state):
                summary["delivered"] += 1
            else:
                summary["failed"] += 1
        return summary

    def build_pending_media_status_message(self) -> str:
        self._cleanup_pending_media_description_tasks()
        pending_meta = getattr(self, "_pending_media_description_meta", None) or {}
        completed_meta = getattr(self, "_completed_media_description_meta", None) or {}
        completed_order = getattr(self, "_completed_media_description_order", None) or []
        persisted = self.list_media_description_tasks(limit=self.COMPLETED_MEDIA_DESCRIPTION_MAX * 2)
        active_rows = [
            row for row in persisted
            if row.get("status") in {"running", "interrupted", "failed"}
        ]
        completed_rows = [
            row for row in persisted
            if row.get("status") in {"completed", "delivering", "delivery_unknown"}
        ]
        if not pending_meta and not completed_meta and not active_rows and not completed_rows:
            return ""

        lines: List[str] = []
        seen_active = set()
        if pending_meta or active_rows:
            lines.append("以下媒体描述任务状态：")
            for row in active_rows:
                key = tuple(row.get("key") or ())
                if key in pending_meta:
                    seen_active.add(key)
                media_type = row.get("media_type", "")
                media_label = "图片" if media_type == "image" else "视频"
                media_id = row.get("media_id") or "未命名媒体"
                prompt = row.get("prompt", "")
                if row.get("status") == "interrupted":
                    lines.append(f"- {media_label} {media_id} 上次分析已中断，尚未取得结果，不要重复提交同一请求。")
                elif row.get("status") == "failed":
                    lines.append(f"- {media_label} {media_id} 上次分析失败，尚无可用结果。")
                elif prompt:
                    lines.append(f"- {media_label} {media_id} 正在分析中，提示词：{prompt[:40]}")
                else:
                    lines.append(f"- {media_label} {media_id} 正在分析中")
            for meta in pending_meta.values():
                key = next((item_key for item_key, item in pending_meta.items() if item is meta), None)
                if key in seen_active:
                    continue
                media_type = meta.get("media_type", "")
                media_label = "图片" if media_type == "image" else "视频"
                media_id = meta.get("media_id") or "未命名媒体"
                prompt = meta.get("prompt", "")
                if meta.get("status") == "interrupted":
                    lines.append(f"- {media_label} {media_id} 上次分析已中断，尚未取得结果，不要重复提交同一请求。")
                elif prompt:
                    prompt = prompt[:40]
                    lines.append(f"- {media_label} {media_id} 正在分析中，提示词：{prompt}")
                else:
                    lines.append(f"- {media_label} {media_id} 正在分析中")

        if completed_meta or completed_rows:
            if lines:
                lines.append("")
            lines.append("以下媒体描述任务已完成：")
            seen_completed = set()
            for row in completed_rows:
                key = tuple(row.get("key") or ())
                seen_completed.add(key)
                media_type = row.get("media_type", "")
                media_label = "图片" if media_type == "image" else "视频"
                media_id = row.get("media_id") or "未命名媒体"
                result = str(row.get("result") or "").strip()
                if result:
                    lines.append(f"- {media_label} {media_id} 已分析完成：{result[:180]}")
                else:
                    lines.append(f"- {media_label} {media_id} 已分析完成")
            for key in reversed(list(completed_order)):
                if key in seen_completed:
                    continue
                meta = completed_meta.get(key) or {}
                result = str((getattr(self, "_completed_media_description_results", None) or {}).get(key) or "")
                media_type = meta.get("media_type", "")
                media_label = "图片" if media_type == "image" else "视频"
                media_id = meta.get("media_id") or "未命名媒体"
                prompt = meta.get("prompt", "")
                if result:
                    lines.append(f"- {media_label} {media_id} 已分析完成：{result[:180]}")
                elif prompt:
                    lines.append(f"- {media_label} {media_id} 已分析完成，提示词：{prompt[:40]}")
                else:
                    lines.append(f"- {media_label} {media_id} 已分析完成")

        lines.append("如果当前用户是在追问上述同一媒体，优先基于已有工具结果回答，不要重复调用 describe_image 或 describe_video。")
        if pending_meta or any(row.get("status") == "running" for row in active_rows):
            lines.append("对于仍在进行中的媒体，直接说明还在分析中即可。")
        if any(row.get("status") == "interrupted" for row in active_rows):
            lines.append("中断任务没有结果，不能声称已经看过。")
        return "\n".join(lines)

    def buffer_chat_message(
        self,
        nickname: str,
        user_id: int,
        message: str,
        image_urls: List[str] = None,
        video_urls: List[str] = None,
        *,
        member_identity: Dict[str, Any] | None = None,
    ):
        if not self.group_mode:
            return

        if image_urls:
            for url in image_urls:
                image_id = self.register_image(url)
                message += f" [图片:{image_id}]"

        if video_urls:
            for url in video_urls:
                video_id = self.register_video(url)
                message += f" [视频:{video_id}]"

        buffer_entry = {
            "identity": self._normalize_group_buffer_identity(nickname, user_id, member_identity),
            "message": self._normalize_inline_text(message),
        }
        self._chat_buffer.append(buffer_entry)
        while len(self._chat_buffer) > self.CHAT_BUFFER_MAX_MESSAGES:
            self._chat_buffer.pop(0)

        total_len = sum(
            len(self._build_group_user_message(entry["identity"], entry["message"]))
            for entry in self._chat_buffer
        )
        while total_len > self.CHAT_BUFFER_MAX_LENGTH and self._chat_buffer:
            removed = self._chat_buffer.pop(0)
            total_len -= len(self._build_group_user_message(removed["identity"], removed["message"]))

    def _build_assistant_message_content(
        self,
        message: str = "",
        *,
        image_urls: List[str] = None,
        video_urls: List[str] = None,
        markers: List[str] = None,
    ) -> str:
        parts: List[str] = []
        normalized_message = self._normalize_media_prompt(message)
        if normalized_message:
            parts.append(normalized_message)

        for marker in markers or []:
            marker_text = str(marker or "").strip()
            if marker_text:
                parts.append(marker_text)

        for url in image_urls or []:
            image_id = self.register_image(url)
            parts.append(f"[图片:{image_id}]")

        for url in video_urls or []:
            video_id = self.register_video(url)
            parts.append(f"[视频:{video_id}]")

        return " ".join(parts).strip()

    def record_assistant_output(
        self,
        message: str = "",
        *,
        image_urls: List[str] = None,
        video_urls: List[str] = None,
        markers: List[str] = None,
        message_id: Any = None,
        remember_only: bool = False,
    ) -> bool:
        if self._has_recorded_assistant_message_id(message_id):
            return False

        self._remember_recorded_assistant_message_id(message_id)
        if remember_only:
            return self._has_recorded_assistant_message_id(message_id)

        content = self._build_assistant_message_content(
            message,
            image_urls=image_urls,
            video_urls=video_urls,
            markers=markers,
        )
        if not content:
            return False

        if getattr(self, '_turn_active', False):
            return True

        self.add_message(make_dict("assistant", content))
        return True

    def flush_chat_buffer(self):
        if not self._chat_buffer:
            return

        lines = ["[群聊记录]"]
        for entry in self._chat_buffer:
            lines.append(self._build_group_user_message(entry["identity"], entry["message"]))

        chat_record = "\n".join(lines)
        self.add_message(make_dict("user", chat_record))
        self._chat_buffer.clear()


async def restore_media_description_tasks(bot: Any, manager: Any, group_ids: List[int]) -> int:
    from src.support.core import Services
    from .assistant import get_ai_assistant_manager

    assistant_manager = get_ai_assistant_manager()
    recovered = 0
    bot_id = getattr(bot, "self_id", None)
    for group_id in group_ids:
        try:
            group = manager.get_group(int(group_id), self_id=bot_id)
            if getattr(group, "db", None) is None:
                continue
            assistant = assistant_manager.get_group_server(int(group_id), self_id=bot_id)
            bind_runtime_bot = getattr(assistant, "_bind_runtime_bot", None)
            if callable(bind_runtime_bot):
                bind_runtime_bot(bot)
            vision_service = None
            try:
                vision_service = await manager.get_service(
                    int(group_id),
                    Services.Vision,
                    self_id=bot_id,
                )
            except Exception:
                vision_service = None

            async def describe(media_type: str, media_url: str, prompt: str | None):
                method = getattr(vision_service, f"_describe_{media_type}_api", None)
                if not callable(method):
                    raise RuntimeError("视觉服务不可用")
                return await method(media_url, prompt)

            summary = await assistant.recover_media_description_tasks(
                describe_func=describe if vision_service is not None else None,
            )
            recovered += int(summary.get("delivered") or 0)
        except Exception as exc:
            print(f"[AI媒体任务] 群 {group_id} 恢复失败: {type(exc).__name__}")
    return recovered


def mark_media_description_delivered(
    db: Any,
    self_id: Any,
    message_id: Any,
    *,
    response_id: Any = None,
) -> None:
    if db is None or not str(message_id or "").lstrip("-").isdigit():
        return
    target_message_id = int(message_id)
    target_bot_id = str(self_id or "")
    if not target_message_id or not hasattr(db, "list_service_state_entries"):
        return
    try:
        rows = db.list_service_state_entries("ai", "media_description_tasks")
    except Exception:
        return
    for row in rows:
        state = row.get("value") if isinstance(row, dict) else None
        entry_key = str(row.get("entry_key") or "") if isinstance(row, dict) else ""
        if not entry_key or not isinstance(state, dict):
            continue
        request = dict(state.get("request") or {})
        state_bot_id = str(state.get("self_id") or request.get("self_id") or "")
        if target_bot_id and state_bot_id and state_bot_id != target_bot_id:
            continue
        if GroupStateMixin._media_request_int(request.get("message_id")) != target_message_id:
            continue
        if state.get("status") not in {"completed", "delivering"}:
            continue
        state = dict(state)
        state.update(
            entry_key=entry_key,
            status="delivered",
            delivery_status="delivered",
            response_id=response_id if response_id is not None else state.get("response_id"),
            delivered_at=time.time(),
            error="",
            updated_at=time.time(),
        )
        try:
            db.upsert_service_state_entry("ai", "media_description_tasks", entry_key, state)
        except Exception:
            continue


__all__ = [
    "GroupStateMixin",
    "mark_media_description_delivered",
    "restore_media_description_tasks",
]
