"""Suno 音乐生成服务。"""

import asyncio
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import aiohttp
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

from src.support.core import Services, ai_tool
from src.support.model_cost import CostLedger

from .base import BaseService, check_enabled, config_property, service_action


_DEFAULT_SUNO_API_BASE_URL = os.getenv("SUNO_API_BASE_URL", "http://127.0.0.1:3000").strip()
_READY_AUDIO_STATUSES = {"complete"}
_FAILED_AUDIO_STATUSES = {"error", "failed"}
_SUNO_UPLOAD_FOLDER = "Suno音乐"
_SUNO_AUDIO_ARTIST = "雪豹"
_SAFE_FILE_NAME_RE = re.compile(r'[\\/:*?"<>|]+')
_SUPPORTED_AUDIO_SUFFIXES = {".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg"}
_SUNO_JOB_SERVICE = "suno"
_SUNO_JOB_SCOPE = "music_jobs"
_generation_workers = {}


class SunoService(BaseService):
    service_type = Services.Suno
    service_toggle_name = "Suno音乐服务"
    default_config = {
        "enabled": False,
        "base_url": _DEFAULT_SUNO_API_BASE_URL or "http://127.0.0.1:3000",
        "request_timeout_seconds": 30,
        "poll_interval_seconds": 5,
        "max_wait_seconds": 180,
    }
    settings_schema = [
        {
            "key": "base_url",
            "title": "API地址",
            "description": "suno-api 服务地址，例如 http://127.0.0.1:3000。",
            "type": "text",
            "group": "连接设置",
            "placeholder": "http://127.0.0.1:3000",
        },
        {
            "key": "request_timeout_seconds",
            "title": "请求超时",
            "description": "单次 HTTP 请求超时时间（秒）。",
            "type": "int",
            "group": "连接设置",
            "min_value": 5,
            "max_value": 300,
        },
        {
            "key": "poll_interval_seconds",
            "title": "轮询间隔",
            "description": "查询生成状态的轮询间隔（秒）。",
            "type": "int",
            "group": "连接设置",
            "min_value": 1,
            "max_value": 60,
        },
        {
            "key": "max_wait_seconds",
            "title": "最长等待",
            "description": "等待音频生成完成的最长时间（秒）。",
            "type": "int",
            "group": "连接设置",
            "min_value": 10,
            "max_value": 600,
        },
    ]

    def _native_cost_ledger(self):
        injected = getattr(self, "_cost_ledger", None)
        if injected is not None:
            return injected
        from ._ai.model_requests import current_model_run

        run = current_model_run()
        if run is not None and getattr(run, "ledger", None) is not None:
            return run.ledger
        db_path = getattr(getattr(getattr(self, "group", None), "db", None), "db_path", None)
        if not db_path:
            return None
        path = Path(db_path)
        root = path.parents[2] if path.parent.parent.name == "group_management" else Path("data")
        return CostLedger(root)

    def _start_native_observation(
        self,
        *,
        request,
        job_id,
        flow,
        operation,
        unit,
        dedupe_key=None,
    ):
        try:
            ledger = self._native_cost_ledger()
            if ledger is None:
                return None, None
            attempt = ledger.start_native(
                provider="suno",
                model="",
                flow=flow,
                operation=operation,
                unit=unit,
                units=1,
                task_id=str(request.get("task_id") or ""),
                job_id=str(job_id or ""),
                bot_id=request.get("self_id") or 0,
                group_id=request.get("group_id") or 0,
                user_id=request.get("user_id") or 0,
                dedupe_key=dedupe_key,
            )
            return ledger, attempt
        except Exception:
            return None, None

    @staticmethod
    def _finish_native_observation(
        ledger,
        attempt,
        status,
        *,
        model="",
        provider_job_id="",
        provider_request_id="",
        credits=None,
        credits_source="unknown",
        error_type="",
    ):
        if ledger is None or not attempt:
            return
        try:
            ledger.finish_native(
                attempt,
                status=status,
                model=model,
                provider_job_id=provider_job_id,
                provider_request_id=provider_request_id,
                credits=credits,
                credits_source=credits_source,
                error_type=error_type,
            )
        except Exception:
            pass

    @staticmethod
    def _extract_native_credits(payload):
        if not isinstance(payload, dict):
            return None, "unknown"
        for key in ("credits_used", "credits_consumed", "cost_credits", "credit_cost"):
            value = payload.get(key)
            if isinstance(value, bool) or value in (None, ""):
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                continue
            if number >= 0:
                return number, "provider_response"
        return None, "unknown"

    enabled = config_property("enabled")
    base_url = config_property("base_url")
    request_timeout_seconds = config_property("request_timeout_seconds")
    poll_interval_seconds = config_property("poll_interval_seconds")
    max_wait_seconds = config_property("max_wait_seconds")

    @staticmethod
    def _coerce_int(value: Any, default: int, *, minimum: int = 1) -> int:
        try:
            result = int(value)
        except (TypeError, ValueError):
            result = default
        return max(minimum, result)

    def _get_base_url(self) -> str:
        return str(self.base_url or _DEFAULT_SUNO_API_BASE_URL or "http://127.0.0.1:3000").strip().rstrip("/")

    def _get_timeout(self) -> aiohttp.ClientTimeout:
        timeout_seconds = self._coerce_int(
            self.get_config_value("request_timeout_seconds", self.default_config["request_timeout_seconds"]),
            int(self.default_config["request_timeout_seconds"]),
            minimum=5,
        )
        return aiohttp.ClientTimeout(total=timeout_seconds)

    def _get_poll_interval_seconds(self) -> int:
        return self._coerce_int(
            self.get_config_value("poll_interval_seconds", self.default_config["poll_interval_seconds"]),
            int(self.default_config["poll_interval_seconds"]),
            minimum=1,
        )

    def _get_max_wait_seconds(self) -> int:
        return self._coerce_int(
            self.get_config_value("max_wait_seconds", self.default_config["max_wait_seconds"]),
            int(self.default_config["max_wait_seconds"]),
            minimum=10,
        )

    @staticmethod
    def _safe_int(value: Any, default: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    def _generation_db(self):
        db = getattr(getattr(self, "group", None), "db", None)
        required = ("get_service_state_entry", "upsert_service_state_entry")
        return db if db is not None and all(hasattr(db, name) for name in required) else None

    def _save_generation_job(self, job: dict[str, Any]) -> None:
        db = self._generation_db()
        job_id = str(job.get("job_id") or "")
        if db is None or not job_id:
            return
        job["updated_at"] = time.time()
        try:
            db.upsert_service_state_entry(
                _SUNO_JOB_SERVICE,
                _SUNO_JOB_SCOPE,
                job_id,
                job,
            )
        except Exception as exc:
            print(f"[Suno] 任务状态保存失败: {type(exc).__name__}")

    def _load_generation_job(self, job_id: str) -> dict[str, Any] | None:
        db = self._generation_db()
        if db is None or not str(job_id or "").strip():
            return None
        try:
            value = db.get_service_state_entry(
                _SUNO_JOB_SERVICE,
                _SUNO_JOB_SCOPE,
                str(job_id),
            )
        except Exception:
            return None
        if not isinstance(value, dict):
            return None
        job = dict(value)
        job["job_id"] = str(job_id)
        return job

    def _list_generation_jobs(self) -> list[dict[str, Any]]:
        db = self._generation_db()
        if db is None or not hasattr(db, "list_service_state_entries"):
            return []
        try:
            rows = db.list_service_state_entries(_SUNO_JOB_SERVICE, _SUNO_JOB_SCOPE)
        except Exception:
            return []
        jobs = []
        for row in rows:
            value = row.get("value") if isinstance(row, dict) else None
            if not isinstance(value, dict):
                continue
            job = dict(value)
            job["job_id"] = str(row.get("entry_key") or job.get("job_id") or "")
            jobs.append(job)
        jobs.sort(key=lambda item: float(item.get("updated_at") or 0), reverse=True)
        return jobs

    def _find_generation_job(
        self,
        *,
        job_id: str = "",
        message_id: int = 0,
        user_id: int = 0,
        self_id: int = 0,
        group_id: int = 0,
    ) -> dict[str, Any] | None:
        candidates = [self._load_generation_job(str(job_id))] if str(job_id or "").strip() else self._list_generation_jobs()
        target_message_id = self._safe_int(message_id, 0)
        for job in candidates:
            if not isinstance(job, dict):
                continue
            request = dict(job.get("original_request") or job.get("request") or {})
            job_self_id = self._safe_int(job.get("self_id") or request.get("self_id"), 0)
            job_group_id = self._safe_int(job.get("group_id") or request.get("group_id"), 0)
            job_user_id = self._safe_int(job.get("user_id") or request.get("user_id"), 0)
            job_message_id = self._safe_int(job.get("message_id") or request.get("message_id"), 0)
            if self_id and job_self_id and self_id != job_self_id:
                continue
            if group_id and job_group_id and group_id != job_group_id:
                continue
            if user_id and job_user_id and user_id != job_user_id:
                continue
            if target_message_id and job_message_id != target_message_id:
                continue
            return job
        return None

    @staticmethod
    def _generation_item_snapshot(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        fields = (
            "id", "status", "title", "prompt", "gpt_description_prompt",
            "audio_url", "video_url", "image_url", "duration", "model_name",
            "tags", "error_message", "created_at",
        )
        snapshot = []
        for item in items or []:
            if not isinstance(item, dict):
                continue
            snapshot.append({key: item[key] for key in fields if key in item})
        return snapshot

    def _normalize_generation_request_context(
        self,
        request_context: dict[str, Any] | None,
        *,
        prompt: str,
    ) -> dict[str, Any]:
        context = dict(request_context or {}) if isinstance(request_context, dict) else {}
        event = context.get("event")
        service_config = context.get("service_config") or {}
        try:
            from ._ai.model_requests import (
                current_model_run,
                current_task_id,
                task_id_for_message,
            )

            run = current_model_run()
            task_id = str(context.get("_task_id") or current_task_id() or "").strip()
        except Exception:
            run = None
            task_id_for_message = None
            task_id = str(context.get("_task_id") or context.get("task_id") or "").strip()
        group = getattr(self, "group", None)
        self_id = self._safe_int(
            context.get("self_id"),
            self._safe_int(getattr(event, "self_id", 0), self._safe_int(getattr(group, "self_id", 0), 0)),
        )
        if not self_id and run is not None:
            self_id = self._safe_int(getattr(run, "bot_id", 0), 0)
        group_id = self._safe_int(
            context.get("group_id"),
            self._safe_int(getattr(event, "group_id", 0), self._safe_int(getattr(group, "group_id", 0), 0)),
        )
        if not group_id and run is not None:
            group_id = self._safe_int(getattr(run, "group_id", 0), 0)
        user_id = self._safe_int(
            context.get("user_id"),
            self._safe_int(getattr(event, "user_id", 0), 0),
        )
        if not user_id and run is not None:
            user_id = self._safe_int(getattr(run, "user_id", 0), 0)
        message_id = self._safe_int(
            context.get("message_id"),
            self._safe_int(getattr(event, "message_id", 0), 0),
        )
        if not task_id and message_id and callable(task_id_for_message):
            task_id = str(task_id_for_message(
                "suno_music",
                self_id=self_id,
                group_id=group_id,
                user_id=user_id,
                message_id=message_id,
            ) or "")
        request_text = (
            service_config.get("_conversation_user_text")
            or context.get("message")
            or context.get("request_text")
            or prompt
        )
        return {
            "self_id": self_id,
            "group_id": group_id,
            "user_id": user_id,
            "message_id": message_id,
            "task_id": task_id,
            "request_text": " ".join(str(request_text or "").split())[:1000],
        }

    @staticmethod
    def _generation_job_id(
        request: dict[str, Any],
        *,
        prompt: str,
        make_instrumental: bool,
        title: str,
        tags: str,
        negative_tags: str,
    ) -> str:
        anchor = request.get("message_id") or request.get("task_id")
        if not anchor:
            return f"suno:{uuid.uuid4().hex}"
        payload = [
            request.get("self_id") or 0,
            request.get("group_id") or 0,
            request.get("user_id") or 0,
            anchor,
            prompt,
            int(bool(make_instrumental)),
            title,
            tags,
            negative_tags,
        ]
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return "suno:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    def _new_generation_job(
        self,
        job_id: str,
        request: dict[str, Any],
        *,
        prompt: str,
        make_instrumental: bool,
        title: str,
        tags: str,
        negative_tags: str,
    ) -> dict[str, Any]:
        now = time.time()
        return {
            "job_id": job_id,
            "task_id": str(request.get("task_id") or ""),
            "prompt": prompt,
            "make_instrumental": bool(make_instrumental),
            "title": title,
            "tags": tags,
            "negative_tags": negative_tags,
            "clip_ids": [],
            "items": [],
            "status": "submitting",
            "stage": "submitting",
            "ready": False,
            "uploaded": False,
            "notified": False,
            "upload_attempted": False,
            "notification_attempted": False,
            "file_name": "",
            "response_id": None,
            "error": "",
            "delivery_status": "",
            "unknown_stage": "",
            "pending_notified": False,
            "failure_notified": False,
            "failure_notification_attempted": False,
            "original_request": dict(request),
            "request": dict(request),
            "self_id": request.get("self_id") or 0,
            "group_id": request.get("group_id") or 0,
            "user_id": request.get("user_id") or 0,
            "message_id": request.get("message_id") or 0,
            "request_text": request.get("request_text") or "",
            "created_at": now,
            "updated_at": now,
        }

    @staticmethod
    def _generation_result_from_job(
        job: dict[str, Any],
        *,
        message: str = "",
    ) -> dict[str, Any]:
        status = str(job.get("status") or job.get("stage") or "pending_generation")
        items = list(job.get("items") or [])
        clip_ids = [str(value) for value in job.get("clip_ids") or [] if str(value or "").strip()]
        ready = bool(job.get("ready")) or SunoService._has_ready_audio(items)
        uploaded = bool(job.get("uploaded"))
        pending = status in {"submitting", "submitted", "pending_generation", "uploading"}
        if status == "failed":
            detail = str(job.get("error") or "生成失败")
            default_message = detail if detail.startswith("生成失败") else f"生成失败：{detail}"
        elif status == "submission_unknown":
            default_message = "无法确认上次提交是否已生效，为避免重复生成或重复扣费，不会自动重新提交"
        elif status == "delivery_unknown":
            default_message = "外部操作结果无法确认，已停止自动重试，请先核对实际结果"
        elif status == "ready_upload_failed":
            default_message = "已生成音乐，但上传群文件失败，请稍后重试"
        elif status == "uploaded":
            default_message = "已生成音乐并上传到群文件"
        elif status == "ready_not_uploaded":
            default_message = "音乐已生成，尚未上传群文件"
        elif status == "uploading":
            default_message = "音乐已生成，正在上传群文件"
        else:
            default_message = "音乐已提交生成，但等待时间内尚未拿到可上传的成品音频"
        success = status not in {"failed", "submission_unknown", "delivery_unknown", "ready_upload_failed"}
        return {
            "success": success,
            "pending": pending,
            "delivered": bool(job.get("notified")),
            "message": message or default_message,
            "data": {
                "items": items,
                "clip_ids": clip_ids,
                "ready": ready,
                "uploaded": uploaded,
                "notified": bool(job.get("notified")),
                "stage": str(job.get("stage") or status),
                "status": status,
                "file_name": str(job.get("file_name") or ""),
                "response_id": job.get("response_id"),
                "job_id": str(job.get("job_id") or ""),
                "task_id": str(job.get("task_id") or ""),
                "pending": pending,
                "delivery_status": str(job.get("delivery_status") or ""),
                "delivery_unknown": status == "delivery_unknown",
                "unknown_stage": str(job.get("unknown_stage") or ""),
            },
        }

    @staticmethod
    def _extract_response_id(receipt: Any) -> int | None:
        if isinstance(receipt, dict):
            value = receipt.get("message_id")
        else:
            value = getattr(receipt, "message_id", None)
        try:
            return int(value) if value not in (None, "") else None
        except (TypeError, ValueError):
            return None

    async def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> Any:
        url = f"{self._get_base_url()}{path}"
        headers = {"Content-Type": "application/json"}
        try:
            async with aiohttp.ClientSession(timeout=self._get_timeout()) as session:
                async with session.request(
                    method.upper(),
                    url,
                    json=payload,
                    params=params,
                    headers=headers,
                ) as response:
                    raw_text = await response.text()
        except asyncio.TimeoutError as exc:
            raise RuntimeError(f"Suno API 请求超时：{url}") from exc
        except aiohttp.ClientError as exc:
            raise RuntimeError(f"Suno API 连接失败：{exc}") from exc

        try:
            data = json.loads(raw_text) if raw_text else None
        except json.JSONDecodeError:
            data = raw_text

        if response.status >= 400:
            detail = self._extract_error_text(data) or str(raw_text or "").strip() or "未知错误"
            raise RuntimeError(f"Suno API 请求失败（HTTP {response.status}）：{detail}")

        return data

    @staticmethod
    def _extract_error_text(payload: Any) -> str:
        if isinstance(payload, str):
            return payload.strip()
        if isinstance(payload, dict):
            for key in ("error", "message", "detail"):
                text = str(payload.get(key) or "").strip()
                if text:
                    return text
        return ""

    @staticmethod
    def _extract_audio_items(payload: Any) -> list[dict[str, Any]]:
        if isinstance(payload, list):
            return [item for item in payload if isinstance(item, dict)]
        if isinstance(payload, dict):
            for key in ("clips", "data", "items"):
                value = payload.get(key)
                if isinstance(value, list):
                    return [item for item in value if isinstance(item, dict)]
            if isinstance(payload.get("clip"), dict):
                return [payload["clip"]]
            if payload.get("id") and (
                payload.get("status") or payload.get("audio_url") or payload.get("video_url")
            ):
                return [payload]
        return []

    @staticmethod
    def _extract_lyrics_text(payload: Any) -> str:
        if isinstance(payload, str):
            return payload.strip()
        if isinstance(payload, dict):
            for key in ("lyrics", "text", "content"):
                text = str(payload.get(key) or "").strip()
                if text:
                    return text
            data = payload.get("data")
            if isinstance(data, str):
                return data.strip()
            if isinstance(data, dict):
                for key in ("lyrics", "text", "content"):
                    text = str(data.get(key) or "").strip()
                    if text:
                        return text
        return ""

    @staticmethod
    def _clip_status(item: dict[str, Any]) -> str:
        return str(item.get("status") or "unknown").strip().lower()

    @staticmethod
    def _clip_audio_url(item: dict[str, Any]) -> str:
        return str(item.get("audio_url") or "").strip()

    @classmethod
    def _is_ready_audio_item(cls, item: dict[str, Any]) -> bool:
        return cls._clip_status(item) in _READY_AUDIO_STATUSES and bool(cls._clip_audio_url(item))

    @staticmethod
    def _clip_page_url(item: dict[str, Any]) -> str:
        return str(item.get("video_url") or item.get("audio_url") or "").strip()

    @staticmethod
    def _clip_title(item: dict[str, Any]) -> str:
        for key in ("title", "prompt", "gpt_description_prompt"):
            value = str(item.get(key) or "").strip()
            if value:
                return value
        clip_id = str(item.get("id") or "").strip()
        if clip_id:
            return f"Suno片段 {clip_id[:8]}"
        return "Suno音乐"

    @staticmethod
    def _default_custom_title(prompt: str) -> str:
        normalized = " ".join(str(prompt or "").strip().split())
        if not normalized:
            return "Suno音乐"
        return normalized[:24]

    @classmethod
    def _has_ready_audio(cls, items: list[dict[str, Any]]) -> bool:
        for item in items:
            if cls._is_ready_audio_item(item):
                return True
        return False

    @classmethod
    def _all_failed(cls, items: list[dict[str, Any]]) -> bool:
        return bool(items) and all(cls._clip_status(item) in _FAILED_AUDIO_STATUSES for item in items)

    @classmethod
    def _all_finished(cls, items: list[dict[str, Any]]) -> bool:
        return bool(items) and all(
            cls._clip_status(item) in (_READY_AUDIO_STATUSES | _FAILED_AUDIO_STATUSES)
            for item in items
        )

    async def _get_audio_information(self, clip_ids: list[str]) -> list[dict[str, Any]]:
        if not clip_ids:
            return []
        payload = await self._request_json(
            "GET",
            "/api/get",
            params={"ids": ",".join(clip_ids)},
        )
        return self._extract_audio_items(payload)

    async def _poll_audio_information(self, clip_ids: list[str]) -> list[dict[str, Any]]:
        if not clip_ids:
            return []

        poll_interval = self._get_poll_interval_seconds()
        deadline = time.monotonic() + self._get_max_wait_seconds()
        last_items: list[dict[str, Any]] = []

        while True:
            items = await self._get_audio_information(clip_ids)
            if items:
                last_items = items
            if items and (self._has_ready_audio(items) or self._all_finished(items)):
                return items
            if time.monotonic() >= deadline:
                return last_items
            await asyncio.sleep(poll_interval)

    @classmethod
    def _pick_primary_item(cls, items: list[dict[str, Any]]) -> dict[str, Any] | None:
        for item in items:
            if cls._is_ready_audio_item(item):
                return item
        return items[0] if items else None

    @classmethod
    def _build_generation_lines(cls, items: list[dict[str, Any]]) -> list[str]:
        if not items:
            return ["Suno 没有返回任何音乐片段。"]

        lines = []
        primary = cls._pick_primary_item(items)
        if primary is not None:
            primary_title = cls._clip_title(primary)
            primary_status = cls._clip_status(primary)
            if cls._is_ready_audio_item(primary):
                lines.append(f"已生成 Suno 音乐：{primary_title}")
                lines.append(f"状态：{primary_status}")
                audio_url = cls._clip_audio_url(primary)
                if audio_url:
                    lines.append(f"直链：{audio_url}")
            else:
                lines.append(f"Suno 音乐仍在生成中：{primary_title}")
                lines.append(f"状态：{primary_status}")
                clip_id = str(primary.get('id') or '').strip()
                if clip_id:
                    lines.append(f"片段 ID：{clip_id}")
                lines.append("说明：当前还不是最终成品，待完整音频生成完成后再上传群文件。")

        if len(items) > 1:
            lines.append(f"共返回 {len(items)} 个候选片段：")
            for index, item in enumerate(items[:4], start=1):
                summary = f"{index}. {cls._clip_title(item)} [{cls._clip_status(item)}]"
                url = cls._clip_audio_url(item)
                if url and cls._is_ready_audio_item(item):
                    summary = f"{summary} {url}"
                lines.append(summary)

        return lines

    @staticmethod
    def _sanitize_file_stem(name: str) -> str:
        stem = Path(str(name or "suno_music")).stem.strip() or "suno_music"
        stem = _SAFE_FILE_NAME_RE.sub("_", stem)
        stem = re.sub(r"\s+", "_", stem)
        stem = stem.strip("._")
        return stem[:80] or "suno_music"

    @classmethod
    def _guess_audio_suffix(cls, item: dict[str, Any]) -> str:
        audio_url = cls._clip_audio_url(item)
        suffix = Path(urlparse(audio_url).path).suffix.lower()
        if suffix in _SUPPORTED_AUDIO_SUFFIXES:
            return suffix
        return ".mp3"

    def _get_temp_dir(self) -> Path:
        temp_dir = getattr(self.group, "temp_path", None)
        if temp_dir is None:
            temp_dir = Path("data") / "temp" / "suno"
        temp_path = Path(temp_dir)
        temp_path.mkdir(parents=True, exist_ok=True)
        return temp_path

    async def _download_ready_audio_file(self, item: dict[str, Any]) -> tuple[Path, str]:
        if not self._is_ready_audio_item(item):
            raise RuntimeError("当前片段还没有可下载的最终音频")

        audio_url = self._clip_audio_url(item)
        file_stem = self._sanitize_file_stem(self._clip_title(item))
        file_suffix = self._guess_audio_suffix(item)
        file_name = f"{file_stem}{file_suffix}"
        save_path = self._get_temp_dir() / f"{file_stem}_{uuid.uuid4().hex}{file_suffix}"

        timeout = self._get_timeout()
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(audio_url) as response:
                    response.raise_for_status()
                    save_path.write_bytes(await response.read())
        except asyncio.TimeoutError as exc:
            raise RuntimeError("下载 Suno 成品音频超时") from exc
        except aiohttp.ClientError as exc:
            raise RuntimeError(f"下载 Suno 成品音频失败：{exc}") from exc

        return save_path, file_name

    @classmethod
    def _write_mp3_artist_metadata(cls, file_path: Path, item: dict[str, Any]) -> None:
        if file_path.suffix.lower() != ".mp3":
            return

        try:
            from mutagen.id3 import ID3, ID3NoHeaderError, TIT2, TPE1, TPE2
        except ImportError as exc:
            raise RuntimeError("缺少 mutagen 依赖，无法写入 Suno 音频作者信息") from exc

        try:
            tags = ID3(file_path)
        except ID3NoHeaderError:
            tags = ID3()

        title = cls._clip_title(item)
        if title:
            tags.delall("TIT2")
            tags.add(TIT2(encoding=3, text=[title]))
        tags.delall("TPE1")
        tags.delall("TPE2")
        tags.add(TPE1(encoding=3, text=[_SUNO_AUDIO_ARTIST]))
        tags.add(TPE2(encoding=3, text=[_SUNO_AUDIO_ARTIST]))

        try:
            tags.save(file_path, v2_version=3)
        except Exception as exc:
            raise RuntimeError(f"写入 Suno 音频作者信息失败：{exc}") from exc

    async def _upload_generated_audio_file(self, file_path: Path, file_name: str) -> None:
        folder = await self.group.get_folder(_SUNO_UPLOAD_FOLDER)
        await self.group.upload_file(file_path, file_name, folder)

    def _mark_generation_delivery_unknown(
        self,
        job: dict[str, Any],
        *,
        operation: str,
        error: Any,
    ) -> dict[str, Any]:
        job.update(
            status="delivery_unknown",
            stage="delivery_unknown",
            delivery_status=f"{operation}_unknown",
            unknown_stage=str(job.get("unknown_stage") or operation),
            notified=False if operation == "notification" else bool(job.get("notified")),
            error=f"{type(error).__name__}: {error}"[:500] if isinstance(error, BaseException)
            else str(error or "delivery_state_unknown")[:500],
        )
        self._save_generation_job(job)
        return job

    async def _maybe_notify_failure(self, job: dict[str, Any], *, enabled: bool) -> bool:
        status = str(job.get("status") or "")
        if (
            not enabled
            or status not in {"failed", "ready_upload_failed", "delivery_unknown"}
            or job.get("failure_notified")
        ):
            return False
        if job.get("failure_notification_attempted"):
            self._mark_generation_delivery_unknown(
                job,
                operation="failure_notification",
                error="process_restarted_during_failure_notification",
            )
            return False
        if status == "failed":
            detail = str(job.get("error") or "生成失败")
            text = detail if detail.startswith("生成失败") else f"生成失败：{detail}"
        elif status == "delivery_unknown":
            text = "Suno 任务的外部操作结果无法确认，已停止自动重试，请先核对群文件或聊天记录。"
        else:
            text = f"已生成音乐，但上传群文件失败：{job.get('error') or '未知错误'}"
        job.update(
            failure_notification_attempted=True,
            delivery_status="notifying_failure",
        )
        self._save_generation_job(job)
        try:
            await self.group.send_msg(text)
        except Exception as exc:
            self._mark_generation_delivery_unknown(
                job,
                operation="failure_notification",
                error=exc,
            )
            return False
        current = self._load_generation_job(str(job.get("job_id") or "")) or job
        current.update(
            failure_notified=True,
            delivery_status="failure_notified",
            failure_notification_error="",
        )
        self._save_generation_job(current)
        return True

    async def _notify_uploaded_generation(
        self,
        items: list[dict[str, Any]],
        file_name: str,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        fallback_text = "\n".join(self._build_generation_lines(items))
        if job_id:
            job = self._load_generation_job(job_id) or {"job_id": job_id}
            if job.get("notified"):
                return {"notified": True, "response_id": job.get("response_id")}
            if job.get("notification_attempted"):
                self._mark_generation_delivery_unknown(
                    job,
                    operation="notification",
                    error="process_restarted_after_notification_attempt",
                )
                return {"notified": False, "response_id": None, "delivery_unknown": True}
            job.update(
                notification_attempted=True,
                delivery_status="notifying",
            )
            self._save_generation_job(job)
        try:
            receipt = await self.group.send_msg(
                "\n".join(
                    [
                        fallback_text,
                        f"已上传到群文件：{file_name}",
                        f"目录：{_SUNO_UPLOAD_FOLDER}",
                    ]
                )
            )
        except Exception as exc:
            print(f"[Suno] 上传已成功，结果通知发送失败: {type(exc).__name__}")
            if job_id:
                job = self._load_generation_job(job_id) or {"job_id": job_id}
                self._mark_generation_delivery_unknown(
                    job,
                    operation="notification",
                    error=exc,
                )
            return {"notified": False, "response_id": None, "delivery_unknown": True}
        response_id = self._extract_response_id(receipt)
        if job_id:
            job = self._load_generation_job(job_id) or {"job_id": job_id}
            job.update(
                status="uploaded",
                stage="uploaded",
                uploaded=True,
                notified=True,
                file_name=file_name,
                response_id=response_id,
                delivery_status="delivered",
                unknown_stage="",
                notification_error="",
            )
            self._save_generation_job(job)
        return {"notified": True, "response_id": response_id}

    async def _send_generation_result(
        self,
        items: list[dict[str, Any]],
        *,
        job_id: str | None = None,
        notify_pending: bool = True,
        notify_failure: bool = True,
        notify_uploaded: bool = True,
    ) -> dict[str, Any]:
        existing_job = self._load_generation_job(job_id) if job_id else None
        if existing_job and existing_job.get("uploaded"):
            file_name = str(existing_job.get("file_name") or "")
            notified = bool(existing_job.get("notified"))
            response_id = existing_job.get("response_id")
            if notify_uploaded and not notified:
                notification = await self._notify_uploaded_generation(
                    list(existing_job.get("items") or items),
                    file_name,
                    job_id,
                )
                notified = bool(notification.get("notified"))
                response_id = notification.get("response_id")
            return {
                "uploaded": True,
                "file_name": file_name,
                "response_id": response_id,
                "notified": notified,
            }

        lines = self._build_generation_lines(items)
        primary = self._pick_primary_item(items)
        fallback_text = "\n".join(lines)

        if primary is None or not self._is_ready_audio_item(primary):
            if job_id:
                job = self._load_generation_job(job_id) or {"job_id": job_id}
                job.update(
                    status="pending_generation",
                    stage="pending_generation",
                    ready=False,
                    items=self._generation_item_snapshot(items),
                    clip_ids=self._collect_clip_ids(items) or job.get("clip_ids") or [],
                )
                self._save_generation_job(job)
            if notify_pending:
                await self.group.send_msg(fallback_text)
                if job_id:
                    job = self._load_generation_job(job_id) or {"job_id": job_id}
                    job["pending_notified"] = True
                    self._save_generation_job(job)
            return {"uploaded": False, "file_name": "", "notified": False}

        file_path: Path | None = None
        file_name = ""
        try:
            try:
                file_path, file_name = await self._download_ready_audio_file(primary)
                self._write_mp3_artist_metadata(file_path, primary)
            except Exception as exc:
                if job_id:
                    job = self._load_generation_job(job_id) or {"job_id": job_id}
                    job.update(
                        status="ready_upload_failed",
                        stage="ready_upload_failed",
                        ready=True,
                        uploaded=False,
                        notified=False,
                        upload_attempted=False,
                        file_name=file_name,
                        delivery_status="upload_failed",
                        error=f"{type(exc).__name__}: {exc}"[:500],
                    )
                    self._save_generation_job(job)
                return {
                    "uploaded": False,
                    "file_name": file_name,
                    "notified": False,
                    "error": str(exc),
                }
            if job_id:
                job = self._load_generation_job(job_id) or {"job_id": job_id}
                job.update(
                    status="uploading",
                    stage="uploading",
                    ready=True,
                    uploaded=False,
                    notified=False,
                    upload_attempted=True,
                    notification_attempted=False,
                    failure_notified=False,
                    failure_notification_attempted=False,
                    items=self._generation_item_snapshot(items),
                    clip_ids=self._collect_clip_ids(items) or job.get("clip_ids") or [],
                    file_name=file_name,
                    delivery_status="uploading",
                    unknown_stage="",
                    error="",
                )
                self._save_generation_job(job)
            try:
                await self._upload_generated_audio_file(file_path, file_name)
            except Exception as exc:
                if job_id:
                    job = self._load_generation_job(job_id) or {"job_id": job_id}
                    job.update(ready=True, file_name=file_name)
                    self._mark_generation_delivery_unknown(
                        job,
                        operation="upload",
                        error=exc,
                    )
                return {
                    "uploaded": False,
                    "file_name": file_name,
                    "notified": False,
                    "delivery_unknown": True,
                    "error": str(exc),
                }
            # 上传已经成功；通知发送失败不能把业务结果改回“上传失败”。
            if job_id:
                job = self._load_generation_job(job_id) or {"job_id": job_id}
                job.update(
                    status="uploaded",
                    stage="uploaded",
                    ready=True,
                    uploaded=True,
                    notified=False,
                    upload_attempted=True,
                    notification_attempted=False,
                    file_name=file_name,
                    delivery_status="notifying",
                    unknown_stage="",
                    error="",
                )
                self._save_generation_job(job)
            notification = {"notified": False, "response_id": None}
            if notify_uploaded:
                notification = await self._notify_uploaded_generation(items, file_name, job_id)
            return {
                "uploaded": True,
                "file_name": file_name,
                "response_id": notification.get("response_id"),
                "notified": bool(notification.get("notified")),
                "delivery_unknown": bool(notification.get("delivery_unknown")),
            }
        finally:
            if file_path and file_path.exists():
                try:
                    file_path.unlink()
                except OSError:
                    pass

    async def _finish_generation_attempt(
        self,
        job: dict[str, Any],
        items: list[dict[str, Any]],
        *,
        send_output: bool,
        notify_pending: bool,
        notify_failure: bool,
        notify_uploaded: bool,
    ) -> dict[str, Any]:
        item_snapshot = self._generation_item_snapshot(items)
        clip_ids = self._collect_clip_ids(items)
        if clip_ids:
            job["clip_ids"] = clip_ids
        job["items"] = item_snapshot
        job["ready"] = self._has_ready_audio(items)
        if self._all_failed(items):
            error_messages = [
                str(item.get("error_message") or "").strip()
                for item in items
                if str(item.get("error_message") or "").strip()
            ]
            detail = error_messages[0] if error_messages else "Suno 返回的所有片段都生成失败了"
            job.update(status="failed", stage="failed", error=detail)
            self._save_generation_job(job)
            await self._maybe_notify_failure(
                job,
                enabled=bool(send_output and notify_failure),
            )
            return self._generation_result_from_job(job)

        if send_output:
            upload_result = await self._send_generation_result(
                items,
                job_id=str(job.get("job_id") or "") or None,
                notify_pending=notify_pending,
                notify_failure=notify_failure,
                notify_uploaded=notify_uploaded,
            )
            persisted = self._load_generation_job(str(job.get("job_id") or ""))
            if persisted:
                await self._maybe_notify_failure(
                    persisted,
                    enabled=bool(send_output and notify_failure),
                )
                persisted = self._load_generation_job(str(job.get("job_id") or "")) or persisted
                return self._generation_result_from_job(persisted)
            if upload_result.get("uploaded"):
                job.update(
                    status="uploaded",
                    stage="uploaded",
                    uploaded=True,
                    notified=bool(upload_result.get("notified")),
                    file_name=str(upload_result.get("file_name") or ""),
                    response_id=upload_result.get("response_id"),
                )
            elif upload_result.get("delivery_unknown"):
                job.update(status="delivery_unknown", stage="delivery_unknown")
            elif job.get("ready"):
                job.update(status="ready_upload_failed", stage="ready_upload_failed")
            else:
                job.update(status="pending_generation", stage="pending_generation")
            return self._generation_result_from_job(job)

        status = "ready_not_uploaded" if job.get("ready") else "pending_generation"
        job.update(status=status, stage=status)
        self._save_generation_job(job)
        return self._generation_result_from_job(job)

    async def _resume_generation_job(
        self,
        job_id: str,
        *,
        send_output: bool = True,
        quick: bool = False,
        recover: bool = False,
        notify_pending: bool = False,
        notify_failure: bool = False,
        notify_uploaded: bool = True,
    ) -> dict[str, Any] | None:
        job = self._load_generation_job(job_id)
        if not job:
            return None
        status = str(job.get("status") or "")
        if status == "submitting":
            if not recover:
                return self._generation_result_from_job(job)
            job.update(
                status="submission_unknown",
                stage="submission_unknown",
                error="process_restarted_while_submitting",
            )
            self._save_generation_job(job)
            return self._generation_result_from_job(job)
        if status == "uploading":
            if not recover:
                return self._generation_result_from_job(job)
            self._mark_generation_delivery_unknown(
                job,
                operation="upload",
                error="process_restarted_after_upload_attempt",
            )
            await self._maybe_notify_failure(
                job,
                enabled=bool(send_output and notify_failure),
            )
            job = self._load_generation_job(job_id) or job
            return self._generation_result_from_job(job)
        if status == "delivery_unknown":
            await self._maybe_notify_failure(
                job,
                enabled=bool(send_output and notify_failure),
            )
            job = self._load_generation_job(job_id) or job
            return self._generation_result_from_job(job)
        if status == "uploaded":
            if send_output and notify_uploaded and not job.get("notified"):
                if recover and job.get("notification_attempted"):
                    self._mark_generation_delivery_unknown(
                        job,
                        operation="notification",
                        error="process_restarted_after_notification_attempt",
                    )
                    await self._maybe_notify_failure(
                        job,
                        enabled=bool(send_output and notify_failure),
                    )
                    job = self._load_generation_job(job_id) or job
                    return self._generation_result_from_job(job)
                await self._send_generation_result(
                    list(job.get("items") or []),
                    job_id=job_id,
                    notify_pending=False,
                    notify_failure=False,
                    notify_uploaded=True,
                )
                job = self._load_generation_job(job_id) or job
            await self._maybe_notify_failure(
                job,
                enabled=bool(send_output and notify_failure),
            )
            job = self._load_generation_job(job_id) or job
            return self._generation_result_from_job(job)
        if status == "failed":
            await self._maybe_notify_failure(
                job,
                enabled=bool(send_output and notify_failure),
            )
            job = self._load_generation_job(job_id) or job
            return self._generation_result_from_job(job)
        if status == "submission_unknown":
            return self._generation_result_from_job(job)

        items = list(job.get("items") or [])
        clip_ids = [str(value) for value in job.get("clip_ids") or [] if str(value or "").strip()]
        should_poll = bool(clip_ids) and status in {
            "submitted", "pending_generation", "generating",
        }
        needs_quick_refresh = (
            bool(clip_ids)
            and not self._has_ready_audio(items)
            and status in {"ready_upload_failed", "ready_not_uploaded"}
        )
        if should_poll:
            try:
                fetched = await (
                    self._get_audio_information(clip_ids)
                    if quick
                    else self._poll_audio_information(clip_ids)
                )
            except Exception as exc:
                job["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
                self._save_generation_job(job)
                return self._generation_result_from_job(job)
            if fetched:
                items = fetched
        elif needs_quick_refresh:
            try:
                fetched = await self._get_audio_information(clip_ids)
            except Exception as exc:
                job["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
                self._save_generation_job(job)
                return self._generation_result_from_job(job)
            if fetched:
                items = fetched
        return await self._finish_generation_attempt(
            job,
            items,
            send_output=send_output,
            notify_pending=notify_pending,
            notify_failure=notify_failure,
            notify_uploaded=notify_uploaded,
        )

    @staticmethod
    def _collect_clip_ids(items: list[dict[str, Any]]) -> list[str]:
        result: list[str] = []
        for item in items:
            clip_id = str(item.get("id") or "").strip()
            if clip_id and clip_id not in result:
                result.append(clip_id)
        return result

    async def _generate_music_request(
        self,
        *,
        prompt: str,
        make_instrumental: bool = False,
        title: str = "",
        tags: str = "",
        negative_tags: str = "",
        send_output: bool = False,
        request_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        normalized_prompt = str(prompt or "").strip()
        if not normalized_prompt:
            if send_output:
                await self.group.send_msg("请输入音乐描述。")
            return {"success": False, "message": "请输入音乐描述"}

        normalized_title = str(title or "").strip()
        normalized_tags = str(tags or "").strip()
        normalized_negative_tags = str(negative_tags or "").strip()
        original_request = self._normalize_generation_request_context(
            request_context,
            prompt=normalized_prompt,
        )
        job_id = self._generation_job_id(
            original_request,
            prompt=normalized_prompt,
            make_instrumental=make_instrumental,
            title=normalized_title,
            tags=normalized_tags,
            negative_tags=normalized_negative_tags,
        )
        existing = self._load_generation_job(job_id)
        if existing:
            return await self._resume_generation_job(
                job_id,
                send_output=send_output,
                quick=True,
                notify_pending=bool(send_output and not existing.get("pending_notified")),
                notify_failure=bool(send_output and not existing.get("failure_notified")),
                notify_uploaded=send_output,
            ) or self._generation_result_from_job(existing)

        use_custom_generate = bool(normalized_title or normalized_tags or normalized_negative_tags)
        if use_custom_generate:
            request_path = "/api/custom_generate"
            request_payload = {
                "prompt": normalized_prompt,
                "tags": normalized_tags,
                "title": normalized_title or self._default_custom_title(normalized_prompt),
                "make_instrumental": bool(make_instrumental),
                "wait_audio": False,
            }
            if normalized_negative_tags:
                request_payload["negative_tags"] = normalized_negative_tags
        else:
            request_path = "/api/generate"
            request_payload = {
                "prompt": normalized_prompt,
                "make_instrumental": bool(make_instrumental),
                "wait_audio": False,
            }

        job = self._new_generation_job(
            job_id,
            original_request,
            prompt=normalized_prompt,
            make_instrumental=make_instrumental,
            title=normalized_title,
            tags=normalized_tags,
            negative_tags=normalized_negative_tags,
        )
        self._save_generation_job(job)
        ledger, native_attempt = self._start_native_observation(
            request=original_request,
            job_id=job_id,
            flow="suno_generation",
            operation="music_generate_submit",
            unit="music_generation",
            dedupe_key=f"suno:generate:{job_id}",
        )
        try:
            initial_payload = await self._request_json("POST", request_path, payload=request_payload)
        except Exception as exc:
            self._finish_native_observation(
                ledger,
                native_attempt,
                "timeout"
                if isinstance(exc, asyncio.TimeoutError) or "超时" in str(exc)
                else "failed",
                error_type=type(exc).__name__,
            )
            job.update(
                status="submission_unknown",
                stage="submission_unknown",
                error=f"{type(exc).__name__}: {exc}"[:500],
            )
            self._save_generation_job(job)
            raise
        initial_items = self._extract_audio_items(initial_payload)
        clip_ids = self._collect_clip_ids(initial_items)
        credits, credits_source = self._extract_native_credits(initial_payload)
        provider_model = str(
            next(
                (
                    item.get("model_name")
                    for item in initial_items
                    if isinstance(item, dict) and item.get("model_name")
                ),
                "",
            )
        )
        provider_job_id = clip_ids[0] if clip_ids else str(
            initial_payload.get("request_id") or ""
            if isinstance(initial_payload, dict) else ""
        )

        if not initial_items:
            self._finish_native_observation(
                ledger,
                native_attempt,
                "failed",
                credits=credits,
                credits_source=credits_source,
                error_type="empty_generation",
            )
            detail = self._extract_error_text(initial_payload) or "Suno 没有返回任何生成结果"
            job.update(status="failed", stage="failed", error=detail)
            self._save_generation_job(job)
            if send_output:
                await self.group.send_msg(detail)
            return self._generation_result_from_job(job, message=detail)

        self._finish_native_observation(
            ledger,
            native_attempt,
            "success",
            model=provider_model,
            provider_job_id=provider_job_id,
            credits=credits,
            credits_source=credits_source,
        )
        job.update(
            clip_ids=clip_ids,
            items=self._generation_item_snapshot(initial_items),
            status="pending_generation",
            stage="pending_generation",
        )
        self._save_generation_job(job)
        if clip_ids:
            try:
                final_items = await self._poll_audio_information(clip_ids)
            except Exception as exc:
                job["last_error"] = f"{type(exc).__name__}: {exc}"[:300]
                self._save_generation_job(job)
                raise
        else:
            final_items = initial_items
        if not final_items:
            final_items = initial_items

        return await self._finish_generation_attempt(
            job,
            final_items,
            send_output=send_output,
            notify_pending=send_output,
            notify_failure=send_output,
            notify_uploaded=send_output,
        )

    async def _generate_lyrics_request(
        self,
        *,
        prompt: str,
        send_output: bool = False,
        request_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        normalized_prompt = str(prompt or "").strip()
        if not normalized_prompt:
            if send_output:
                await self.group.send_msg("请输入歌词主题或要求。")
            return {"success": False, "message": "请输入歌词主题或要求"}

        original_request = self._normalize_generation_request_context(
            request_context,
            prompt=normalized_prompt,
        )
        if not original_request.get("task_id"):
            from ._ai.model_requests import stable_task_id

            digest = hashlib.sha256(normalized_prompt.encode("utf8")).hexdigest()[:24]
            original_request["task_id"] = stable_task_id(
                "suno_lyrics",
                original_request.get("self_id") or 0,
                original_request.get("group_id") or 0,
                original_request.get("user_id") or 0,
                digest,
            )
        job_id = f"suno_lyrics:{uuid.uuid4().hex[:24]}"
        ledger, native_attempt = self._start_native_observation(
            request=original_request,
            job_id=job_id,
            flow="suno_lyrics",
            operation="lyrics_submit",
            unit="lyrics_request",
        )
        try:
            payload = await self._request_json(
                "POST",
                "/api/generate_lyrics",
                payload={"prompt": normalized_prompt},
            )
        except Exception as exc:
            self._finish_native_observation(
                ledger,
                native_attempt,
                "timeout"
                if isinstance(exc, asyncio.TimeoutError) or "超时" in str(exc)
                else "failed",
                error_type=type(exc).__name__,
            )
            raise
        lyrics = self._extract_lyrics_text(payload)
        credits, credits_source = self._extract_native_credits(payload)
        provider_job_id = str(
            payload.get("request_id") or payload.get("id") or ""
            if isinstance(payload, dict) else ""
        )
        provider_model = str(payload.get("model_name") or "") if isinstance(payload, dict) else ""
        if not lyrics:
            self._finish_native_observation(
                ledger,
                native_attempt,
                "failed",
                model=provider_model,
                provider_job_id=provider_job_id,
                credits=credits,
                credits_source=credits_source,
                error_type="empty_lyrics",
            )
            if send_output:
                await self.group.send_msg("Suno 没有返回歌词内容。")
            return {"success": False, "message": "Suno 没有返回歌词内容"}

        self._finish_native_observation(
            ledger,
            native_attempt,
            "success",
            model=provider_model,
            provider_job_id=provider_job_id,
            credits=credits,
            credits_source=credits_source,
        )
        if send_output:
            await self.group.send_msg(f"🎼 Suno 歌词：\n{lyrics}")

        return {"success": True, "message": "歌词已生成", "data": {"lyrics": lyrics}}

    @staticmethod
    def _format_limit_text(payload: dict[str, Any]) -> str:
        credits_left = payload.get("credits_left")
        period = payload.get("period")
        monthly_limit = payload.get("monthly_limit")
        monthly_usage = payload.get("monthly_usage")
        lines = ["Suno 额度信息："]
        if credits_left is not None:
            lines.append(f"剩余额度：{credits_left}")
        if period is not None:
            lines.append(f"周期：{period}")
        if monthly_limit is not None:
            lines.append(f"周期总额度：{monthly_limit}")
        if monthly_usage is not None:
            lines.append(f"本周期已使用：{monthly_usage}")
        return "\n".join(lines)

    async def _get_limit_request(self, *, send_output: bool = False) -> dict[str, Any]:
        payload = await self._request_json("GET", "/api/get_limit")
        if not isinstance(payload, dict):
            payload = {}
        text = self._format_limit_text(payload)
        if send_output:
            await self.group.send_msg(text)
        return {"success": True, "message": "已获取额度信息", "data": payload}

    def _remember_music(self, event, prompt, result):
        data = (result or {}).get("data") or {}
        if not event or not data.get("uploaded"):
            return
        job_id = str(data.get("job_id") or "")
        if job_id:
            job = self._load_generation_job(job_id)
            if job and job.get("conversation_recorded"):
                return
        try:
            from ._ai.conversation_state import get_conversation_state
            state = get_conversation_state(self.group, event.self_id)
            state.complete_media(message_id=event.message_id, user_id=event.user_id, request=prompt,
                                 kind="音乐", reply=f"音乐已上传到群文件：{data['file_name']}",
                                 response_id=data.get("response_id"))
            if job_id:
                job = self._load_generation_job(job_id)
                if job:
                    job["conversation_recorded"] = True
                    self._save_generation_job(job)
        except Exception as exc:
            print(f"[Suno] 已上传，记录音乐上下文失败: {exc}")

    @staticmethod
    def _generation_confirmation_preview(
        event,
        *,
        prompt: str,
        make_instrumental: bool,
        title: str = "",
        tags: str = "",
        negative_tags: str = "",
    ) -> str:
        kind = "纯音乐" if make_instrumental else "音乐"
        lines = [
            f"群 {getattr(event, 'group_id', 0)} · 操作者 {getattr(event, 'user_id', 0)}",
            f"调用 Suno 生成{kind}，完成后上传到群文件「{_SUNO_UPLOAD_FOLDER}」：{prompt}",
        ]
        if title:
            lines.append(f"标题：{title}")
        if tags:
            lines.append(f"曲风：{tags}")
        if negative_tags:
            lines.append(f"排除曲风：{negative_tags}")
        return "\n".join(lines)

    @staticmethod
    def _confirmation_event(
        context: dict[str, Any],
        kwargs: dict[str, Any],
        *,
        user_id: int = 0,
        group_id: int = 0,
    ):
        event = context.get("event") if isinstance(context, dict) else None
        if event is not None:
            return event
        self_id = kwargs.get("self_id")
        message_id = kwargs.get("message_id")
        # 只使用 bridge 注入的受信身份字段绑定原消息，不接受模型填写的身份字段。
        if self_id and group_id and user_id and message_id:
            text = str(kwargs.get("message") or "")
            return SimpleNamespace(
                self_id=int(self_id),
                group_id=int(group_id),
                user_id=int(user_id),
                message_id=int(message_id),
                message_type="group",
                reply=None,
                get_message=lambda: Message(text),
            )
        try:
            from nonebot.matcher import current_event

            return current_event.get(None)
        except Exception:
            return None

    async def _offer_music_generation(
        self,
        event,
        *,
        prompt: str,
        make_instrumental: bool = False,
        title: str = "",
        tags: str = "",
        negative_tags: str = "",
        request_context: dict[str, Any] | None = None,
        remember_prompt: str = "",
    ) -> dict[str, Any]:
        normalized_prompt = str(prompt or "").strip()
        if not normalized_prompt:
            return {"success": False, "message": "请输入音乐描述"}
        if event is None:
            return {
                "success": False,
                "terminal": True,
                "message": "缺少真实消息，无法确认生成并上传群文件。",
            }

        from src.support.authorization import offer

        frozen_context = dict(request_context or {})
        preview = self._generation_confirmation_preview(
            event,
            prompt=normalized_prompt,
            make_instrumental=bool(make_instrumental),
            title=str(title or "").strip(),
            tags=str(tags or "").strip(),
            negative_tags=str(negative_tags or "").strip(),
        )

        async def execute():
            if not self.enabled:
                return {
                    "success": False,
                    "delivered": False,
                    "terminal": True,
                    "message": "Suno音乐服务未开启。",
                }
            await self.group.send_msg(
                "正在调用 Suno 生成纯音乐，完成后会上传到群文件，请稍等..."
                if make_instrumental
                else "正在调用 Suno 生成音乐，完成后会上传到群文件，请稍等..."
            )
            try:
                result = await self._generate_music_request(
                    prompt=normalized_prompt,
                    make_instrumental=bool(make_instrumental),
                    title=title,
                    tags=tags,
                    negative_tags=negative_tags,
                    send_output=True,
                    request_context=frozen_context,
                )
            except Exception as exc:
                message = (
                    f"生成纯音乐失败：{exc}"
                    if make_instrumental
                    else f"生成音乐失败：{exc}"
                )
                await self.group.send_msg(message)
                return {
                    "success": False,
                    "delivered": True,
                    "terminal": True,
                    "message": message,
                }

            if not isinstance(result, dict):
                return result
            result = dict(result)
            result_data = result.get("data")
            status = str(result_data.get("status") or "") if isinstance(result_data, dict) else ""
            if not result.get("delivered") and status in {
                "submitting",
                "submission_unknown",
                "uploading",
            }:
                if result.get("message"):
                    await self.group.send_msg(str(result["message"]))
            # send_output=True 已由生成流程发送进度、交付或失败回执；避免授权层重复补发。
            result["delivered"] = True
            self._remember_music(
                event,
                remember_prompt or normalized_prompt,
                result,
            )
            return result

        return await offer(
            self.group,
            event,
            "生成音乐并上传群文件",
            preview,
            execute,
        )

    def _remember_generation_job(self, job_id: str) -> None:
        job = self._load_generation_job(job_id)
        if not job or job.get("conversation_recorded") or not job.get("uploaded"):
            return
        request = dict(job.get("original_request") or job.get("request") or {})
        user_id = self._safe_int(job.get("user_id") or request.get("user_id"), 0)
        message_id = self._safe_int(job.get("message_id") or request.get("message_id"), 0)
        self_id = self._safe_int(job.get("self_id") or request.get("self_id"), 0)
        if not user_id or not message_id or not self_id:
            return
        try:
            from ._ai.conversation_state import get_conversation_state

            state = get_conversation_state(self.group, self_id)
            state.complete_media(
                message_id=message_id,
                user_id=user_id,
                request=str(request.get("request_text") or job.get("prompt") or ""),
                kind="音乐",
                reply=f"音乐已上传到群文件：{job.get('file_name') or ''}",
                response_id=job.get("response_id"),
            )
            job["conversation_recorded"] = True
            self._save_generation_job(job)
        except Exception as exc:
            print(f"[Suno] 后台已上传，记录音乐上下文失败: {type(exc).__name__}")

    @ai_tool(
        name="suno_generate_music",
        desc=(
            "使用 Suno 生成音乐并把最终成品上传到当前群文件。适用于用户想让机器人写歌、生成纯音乐、"
            "制作伴奏或根据描述生成歌曲的场景。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "音乐描述或歌词主题"},
                "make_instrumental": {"type": "boolean", "description": "是否生成纯音乐", "default": False},
                "title": {"type": "string", "description": "自定义标题，可选"},
                "tags": {"type": "string", "description": "曲风标签，可选，例如 pop, rock, piano"},
                "negative_tags": {"type": "string", "description": "不希望出现的风格标签，可选"},
            },
            "required": ["prompt"],
        },
        category="suno",
        triggers=["生成音乐", "写歌", "作曲", "纯音乐", "伴奏"],
    )
    async def generate_music_tool(
        self,
        user_id: int,
        group_id: int,
        prompt: str,
        make_instrumental: bool = False,
        title: str = "",
        tags: str = "",
        negative_tags: str = "",
        **kwargs,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"success": False, "message": "Suno音乐服务未开启"}
        context = kwargs.get("_tool_context") or {}
        if not isinstance(context, dict):
            context = {}
        event = self._confirmation_event(
            context,
            kwargs,
            user_id=user_id,
            group_id=group_id,
        )
        if not event:
            return {
                "success": False,
                "terminal": True,
                "message": "缺少真实消息，无法确认生成并上传群文件。",
            }
        request_context = dict(context)
        request_context.setdefault("event", event)
        request_context.setdefault("self_id", kwargs.get("self_id", getattr(event, "self_id", 0)))
        request_context.setdefault("group_id", group_id)
        request_context.setdefault("user_id", user_id)
        request_context.setdefault("message_id", kwargs.get("message_id", getattr(event, "message_id", 0)))
        request_context.setdefault("message", kwargs.get("message", prompt))
        return await self._offer_music_generation(
            event,
            prompt=prompt,
            make_instrumental=make_instrumental,
            title=title,
            tags=tags,
            negative_tags=negative_tags,
            request_context=request_context,
            remember_prompt=str(context.get("message") or kwargs.get("message") or prompt),
        )

    @ai_tool(
        name="suno_get_generation_progress",
        desc=(
            "查询已提交的 Suno 音乐生成任务。只续查、补传或补发同一任务，"
            "不会重新生成，也不会再次扣费。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "Suno 任务编号，可选"},
                "message_id": {
                    "type": "integer",
                    "description": "最初发起音乐生成请求的消息ID，可选；不填则查询当前用户最近的任务",
                },
            },
            "required": [],
        },
        category="suno",
        triggers=["音乐进度", "Suno进度", "歌好了吗", "生成好了吗", "音乐好了吗"],
    )
    async def get_generation_progress_tool(
        self,
        user_id: int,
        group_id: int,
        job_id: str = "",
        message_id: int = 0,
        **kwargs,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"success": False, "message": "Suno音乐服务未开启"}
        context = kwargs.get("_tool_context") or {}
        self_id = self._safe_int(
            kwargs.get("self_id")
            or context.get("self_id")
            or getattr(self.group, "self_id", 0),
            0,
        )
        job = self._find_generation_job(
            job_id=str(job_id or ""),
            message_id=self._safe_int(message_id, 0),
            user_id=self._safe_int(user_id, 0),
            self_id=self_id,
            group_id=self._safe_int(group_id, 0),
        )
        if not job:
            return {
                "success": False,
                "message": "没有找到对应用户的 Suno 生成任务。",
            }
        resolved_job_id = str(job.get("job_id") or "")
        result = await self._resume_generation_job(
            resolved_job_id,
            send_output=True,
            quick=True,
            notify_pending=False,
            notify_failure=False,
            notify_uploaded=True,
        )
        if result is None:
            return {
                "success": False,
                "message": "Suno 任务状态不可用。",
            }
        result.setdefault("data", {})["job_id"] = resolved_job_id
        if (result.get("data") or {}).get("uploaded"):
            self._remember_generation_job(resolved_job_id)
        return result

    @ai_tool(
        name="suno_generate_lyrics",
        desc="使用 Suno 生成歌词，并把歌词发送到当前群聊。",
        parameters={
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "歌词主题、情绪或故事要求"},
            },
            "required": ["prompt"],
        },
        category="suno",
        triggers=["写歌词", "生成歌词"],
    )
    async def generate_lyrics_tool(
        self,
        user_id: int,
        group_id: int,
        prompt: str,
        **kwargs,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"success": False, "message": "Suno音乐服务未开启"}
        context = kwargs.get("_tool_context") or {}
        return await self._generate_lyrics_request(
            prompt=prompt,
            send_output=True,
            request_context=context,
        )

    @ai_tool(
        name="suno_get_limit",
        desc="查看当前 Suno 账号的剩余额度。",
        parameters={"type": "object", "properties": {}, "required": []},
        category="suno",
        triggers=["Suno额度", "音乐额度"],
    )
    async def get_limit_tool(
        self,
        user_id: int,
        group_id: int,
        **kwargs,
    ) -> dict[str, Any]:
        if not self.enabled:
            return {"success": False, "message": "Suno音乐服务未开启"}
        return await self._get_limit_request(send_output=True)

    @service_action(
        cmd="生成音乐",
        need_arg=True,
        desc="根据描述生成一首 Suno 音乐并上传到群文件",
        record_ai_context=True,
        ai_context_label="生成 Suno 音乐",
        ai_context_include_arg=True,
    )
    @check_enabled
    async def generate_music_command(self, event: GroupMessageEvent, arg: Message):
        prompt = arg.extract_plain_text().strip()
        if not prompt:
            await self.group.send_msg("请输入音乐描述。")
            return
        return await self._offer_music_generation(
            event,
            prompt=prompt,
            request_context={
                "event": event,
                "self_id": getattr(event, "self_id", 0),
                "group_id": getattr(event, "group_id", 0),
                "user_id": getattr(event, "user_id", 0),
                "message_id": getattr(event, "message_id", 0),
                "message": prompt,
            },
            remember_prompt=prompt,
        )

    @service_action(
        cmd="生成纯音乐",
        need_arg=True,
        desc="根据描述生成一首 Suno 纯音乐并上传到群文件",
        record_ai_context=True,
        ai_context_label="生成 Suno 纯音乐",
        ai_context_include_arg=True,
    )
    @check_enabled
    async def generate_instrumental_command(self, event: GroupMessageEvent, arg: Message):
        prompt = arg.extract_plain_text().strip()
        if not prompt:
            await self.group.send_msg("请输入纯音乐描述。")
            return
        return await self._offer_music_generation(
            event,
            prompt=prompt,
            make_instrumental=True,
            request_context={
                "event": event,
                "self_id": getattr(event, "self_id", 0),
                "group_id": getattr(event, "group_id", 0),
                "user_id": getattr(event, "user_id", 0),
                "message_id": getattr(event, "message_id", 0),
                "message": prompt,
            },
            remember_prompt="纯音乐：" + prompt,
        )

    @service_action(
        cmd="写歌词",
        need_arg=True,
        desc="使用 Suno 生成歌词",
        record_ai_context=True,
        ai_context_label="使用 Suno 写歌词",
        ai_context_include_arg=True,
    )
    @check_enabled
    async def generate_lyrics_command(self, event: GroupMessageEvent, arg: Message):
        prompt = arg.extract_plain_text().strip()
        if not prompt:
            await self.group.send_msg("请输入歌词主题或要求。")
            return
        await self.group.send_msg("正在调用 Suno 生成歌词，请稍等...")
        try:
            await self._generate_lyrics_request(
                prompt=prompt,
                send_output=True,
                request_context={
                    "event": event,
                    "self_id": getattr(event, "self_id", 0),
                    "group_id": getattr(event, "group_id", 0),
                    "user_id": getattr(event, "user_id", 0),
                    "message_id": getattr(event, "message_id", 0),
                    "message": prompt,
                },
            )
        except Exception as exc:
            await self.group.send_msg(f"生成歌词失败：{exc}")

    @service_action(cmd="Suno额度", desc="查看 Suno 剩余额度")
    @check_enabled
    async def get_limit_command(self, event: GroupMessageEvent):
        try:
            await self._get_limit_request(send_output=True)
        except Exception as exc:
            await self.group.send_msg(f"获取额度失败：{exc}")


def _generation_worker_key(service: SunoService, job: dict[str, Any], job_id: str) -> tuple[str, int, str]:
    request = dict(job.get("original_request") or job.get("request") or {})
    self_id = str(job.get("self_id") or request.get("self_id") or getattr(getattr(service, "group", None), "self_id", "") or "")
    group = getattr(service, "group", None)
    group_id = SunoService._safe_int(
        job.get("group_id") or request.get("group_id") or getattr(group, "group_id", 0),
        0,
    )
    return self_id, group_id, str(job_id)


def _launch_generation_worker(service: SunoService, job_id: str) -> None:
    job = service._load_generation_job(job_id)
    if not job:
        return
    key = _generation_worker_key(service, job, job_id)
    previous = _generation_workers.get(key)
    if previous is not None and not previous.done():
        return

    async def runner():
        try:
            result = await service._resume_generation_job(
                job_id,
                send_output=True,
                quick=False,
                recover=True,
                notify_pending=False,
                notify_failure=not bool(job.get("failure_notified")),
                notify_uploaded=True,
            )
            if isinstance(result, dict) and (result.get("data") or {}).get("uploaded"):
                service._remember_generation_job(job_id)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[Suno] 后台续查失败 job={job_id}: {type(exc).__name__}")

    task = asyncio.create_task(runner(), name=f"suno_job_{job_id}")
    _generation_workers[key] = task

    def finished(done):
        if _generation_workers.get(key) is done:
            _generation_workers.pop(key, None)
        if not done.cancelled():
            error = done.exception()
            if error is not None:
                print(f"[Suno] 后台任务结束异常 job={job_id}: {type(error).__name__}")

    task.add_done_callback(finished)


async def restore_suno_generations(bot: Any, manager: Any, group_ids: list[int]) -> int:
    bot_id = str(getattr(bot, "self_id", "") or "")
    restored = 0
    for group_id in group_ids:
        try:
            group = manager.get_group(int(group_id), self_id=getattr(bot, "self_id", None))
            rows = group.db.list_service_state_entries(_SUNO_JOB_SERVICE, _SUNO_JOB_SCOPE)
        except Exception as exc:
            print(f"[Suno] 群 {group_id} 任务目录读取失败: {type(exc).__name__}")
            continue
        for row in rows:
            data = row.get("value") if isinstance(row, dict) else None
            if not isinstance(data, dict):
                continue
            request = dict(data.get("original_request") or data.get("request") or {})
            job_bot_id = str(data.get("self_id") or request.get("self_id") or "")
            if bot_id and job_bot_id and job_bot_id != bot_id:
                continue
            status = str(data.get("status") or "")
            if status == "submission_unknown":
                continue
            if status in {"failed", "delivery_unknown"} and data.get("failure_notified"):
                continue
            if status == "uploaded" and data.get("notified"):
                continue
            try:
                service = await manager.get_service(
                    int(group_id),
                    Services.Suno,
                    self_id=getattr(bot, "self_id", None),
                )
                _launch_generation_worker(service, str(row.get("entry_key") or data.get("job_id") or ""))
                restored += 1
            except Exception as exc:
                print(f"[Suno] 群 {group_id} 恢复任务失败: {type(exc).__name__}")
    return restored


async def stop_suno_generations() -> None:
    tasks = list(_generation_workers.values())
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


__all__ = [
    "SunoService",
    "restore_suno_generations",
    "stop_suno_generations",
]
