"""LangGraph＋LangMem 摘要、长期记忆和按需历史检索。"""

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import inspect
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Literal, Optional, TypedDict
import uuid

import nonebot
import tiktoken
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, StateGraph
from langgraph.store.base import GetOp, PutOp, SearchOp
from langmem import create_thread_extractor
from pydantic import BaseModel, Field

from src.support.ai import UpstreamContext, get_upstream_context
from src.support.core import ToolDefinition, tool_registry
from src.support.timezone import BOT_TIMEZONE

from .sqlite_store import SQLiteLangGraphStore


MEMORY_DB_PATH = Path("data") / "ai_memory" / "memory.db"
SUMMARY_TOKEN_LIMIT = 1000
MEMORY_INJECTION_TOKEN_LIMIT = 1000
TEMPORARY_PREFERENCE_SCOPE = "temporary_preferences"
SUMMARY_INPUT_TOKEN_LIMIT = 8000
SUMMARY_OUTPUT_TOKEN_LIMIT = 1000
SUMMARY_REQUIRED_PARTICIPATION_TOKENS = 6000
SUMMARY_EXTRACTOR_OVERHEAD_TOKENS = 512
SUMMARY_SCOPE_DAILY_LIMIT = 4
SUMMARY_ACCOUNT_DAILY_LIMIT = 20
HISTORY_RESULT_TOKEN_LIMIT = 2000
HISTORY_TURN_TOKEN_LIMIT = 6000

try:
    _TOKEN_ENCODER = tiktoken.get_encoding("cl100k_base")
except Exception:
    _TOKEN_ENCODER = None


def count_tokens(text):
    value = str(text or "")
    if _TOKEN_ENCODER is not None:
        return len(_TOKEN_ENCODER.encode(value, disallowed_special=()))
    return max(1, len(value))


def truncate_tokens(text, limit):
    value = str(text or "")
    if count_tokens(value) <= limit:
        return value
    if _TOKEN_ENCODER is None:
        return value[:limit]
    tokens = _TOKEN_ENCODER.encode(value, disallowed_special=())[: max(0, int(limit))]
    return _TOKEN_ENCODER.decode(tokens)


def utc_now_iso():
    return datetime.now(timezone.utc).isoformat()


def _local_now():
    return datetime.now(BOT_TIMEZONE)


_REPORTED_ABOUT_PERSON = re.compile(
    r"(?:听说|据说|传言|造谣|转述|有人说|别人说|群友说|朋友说|他说|她说|他们说|"
    r"[\u4e00-\u9fffA-Za-z0-9]{1,12}(?<!我)(?:说|称|讲))"
    r"[^。！？]{0,24}(?:我|本人|某人|他|她)"
)


def _untrusted_reported_speech(text):
    return bool(_REPORTED_ABOUT_PERSON.search(text))


_SUMMARY_IMPORTANT = re.compile(r"重要|长期|约定|承诺|决定|纪念日|生日|必须记住|长期保留")
_SUMMARY_TEMPORARY = re.compile(r"临时|暂定|待定|还没定|未决定|回头再|改天|稍后再|还在考虑|先不决定|尚未决定")
_SENSITIVE_CREDENTIAL_CODE = re.compile(
    r"(?i)((?:(?:好友)?(?:验证码|验证密码)|验证消息(?:填写)?|密码|口令|"
    r"verification[\s_-]*code|password)\s*(?:填写|为|是|[:：=])?\s*)"
    r"([A-Z0-9]{8})(?![A-Z0-9])"
)


def _redact_sensitive_credential_codes(text):
    return _SENSITIVE_CREDENTIAL_CODE.sub(r"\1[已脱敏]", str(text or ""))


def _has_sensitive_credential_code(text):
    return bool(_SENSITIVE_CREDENTIAL_CODE.search(str(text or "")))


def summary_lifecycle(summary, existing=None, now=None):
    """按 M08 区分重要长期、普通经历和可延长的临时话题。"""
    now = now or datetime.now(BOT_TIMEZONE)
    text = str(summary or "")
    if not text.strip():
        return "ordinary", ""
    if _SUMMARY_IMPORTANT.search(text) or (existing and existing.get("importance") == "important"):
        return "important", ""
    if _SUMMARY_TEMPORARY.search(text):
        return "temporary", (now + timedelta(days=7)).isoformat()
    return "ordinary", (now + timedelta(days=90)).isoformat()


def _parse_iso(value):
    try:
        return datetime.fromisoformat(str(value or ""))
    except (TypeError, ValueError):
        return None


def _memory_task_id(bot_id, scope_type, scope_id, day):
    return f"memory:{str(bot_id or 'default')}:{str(scope_type or 'private')}:{str(scope_id or 'default')}:{day}"


def _finish_usage_capture(capture, *, delivered):
    finish = getattr(capture, "finish", None)
    if callable(finish):
        finish(delivered=delivered)


async def _call_summarize_records(
    existing_summary,
    messages,
    assistant,
    *,
    scope_type,
    scope_id,
):
    try:
        parameters = inspect.signature(summarize_records).parameters.values()
        accepts_scope_id = any(
            parameter.name == "scope_id"
            or parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )
    except (TypeError, ValueError):
        accepts_scope_id = False
    kwargs = {"scope_type": scope_type}
    if accepts_scope_id:
        kwargs["scope_id"] = scope_id
    return await summarize_records(
        existing_summary,
        messages,
        assistant,
        **kwargs,
    )


class _UsageCapture(BaseCallbackHandler):
    raise_error = True
    run_inline = True

    def __init__(self, assistant, *, scope_type="private", scope_id="default"):
        from src.services._ai.model_requests import current_model_run, ModelRun, CostLedger
        current = current_model_run()
        state = getattr(assistant, "_conversation_state", None)
        # 记忆维护是独立后台用途，使用独立 ModelRun 和任务标识，不占用用户本轮 10 次模型请求/任务预算。
        self.run = ModelRun(state, "memory")
        self.run.bot_id = assistant_bot_id(assistant)
        day = state.day() if state is not None and hasattr(state, "day") else "global"
        self.run.task_id = _memory_task_id(
            self.run.bot_id,
            scope_type,
            scope_id,
            day,
        )
        if current is not None and getattr(current, "ledger", None) is not None:
            self.run.ledger = current.ledger
        else:
            self.run.ledger = CostLedger(get_memory_db().db_path.parent.parent)
        self.pending = {}
        self.model = assistant.model
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self._finished = False

    def finish(self, *, delivered=False):
        if self._finished:
            return
        self._finished = True
        self.run.finish(sent=bool(delivered))

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        estimate = sum(count_tokens(m.content) for batch in messages for m in batch)
        self.run.before()
        self.pending[run_id] = self.run.ledger.reserve(self.run, self.model, "memory",
            (estimate, SUMMARY_OUTPUT_TOKEN_LIMIT), metrics={"stage": "summary", "history": estimate})

    def on_llm_error(self, error, *, run_id, **kwargs):
        attempt = self.pending.pop(run_id, None)
        if attempt:
            self.run.ledger.settle(attempt, None, failed=True)
            self.run.record(failed=True)

    def on_llm_end(self, response, **kwargs):
        from types import SimpleNamespace
        llm_output = getattr(response, "llm_output", None) or {}
        usage = llm_output.get("token_usage") or llm_output.get("usage") or {}
        attempt = self.pending.pop(kwargs.get("run_id"), None)
        if attempt:
            tokens = SimpleNamespace(**usage) if usage else None
            self.run.ledger.settle(attempt, tokens)
            self.run.record(SimpleNamespace(usage=tokens))
        self.prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
        self.completion_tokens = int(
            usage.get("completion_tokens") or usage.get("output_tokens") or 0
        )
        if not self.prompt_tokens:
            for generation in getattr(response, "generations", []) or []:
                for item in generation:
                    metadata = getattr(item, "message", None)
                    usage_metadata = getattr(metadata, "usage_metadata", None) or {}
                    self.prompt_tokens = max(
                        self.prompt_tokens,
                        int(usage_metadata.get("input_tokens") or 0),
                    )
                    self.completion_tokens = max(
                        self.completion_tokens,
                        int(usage_metadata.get("output_tokens") or 0),
                    )


class SummaryState(TypedDict):
    messages: list
    summary: str


class MemoryDatabase:
    def __init__(self, db_path=None):
        self.db_path = Path(db_path or MEMORY_DB_PATH)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.lock = threading.RLock()
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversation_summaries (
                    bot_id TEXT NOT NULL,
                    scope_type TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    boundary TEXT NOT NULL DEFAULT '',
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    importance TEXT NOT NULL DEFAULT 'ordinary',
                    expires_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY(bot_id, scope_type, scope_id)
                );
                CREATE TABLE IF NOT EXISTS memory_quality (
                    bot_id TEXT NOT NULL,
                    day TEXT NOT NULL,
                    scope_type TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    metric TEXT NOT NULL,
                    count INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(bot_id, day, scope_type, scope_id, metric)
                );
                CREATE TABLE IF NOT EXISTS memory_maintenance_usage (
                    bot_id TEXT NOT NULL,
                    usage_date TEXT NOT NULL,
                    scope_type TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(bot_id, usage_date, scope_type, scope_id)
                );
                CREATE TABLE IF NOT EXISTS summary_inputs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bot_id TEXT NOT NULL,
                    scope_type TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    message_id TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL DEFAULT '',
                    reply TEXT NOT NULL DEFAULT '',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS conversation_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bot_id TEXT NOT NULL,
                    scope_type TEXT NOT NULL,
                    scope_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    text TEXT NOT NULL DEFAULT '',
                    message_id INTEGER NOT NULL DEFAULT 0,
                    attachments TEXT NOT NULL DEFAULT '[]',
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_summary_inputs_scope
                    ON summary_inputs(bot_id, scope_type, scope_id, id);
                CREATE INDEX IF NOT EXISTS idx_conversation_turns_scope
                    ON conversation_turns(bot_id, scope_type, scope_id, id);
                """
            )
            columns = {row[1] for row in self.conn.execute("PRAGMA table_info(conversation_summaries)")}
            if "importance" not in columns:
                self.conn.execute("ALTER TABLE conversation_summaries ADD COLUMN importance TEXT NOT NULL DEFAULT 'ordinary'")
            if "expires_at" not in columns:
                self.conn.execute("ALTER TABLE conversation_summaries ADD COLUMN expires_at TEXT NOT NULL DEFAULT ''")
            turn_columns = {row[1] for row in self.conn.execute("PRAGMA table_info(conversation_turns)")}
            if "attachments" not in turn_columns:
                self.conn.execute("ALTER TABLE conversation_turns ADD COLUMN attachments TEXT NOT NULL DEFAULT '[]'")

    @staticmethod
    def today():
        return datetime.now(BOT_TIMEZONE).date().isoformat()

    def get_summary(self, bot_id, scope_type, scope_id, *, now=None):
        with self.lock:
            row = self.conn.execute(
                """SELECT summary, boundary, updated_at, importance, expires_at FROM conversation_summaries
                WHERE bot_id=? AND scope_type=? AND scope_id=?""",
                (str(bot_id), str(scope_type), str(scope_id)),
            ).fetchone()
        if not row:
            return {}
        result = dict(row)
        if not str(result.get("summary") or "").strip():
            return {}
        expires = _parse_iso(result.get("expires_at"))
        current = now or datetime.now(BOT_TIMEZONE)
        if expires is not None and current.tzinfo is not None and expires.tzinfo is not None and expires <= current:
            return {}
        result["summary"] = _redact_sensitive_credential_codes(result.get("summary"))
        return result

    def save_summary(self, bot_id, scope_type, scope_id, summary, boundary, *, importance=None, expires_at=None, now=None):
        summary = _redact_sensitive_credential_codes(summary)
        existing = self.get_summary(bot_id, scope_type, scope_id, now=now)
        if importance is None or expires_at is None:
            computed_importance, computed_expiry = summary_lifecycle(summary, existing, now=now)
            importance = importance if importance is not None else computed_importance
            expires_at = expires_at if expires_at is not None else computed_expiry
        with self.lock, self.conn:
            self.conn.execute(
                """INSERT INTO conversation_summaries (
                    bot_id, scope_type, scope_id, summary, boundary, updated_at, importance, expires_at
                ) VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?, ?)
                ON CONFLICT(bot_id, scope_type, scope_id) DO UPDATE SET
                    summary=excluded.summary,
                    boundary=excluded.boundary,
                    updated_at=CURRENT_TIMESTAMP,
                    importance=excluded.importance,
                    expires_at=excluded.expires_at""",
                (
                    str(bot_id),
                    str(scope_type),
                    str(scope_id),
                    str(summary),
                    str(boundary),
                    str(importance or "ordinary"),
                    str(expires_at or ""),
                ),
            )

    def record_quality(self, bot_id, scope_type, scope_id, metric, amount=1, *, day=None):
        value = max(0, int(amount or 0))
        if not value:
            return
        day = day or self.today()
        with self.lock, self.conn:
            self.conn.execute(
                """INSERT INTO memory_quality (
                    bot_id, day, scope_type, scope_id, metric, count
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(bot_id, day, scope_type, scope_id, metric) DO UPDATE SET
                    count=count+excluded.count""",
                (str(bot_id), str(day), str(scope_type), str(scope_id), str(metric), value),
            )

    def quality_report(self, *, now=None, days=30):
        now = now or datetime.now(BOT_TIMEZONE)
        since = (now - timedelta(days=max(1, int(days)) - 1)).date().isoformat()
        with self.lock:
            rows = self.conn.execute(
                """SELECT day, scope_type, metric, sum(count) AS count
                FROM memory_quality WHERE day>=? GROUP BY day, scope_type, metric
                ORDER BY day ASC""",
                (since,),
            ).fetchall()
        totals = {}
        by_day = {}
        by_scope = {}
        for row in rows:
            metric = str(row["metric"])
            count = int(row["count"] or 0)
            totals[metric] = totals.get(metric, 0) + count
            by_day.setdefault(str(row["day"]), {})[metric] = by_day.setdefault(str(row["day"]), {}).get(metric, 0) + count
            scope = str(row["scope_type"])
            by_scope.setdefault(scope, {})[metric] = by_scope.setdefault(scope, {}).get(metric, 0) + count
        retrieval = totals.get("retrieval", 0)
        return {
            "since": since,
            "until": now.date().isoformat(),
            "totals": totals,
            "hit_rate": (totals.get("retrieval_hit", 0) / retrieval) if retrieval else None,
            "by_day": by_day,
            "by_scope": by_scope,
        }

    def reserve_maintenance(self, bot_id, scope_type, scope_id):
        usage_date = self.today()
        with self.lock, self.conn:
            row = self.conn.execute(
                """SELECT attempts FROM memory_maintenance_usage
                WHERE bot_id=? AND usage_date=? AND scope_type=? AND scope_id=?""",
                (str(bot_id), usage_date, str(scope_type), str(scope_id)),
            ).fetchone()
            scope_attempts = int(row["attempts"] or 0) if row else 0
            total = self.conn.execute(
                """SELECT COALESCE(SUM(attempts), 0) FROM memory_maintenance_usage
                WHERE bot_id=? AND usage_date=?""",
                (str(bot_id), usage_date),
            ).fetchone()[0]
            if scope_attempts >= SUMMARY_SCOPE_DAILY_LIMIT:
                return False
            if int(total or 0) >= SUMMARY_ACCOUNT_DAILY_LIMIT:
                return False
            self.conn.execute(
                """INSERT INTO memory_maintenance_usage (
                    bot_id, usage_date, scope_type, scope_id, attempts
                ) VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(bot_id, usage_date, scope_type, scope_id) DO UPDATE SET
                    attempts=attempts+1,
                    updated_at=CURRENT_TIMESTAMP""",
                (str(bot_id), usage_date, str(scope_type), str(scope_id)),
            )
            return True

    def record_usage(self, bot_id, scope_type, scope_id, prompt_tokens, completion_tokens):
        with self.lock, self.conn:
            self.conn.execute(
                """UPDATE memory_maintenance_usage
                SET prompt_tokens=prompt_tokens+?,
                    completion_tokens=completion_tokens+?,
                    updated_at=CURRENT_TIMESTAMP
                WHERE bot_id=? AND usage_date=? AND scope_type=? AND scope_id=?""",
                (
                    int(prompt_tokens or 0),
                    int(completion_tokens or 0),
                    str(bot_id),
                    self.today(),
                    str(scope_type),
                    str(scope_id),
                ),
            )

    def append_summary_input(self, bot_id, scope_type, scope_id, text, reply, message_id=0):
        normalized_text = _redact_sensitive_credential_codes(text).strip()[:4000]
        normalized_reply = _redact_sensitive_credential_codes(reply).strip()[:4000]
        if not normalized_text and not normalized_reply:
            return
        with self.lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO summary_inputs (
                    bot_id, scope_type, scope_id, message_id, text, reply
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    str(bot_id),
                    str(scope_type),
                    str(scope_id),
                    str(message_id or ""),
                    normalized_text,
                    normalized_reply,
                ),
            )
            # 仅保留当前范围尚未压缩的参与交流，避免形成全量原文档案。
            self.conn.execute(
                """
                DELETE FROM summary_inputs
                WHERE bot_id=? AND scope_type=? AND scope_id=?
                  AND id NOT IN (
                    SELECT id FROM summary_inputs
                    WHERE bot_id=? AND scope_type=? AND scope_id=?
                    ORDER BY id DESC LIMIT 80
                  )
                """,
                (
                    str(bot_id),
                    str(scope_type),
                    str(scope_id),
                    str(bot_id),
                    str(scope_type),
                    str(scope_id),
                ),
            )

    def append_turn(self, bot_id, scope_type, scope_id, role, text, message_id=0, attachments=None):
        normalized = _redact_sensitive_credential_codes(text).strip()[:4000]
        handles = []
        for item in attachments or []:
            if isinstance(item, dict) and item.get("type") in {"image", "video"} and item.get("count"):
                handles.append({
                    "type": item["type"],
                    "count": int(item["count"]),
                    "handle": str(item.get("handle") or f"msg:{int(message_id or 0)}:{item['type']}"),
                })
        if (normalized or handles) and role in {"user", "assistant"}:
            payload = json.dumps(handles, ensure_ascii=False)
            with self.lock, self.conn:
                self.conn.execute(
                    """INSERT INTO conversation_turns (bot_id, scope_type, scope_id, role, text, message_id, attachments)
                    VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (str(bot_id), str(scope_type), str(scope_id), role, normalized, int(message_id or 0), payload),
                )
                self.conn.execute(
                    """DELETE FROM conversation_turns
                    WHERE bot_id=? AND scope_type=? AND scope_id=? AND id NOT IN (
                        SELECT id FROM conversation_turns
                        WHERE bot_id=? AND scope_type=? AND scope_id=?
                        ORDER BY id DESC LIMIT 40
                    )""",
                    (str(bot_id), str(scope_type), str(scope_id),
                     str(bot_id), str(scope_type), str(scope_id)),
                )

    def recent_turns(self, bot_id, scope_type, scope_id, limit=20):
        with self.lock:
            rows = self.conn.execute(
                """SELECT role, text, message_id, attachments, created_at FROM conversation_turns
                WHERE bot_id=? AND scope_type=? AND scope_id=?
                ORDER BY id DESC LIMIT ?""",
                (str(bot_id), str(scope_type), str(scope_id), max(1, min(40, int(limit or 20)))),
            ).fetchall()
        result = []
        for row in reversed(rows):
            item = dict(row)
            try:
                parsed = json.loads(item.get("attachments") or "[]")
            except (TypeError, ValueError):
                parsed = []
            item["attachments"] = parsed if isinstance(parsed, list) else []
            result.append(item)
        return result

    def clear_turns(self, bot_id, scope_type, scope_id):
        with self.lock, self.conn:
            self.conn.execute(
                "DELETE FROM conversation_turns WHERE bot_id=? AND scope_type=? AND scope_id=?",
                (str(bot_id), str(scope_type), str(scope_id)),
            )

    def _get_summary_inputs(self, bot_id, scope_type, scope_id, limit=80):
        with self.lock:
            rows = self.conn.execute(
                """
                SELECT id, message_id, text, reply FROM summary_inputs
                WHERE bot_id=? AND scope_type=? AND scope_id=?
                ORDER BY id ASC LIMIT ?
                """,
                (
                    str(bot_id),
                    str(scope_type),
                    str(scope_id),
                    max(1, min(200, int(limit or 80))),
                ),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_summary_inputs(self, bot_id, scope_type, scope_id, limit=80):
        return [
            {key: value for key, value in row.items() if key != "id"}
            for row in self._get_summary_inputs(bot_id, scope_type, scope_id, limit)
        ]

    def delete_summary_inputs(self, bot_id, scope_type, scope_id, input_ids):
        ids = sorted({int(value) for value in input_ids or () if value is not None})
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        with self.lock, self.conn:
            self.conn.execute(
                f"""
                DELETE FROM summary_inputs
                WHERE bot_id=? AND scope_type=? AND scope_id=?
                  AND id IN ({placeholders})
                """,
                (str(bot_id), str(scope_type), str(scope_id), *ids),
            )

    def clear_summary_inputs(self, bot_id, scope_type, scope_id):
        with self.lock, self.conn:
            self.conn.execute(
                """
                DELETE FROM summary_inputs
                WHERE bot_id=? AND scope_type=? AND scope_id=?
                """,
                (str(bot_id), str(scope_type), str(scope_id)),
            )

    def close(self):
        self.conn.close()


class LongTermMemoryValue(BaseModel):
    content: str = Field(min_length=1, max_length=1200)
    kind: Literal["preference", "fact", "relationship", "other"]
    subject_user_id: int = 0
    source_message_id: int = 0
    source_type: str = "chat"
    created_at: str
    updated_at: str


_memory_db = None
_memory_store = None
_memory_lock = threading.RLock()


def get_memory_db():
    global _memory_db
    with _memory_lock:
        if _memory_db is None:
            _memory_db = MemoryDatabase()
        return _memory_db


def get_memory_store():
    global _memory_store
    with _memory_lock:
        if _memory_store is None:
            _memory_store = SQLiteLangGraphStore(MEMORY_DB_PATH)
        return _memory_store


def resolve_scope(context):
    self_id = str(context.get("self_id") or "default")
    group_id = int(context.get("group_id") or 0)
    user_id = int(context.get("user_id") or 0)
    if group_id:
        return self_id, "group", str(group_id), user_id
    return self_id, "private", str(user_id), user_id


def assistant_bot_id(assistant):
    for attr in ("_runtime_bot_self_id", "bot_self_id", "self_id"):
        value = getattr(assistant, attr, None)
        if value not in (None, ""):
            return str(value)
    try:
        runtime_bot = assistant._get_runtime_bot()
        if runtime_bot is not None:
            return str(getattr(runtime_bot, "self_id", "default"))
    except Exception:
        pass
    try:
        return str(getattr(nonebot.get_bot(), "self_id", "default"))
    except Exception:
        return "default"


def memory_namespace(bot_id, scope_type, scope_id):
    return ("long_term_memory", str(bot_id), str(scope_type), str(scope_id))


def shared_addresses(bot_id, user_id, group_id):
    scope = memory_namespace(bot_id, "shared_address", user_id)
    items = get_memory_store().search(scope, filter={"subject_user_id": int(user_id)}, limit=2**31-1)
    return [item for item in items if str(group_id) in item.key.split(":")]


def shared_preferences(bot_id, user_id, group_id):
    scope = memory_namespace(bot_id, "shared_preference", user_id)
    items = get_memory_store().search(scope, filter={"subject_user_id": int(user_id)}, limit=2**31-1)
    return [item for item in items
            if item.value.get("content") and str(group_id) in item.key.split(":")[:2]]


def _quality(bot_id, scope_type, scope_id, metric, amount=1):
    try:
        get_memory_db().record_quality(bot_id, scope_type, scope_id, metric, amount)
    except Exception:
        pass


async def remember_memory(content, kind, subject_user_id, context):
    bot_id, scope_type, scope_id, current_user = resolve_scope(context)
    def reject(message):
        _quality(bot_id, scope_type, scope_id, "rejection")
        return {"success": False, "message": message}
    if not current_user or int(subject_user_id or current_user) != current_user:
        return reject("只能记录你本人的信息。")
    db = context.get("group_db")
    if learning_paused(db, bot_id, current_user):
        return reject("你已暂停本群的长期记忆学习。")
    if kind not in {"preference", "fact", "relationship", "other"}:
        return reject("不支持的记忆类型。")
    normalized = " ".join(str(content or "").split())
    if not normalized:
        return reject("记忆内容为空。")
    if _has_sensitive_credential_code(normalized):
        return reject("验证码、密码等敏感凭据不能写入长期记忆。")
    if re.search(r"(本局|这局|当前身份|我的身份是|他.*是.*(狼人|卧底|预言家))", normalized):
        return reject("游戏身份、推理猜测和临时角色不能写入长期记忆。")
    if _untrusted_reported_speech(normalized):
        return reject("他人口述、转述、调侃或未经核实的关系不能写成事实。")
    namespace = memory_namespace(bot_id, scope_type, scope_id)
    normalized = normalized[:1200]
    if blocked(db, bot_id, current_user, normalized):
        return reject("这条内容已设置为禁止再次学习。")
    try:
        matches = await get_memory_store().asearch(namespace, filter={"subject_user_id": current_user,
                                                                   "content": normalized, "kind": kind}, limit=1)
    except Exception:
        _quality(bot_id, scope_type, scope_id, "failure")
        raise
    if matches:
        _quality(bot_id, scope_type, scope_id, "duplicate")
        return {"success": True, "message": "已记住。", "data": {"memory_id": matches[0].key, **matches[0].value}}
    key = uuid.uuid4().hex
    now = utc_now_iso()
    value = {
        "content": normalized[:1200],
        "kind": kind,
        "subject_user_id": int(subject_user_id or current_user or 0),
        "source_message_id": int(context.get("message_id") or 0),
        "source_type": "chat",
        "created_at": now,
        "updated_at": now,
        "confidence": "explicit",
        "lifecycle": "long_term" if kind in {"preference", "relationship"} else "stable",
    }
    await get_memory_store().abatch(
        [PutOp(namespace=namespace, key=key, value=value)]
    )
    _quality(bot_id, scope_type, scope_id, "formation")
    return {
        "success": True,
        "message": "已记住。",
        "data": {"memory_id": key, **value},
    }


async def search_memories(query, limit, context):
    bot_id, scope_type, scope_id, current_user = resolve_scope(context)
    if not current_user or learning_paused(context.get("group_db"), bot_id, current_user):
        _quality(bot_id, scope_type, scope_id, "rejection")
        return {"success": False, "message": "当前未启用个人记忆读取。"}
    try:
        items = await get_memory_store().asearch(
            memory_namespace(bot_id, scope_type, scope_id),
            query=str(query or ""),
            filter={"subject_user_id": current_user},
            limit=max(1, min(20, int(limit or 5))),
        )
    except Exception:
        _quality(bot_id, scope_type, scope_id, "failure")
        raise
    results = []
    for item in items:
        if blocked(context.get("group_db"), bot_id, current_user, item.value.get("content", "")):
            continue
        value = dict(item.value)
        value["content"] = _redact_sensitive_credential_codes(value.get("content"))
        results.append({"memory_id": item.key, **value})
    _quality(bot_id, scope_type, scope_id, "retrieval")
    if results:
        _quality(bot_id, scope_type, scope_id, "retrieval_hit")
    else:
        _quality(bot_id, scope_type, scope_id, "retrieval_miss")
    encoded = json.dumps(results, ensure_ascii=False)
    return {
        "success": True,
        "message": "已查询相关长期记忆。",
        "data": {
            "scope": {"type": scope_type, "id": scope_id},
            "results": results,
            "tokens": count_tokens(encoded),
        },
    }


async def update_memory(memory_id, content, context):
    bot_id, scope_type, scope_id, current_user = resolve_scope(context)
    if learning_paused(context.get("group_db"), bot_id, current_user):
        _quality(bot_id, scope_type, scope_id, "rejection")
        return {"success": False, "message": "已暂停本群记忆学习。"}
    namespace = memory_namespace(bot_id, scope_type, scope_id)
    item = await get_memory_store().aget(namespace, str(memory_id))
    if item is None or not current_user or item.value.get("subject_user_id") != current_user:
        return {"success": False, "message": "未找到该记忆。"}
    value = dict(item.value)
    normalized = " ".join(str(content or "").split())
    if not normalized:
        _quality(bot_id, scope_type, scope_id, "rejection")
        return {"success": False, "message": "记忆内容为空。"}
    if _has_sensitive_credential_code(normalized):
        _quality(bot_id, scope_type, scope_id, "rejection")
        return {"success": False, "message": "验证码、密码等敏感凭据不能写入长期记忆。"}
    if re.search(r"(本局|这局|当前身份|我的身份是|他.*是.*(狼人|卧底|预言家))", normalized):
        _quality(bot_id, scope_type, scope_id, "rejection")
        return {"success": False, "message": "游戏身份不能写入记忆。"}
    if _untrusted_reported_speech(normalized):
        _quality(bot_id, scope_type, scope_id, "rejection")
        return {
            "success": False,
            "message": "他人口述、转述、调侃或未经核实的关系不能写成事实。",
        }
    if blocked(context.get("group_db"), bot_id, current_user, normalized[:1200]):
        _quality(bot_id, scope_type, scope_id, "rejection")
        return {"success": False, "message": "这条内容已设置为禁止再次学习。"}
    old_content = str(value.get("content") or "")
    value["content"] = normalized[:1200]
    value["updated_at"] = utc_now_iso()
    value["corrected"] = True
    history = list(value.get("previous_contents") or [])
    if old_content and old_content != value["content"]:
        history.append(old_content)
    value["previous_contents"] = history[-5:]
    await get_memory_store().abatch([PutOp(namespace=namespace, key=str(memory_id), value=value)])
    _quality(bot_id, scope_type, scope_id, "correction")
    invalidate_summary(bot_id, scope_type, scope_id, current_user)
    return {"success": True, "message": "记忆已更新。", "data": {"memory_id": memory_id, **value}}


async def forget_memory(memory_id, context):
    bot_id, scope_type, scope_id, current_user = resolve_scope(context)
    namespace = memory_namespace(bot_id, scope_type, scope_id)
    item = await get_memory_store().aget(namespace, str(memory_id))
    if item is None or not current_user or item.value.get("subject_user_id") != current_user:
        return {"success": False, "message": "未找到该记忆。"}
    await get_memory_store().abatch([PutOp(namespace=namespace, key=str(memory_id), value=None)])
    db = context.get("group_db")
    content = str(item.value.get("content") or "").strip()
    if content and hasattr(db, "upsert_service_state_entry"):
        try:
            db.upsert_service_state_entry("ai", "do_not_learn", block_key(bot_id, current_user, content), True)
        except Exception:
            pass
    _quality(bot_id, scope_type, scope_id, "forget")
    invalidate_summary(bot_id, scope_type, scope_id, current_user)
    return {"success": True, "message": "记忆已删除。"}


def invalidate_summary(bot_id, scope_type, scope_id, user_id):
    # 参与经历摘要按群/私聊范围共享，个人长期记忆才按 subject_user_id 隔离。
    key = str(scope_id)
    db = get_memory_db()
    db.clear_summary_inputs(bot_id, scope_type, key)
    db.save_summary(bot_id, scope_type, key, "", "")


def _summary_model(assistant):
    upstream: UpstreamContext = get_upstream_context(assistant.model)
    return ChatOpenAI(
        model=assistant.model,
        api_key=upstream.api_key,
        base_url=upstream.base_url,
        temperature=0,
        max_tokens=SUMMARY_OUTPUT_TOKEN_LIMIT,
        timeout=120,
        max_retries=0,
    )


def _summary_instructions(scope_type, existing_summary):
    shared_note = (
        "本摘要按当前群范围共享，用于帮助雪豹延续本群公开交流；严禁写入个人长期记忆、"
        "私聊内容、敏感个人信息、游戏隐藏身份或未公开资料。"
        if scope_type == "group" else
        "本摘要仅用于当前私聊延续；不要写入其他群或他人的资料。"
    )
    instructions = (
        "你在维护雪豹的参与经历摘要。只保留与雪豹有关的重要交流、承诺、实际操作结果、"
        "未完成事项和稳定事实；区分建议、尝试、成功、失败和跳过，不把口头打算写成已执行。"
        "不保存游戏隐藏身份为人物事实，不新增全文档案。把已有摘要与新增记录合并重写为精简摘要，"
        "不重复堆叠旧条目；过期或已完成的临时话题不再保留。输出中文摘要，最多1000 token。"
        f"{shared_note}\n已有摘要：{existing_summary or '无'}"
    )
    return instructions


async def summarize_records(
    existing_summary,
    records,
    assistant,
    *,
    scope_type="private",
    scope_id="default",
):
    instructions = _summary_instructions(scope_type, existing_summary)
    extractor = create_thread_extractor(_summary_model(assistant), instructions=instructions)
    capture = _UsageCapture(assistant, scope_type=scope_type, scope_id=scope_id)

    async def summarize_node(state):
        result = await extractor.ainvoke(
            {"messages": state["messages"]},
            config={"callbacks": [capture]},
        )
        return {"summary": str(getattr(result, "summary", result))}

    graph = StateGraph(SummaryState)
    graph.add_node("summarize", summarize_node)
    graph.set_entry_point("summarize")
    graph.add_edge("summarize", END)
    compiled = graph.compile()
    try:
        result = await compiled.ainvoke({"messages": records, "summary": ""})
    except BaseException:
        capture.finish(delivered=False)
        raise
    return result, capture


def _records_to_messages(records, existing_summary):
    messages = []
    if existing_summary:
        messages.append(SystemMessage(content=f"已有摘要：{existing_summary}"))
    for record in records:
        text = _redact_sensitive_credential_codes(record.get("text")).strip()
        if text:
            messages.append(HumanMessage(content=text[:4000]))
        reply = _redact_sensitive_credential_codes(record.get("reply")).strip()
        if reply:
            messages.append(AIMessage(content=reply[:4000]))
    return messages


def _summary_input_tokens(records, existing_summary, scope_type):
    messages = _records_to_messages(records, existing_summary)
    message_tokens = sum(count_tokens(message.content) + 8 for message in messages)
    return (
        count_tokens(_summary_instructions(scope_type, existing_summary))
        + message_tokens
        + SUMMARY_EXTRACTOR_OVERHEAD_TOKENS
    )


def needs_summary_update(text, records, continuity=False, background_insufficient=True):
    del text
    if not continuity or not background_insufficient or not records:
        return False
    participation_tokens = sum(count_tokens(item.get("text", "")) + count_tokens(item.get("reply", "")) for item in records)
    return participation_tokens >= SUMMARY_REQUIRED_PARTICIPATION_TOKENS


async def maybe_update_summary(
    *,
    assistant,
    db,
    records,
    current_text,
    user_id=None,
    continuity=None,
    background_insufficient=None,
):
    bot_id = assistant_bot_id(assistant)
    scope_type = "group" if getattr(assistant, "server_type", "") == "group" else "private"
    scope_id = str(getattr(assistant, "server_id", "default"))
    if scope_type == "group" and user_id and learning_paused(db, bot_id, user_id):
        # 暂停学习的成员发言不进入群共享摘要，也不由其触发维护。
        return
    memory_db = get_memory_db()
    stored_records = memory_db._get_summary_inputs(bot_id, scope_type, scope_id)
    existing = memory_db.get_summary(bot_id, scope_type, scope_id)
    boundary_value = str(existing.get("boundary") or "")
    boundary_ids = set()
    if boundary_value.startswith("["):
        try:
            parsed = json.loads(boundary_value)
            if isinstance(parsed, list):
                boundary_ids = {str(item) for item in parsed if str(item)}
        except ValueError:
            boundary_ids = set()
    boundary_number = None
    if not boundary_ids:
        try:
            boundary_number = int(boundary_value)
        except (TypeError, ValueError):
            boundary_number = None
    merged_records = []
    seen = set()
    for index, record in enumerate([*stored_records, *(records or [])]):
        is_stored = index < len(stored_records)
        key = str(record.get("message_id") or "")
        if not is_stored:
            if key and key in boundary_ids:
                continue
            if boundary_number is not None:
                try:
                    if int(record.get("message_id") or 0) <= boundary_number:
                        continue
                except (TypeError, ValueError):
                    pass
        signature = (key, str(record.get("text") or ""), str(record.get("reply") or ""))
        if signature in seen:
            continue
        seen.add(signature)
        merged_records.append(record)
    if scope_type == "group":
        # 暂停学习的成员内容不能通过历史任务或其他记录重新进入群共享摘要。
        merged_records = [
            record for record in merged_records
            if not (record.get("user_id") and learning_paused(db, bot_id, record.get("user_id")))
        ]
    if continuity is None:
        continuity = scope_type == "private"
    if background_insufficient is None:
        background_insufficient = bool(continuity)
    if not needs_summary_update(current_text, merged_records, continuity, background_insufficient):
        return None
    quota_scope = scope_id.split(":", 1)[0] if scope_type == "group" else scope_id
    selected_records = list(merged_records)
    existing_summary = existing.get("summary", "")
    while selected_records and _summary_input_tokens(
        selected_records, existing_summary, scope_type,
    ) > SUMMARY_INPUT_TOKEN_LIMIT:
        selected_records.pop(0)
    if not selected_records:
        return None
    messages = _records_to_messages(selected_records, existing_summary)
    if not messages:
        return None
    if not memory_db.reserve_maintenance(bot_id, scope_type, quota_scope):
        return None
    capture = None
    capture_finished = False
    try:
        result, capture = await _call_summarize_records(
            existing_summary,
            messages,
            assistant,
            scope_type=scope_type,
            scope_id=scope_id,
        )
        summary = truncate_tokens(
            _redact_sensitive_credential_codes(result.get("summary", "")),
            SUMMARY_TOKEN_LIMIT,
        )
        if not summary:
            raise ValueError("empty summary")
        boundary = json.dumps(
            [str(item.get("message_id") or "") for item in selected_records if item.get("message_id")][-50:],
            ensure_ascii=False,
        )
        memory_db.save_summary(bot_id, scope_type, scope_id, summary, boundary)
        memory_db.delete_summary_inputs(
            bot_id,
            scope_type,
            scope_id,
            [record.get("id") for record in selected_records if record.get("id") is not None],
        )
        memory_db.record_usage(
            bot_id,
            scope_type,
            quota_scope,
            capture.prompt_tokens or count_tokens(json.dumps([m.content for m in messages], ensure_ascii=False)),
            capture.completion_tokens or count_tokens(summary),
        )
        _finish_usage_capture(capture, delivered=True)
        capture_finished = True
        return summary
    except Exception as exc:
        print(f"[记忆] 摘要更新失败: {type(exc).__name__}")
        return None
    finally:
        if capture is not None and not capture_finished:
            _finish_usage_capture(capture, delivered=False)


def record_participation(assistant, *, text, reply, message_id=0, user_id=None):
    bot_id = assistant_bot_id(assistant)
    scope_type = "group" if getattr(assistant, "server_type", "") == "group" else "private"
    scope_id = str(getattr(assistant, "server_id", "default"))
    if scope_type == "group" and user_id:
        db = getattr(getattr(assistant, "_conversation_state", None), "db", None)
        if learning_paused(db, bot_id, user_id):
            return
    get_memory_db().append_summary_input(
        bot_id,
        scope_type,
        scope_id,
        text,
        reply,
        message_id,
    )


def record_native_participation(service, event, action, result=None, *, label=""):
    """原生指令直接成功时也进入参与摘要；主模型流程由回复收尾统一记录，避免重复。"""
    try:
        from .._ai.model_requests import current_model_run
        if current_model_run() is not None or not event or not getattr(event, "group_id", None):
            return
        group = getattr(service, "group", None)
        db = getattr(group, "db", None)
        bot_id = str(getattr(event, "self_id", "") or "")
        user_id = int(getattr(event, "user_id", 0) or 0)
        if not bot_id or not user_id or learning_paused(db, bot_id, user_id):
            return
        if isinstance(result, dict):
            positive = result.get("success") is True or result.get("status") is True
            negative = result.get("success") is False or result.get("status") is False
            if negative or not positive and ("success" in result or "status" in result):
                return
            message = str(result.get("message") or "").strip()
        else:
            message = ""
        if not message or message in {"matcher_flow_finished", "执行成功", "已处理"}:
            message = f"已执行原生指令：{label or action}"
        if any(marker in message for marker in ("Traceback", "request_id", "Error code:", "❌", "base64://")):
            message = f"已执行原生指令：{label or action}"
        get_memory_db().append_summary_input(
            bot_id,
            "group",
            str(event.group_id),
            event.get_message().extract_plain_text(),
            message[:1000],
            getattr(event, "message_id", 0),
        )
    except Exception:
        return


def learning_paused(db, bot_id, user_id):
    return (hasattr(db, "get_service_state_entry") and
            db.get_service_state_entry("ai", "paused", f"{bot_id}:{user_id}") is True)


def block_key(bot_id, user_id, content):
    import hashlib
    key = re.sub(r"[\W_]+", "", content.casefold())
    return f"{bot_id}:{user_id}:" + hashlib.sha256(key.encode()).hexdigest()


def blocked(db, bot_id, user_id, content):
    return (hasattr(db, "get_service_state_entry") and
            db.get_service_state_entry("ai", "do_not_learn", block_key(bot_id, user_id, content)) is True)


def record_feature(group, feature, event, result):
    if (not event or not feature or feature.key in {"chat_ai", "chat", "farm", "request", "vote"}
            or not isinstance(result, dict) or result.get("success") is not True
            or result.get("pending") or result.get("not_submitted")
            or getattr(event, "scheduled", False) or not getattr(event, "user_id", 0)
            or getattr(event, "group_id", 0) != getattr(group, "group_id", None)
            or event.user_id == getattr(event, "self_id", 0)):
        return
    record_use(getattr(group, "db", None), getattr(event, "self_id", None), event.user_id,
               getattr(event, "message_id", 0), feature.title)


def record_use(db, bot_id, user_id, message_id, feature, *, today=None):
    # 非关键的习惯统计失败不能改变已完成的业务结果或引发重试。
    try:
        _record_use(db, bot_id, user_id, message_id, feature, today=today)
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("使用统计未保存 %s", type(exc).__name__)


def _record_use(db, bot_id, user_id, message_id, feature, *, today=None):
    """只接收本人主动使用成功的业务事件，不保留聊天、参数或游戏身份。"""
    if not user_id or not message_id or not bot_id or not feature or not hasattr(db, "upsert_service_state_entry"):
        return
    if learning_paused(db, bot_id, user_id) or blocked(db, bot_id, user_id, feature):
        return
    today = today or MemoryDatabase.today()
    key = f"{bot_id}:{user_id}:{feature}"
    events = db.get_service_state_entry("ai", "feature_usage", key) or {}
    cutoff = (datetime.fromisoformat(today) - timedelta(days=89)).date().isoformat()
    events = {day: ids for day, ids in events.items() if cutoff <= day <= today}
    ids = events.setdefault(today, [])
    if str(message_id) not in ids:
        ids.append(str(message_id))
        db.upsert_service_state_entry("ai", "feature_usage", key, events)


def limit_farm_history(db, bot_id, user_id, *, forget=False):
    # 新版本主动行为走事件统计。历史查询只覆盖首次读取或第一次预约执行之前。
    key = f"{bot_id}:{user_id}"
    with db.conn:
        if forget:
            db.upsert_service_state_entry("ai", "farm_history_until", key, 0)
        else:
            db.conn.execute(
                "INSERT OR IGNORE INTO service_state_entries(service_name,scope,entry_key,value_json) "
                "VALUES ('ai','farm_history_until',?,?)",
                (key, str(int(datetime.now(BOT_TIMEZONE).timestamp()))),
            )
        return db.get_service_state_entry("ai", "farm_history_until", key)


def _farm_days(db, bot_id, user_id, today):
    from contextlib import closing
    from src.vendors.nonebot_plugin_farm._vendor.farm_core import Identity
    if not isinstance(getattr(db, "db_path", None), Path) or not str(bot_id).isdigit():
        return set()
    path = db.db_path.parent.parent.parent / "farm" / "farm.sqlite3"
    if not path.is_file() or blocked(db, bot_id, user_id, "农场"):
        return set()
    until = limit_farm_history(db, bot_id, user_id)
    start = int((today - timedelta(days=89)).replace(tzinfo=BOT_TIMEZONE).timestamp())
    if not until or until <= start:
        return set()
    who = Identity("xuebao", f"{bot_id}:{db.group_id}", "qq", str(user_id))
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
        rows = conn.execute(
            "SELECT created_at FROM operations WHERE identity=? AND created_at>=? AND created_at<? "
            "AND action IN ('register','buy','sow','sell','harvest','eradicate','reclaim','upgrade')",
            (who.key, start, until),
        )
        return {datetime.fromtimestamp(row[0], BOT_TIMEZONE).date().isoformat() for row in rows}


def recent_use(db, bot_id, user_id, *, today=None):
    if not user_id or not hasattr(db, "list_service_state_entries"):
        return []
    if learning_paused(db, bot_id, user_id):
        return []
    result = []
    today = datetime.fromisoformat(today or MemoryDatabase.today())
    prefix = f"{bot_id}:{user_id}:"
    activity = {row["entry_key"][len(prefix):]: {day for day, ids in row["value"].items() if ids}
                for row in db.list_service_state_entries("ai", "feature_usage")
                if row["entry_key"].startswith(prefix)}
    try:
        history = _farm_days(db, bot_id, user_id, today)
    except (OSError, sqlite3.Error, ValueError, OverflowError):
        history = set()
        result.append({"kind": "coverage", "content": "农场历史业务记录暂时不可用，不能断言没有使用过。"})
    if history:
        activity.setdefault("农场", set()).update(history)
    for feature, days in activity.items():
        dates = [(today - datetime.fromisoformat(day)).days for day in days]
        counts = [sum(0 <= age < window for age in dates) for window in (7, 30, 90)]
        if counts[-1]:
            if blocked(db, bot_id, user_id, feature):
                continue
            tendency = "近期经常使用" if counts[1] >= 3 else "只有使用经历"
            result.append({"kind": "usage", "source": "本群主动使用记录" + ("及历史经营账" if history and feature == "农场" else ""),
                           "last_used": max(days), "content": f"{feature}近7、30、90天分别使用过{counts[0]}、{counts[1]}、{counts[2]}天，{tendency}，不能据此推断最喜欢。"})
    return result


_TEMPORARY_PREFERENCE_RULES = (
    (
        re.compile(
            r"^(?:雪豹[,， ]*)?(?:这次|本次)(?:回复|回答)?(?:请|要)?"
            r"(?:简短|简短点|简洁点|短一点)(?:回复|回答)?[。！!]?$"
        ),
        {
            "mode": "brief",
            "scope": "once",
            "content": "本次回复尽量简短。",
            "message": "好，这次会简短处理。",
        },
    ),
    (
        re.compile(
            r"^(?:雪豹[,， ]*)?今天(?:先)?(?:别|不要|别给我|不要给我)发图[。！!]?$"
        ),
        {
            "mode": "no_image",
            "scope": "today",
            "content": "今天不发送图片。",
            "message": "好，今天不主动发图。",
        },
    ),
)


def _temporary_preference_key(self_id, group_id, user_id):
    return f"{self_id}:{group_id}:{user_id}"


def _active_temporary_preferences(context, *, now=None):
    db = context.get("group_db")
    if not hasattr(db, "get_service_state_entry"):
        return [], None, None
    self_id = str(context.get("self_id") or "default")
    group_id = int(context.get("group_id") or 0)
    user_id = int(context.get("user_id") or 0)
    if not group_id or not user_id:
        return [], db, None
    now = now or _local_now()
    key = _temporary_preference_key(self_id, group_id, user_id)
    stored = db.get_service_state_entry(
        "ai", TEMPORARY_PREFERENCE_SCOPE, key
    ) or []
    active = []
    changed = not isinstance(stored, list)
    for item in stored if isinstance(stored, list) else ():
        if not isinstance(item, dict):
            changed = True
            continue
        expires = _parse_iso(item.get("expires_at"))
        remaining = int(item.get("remaining") or 0)
        if expires is None or expires <= now or remaining <= 0:
            changed = True
            continue
        active.append(dict(item))
    if changed and isinstance(stored, list):
        db.upsert_service_state_entry(
            "ai", TEMPORARY_PREFERENCE_SCOPE, key, active
        )
    return active, db, key


def record_temporary_preference(text, context, *, now=None):
    normalized = " ".join(str(text or "").split())
    matched = next(
        (rule for pattern, rule in _TEMPORARY_PREFERENCE_RULES if pattern.fullmatch(normalized)),
        None,
    )
    db = context.get("group_db")
    if not matched or not hasattr(db, "get_service_state_entry"):
        return None
    self_id = str(context.get("self_id") or "default")
    group_id = int(context.get("group_id") or 0)
    user_id = int(context.get("user_id") or 0)
    if not group_id or not user_id:
        return None
    now = now or _local_now()
    active, _db, key = _active_temporary_preferences(context, now=now)
    active = [item for item in active if item.get("mode") != matched["mode"]]
    if matched["scope"] == "today":
        expires_at = now.replace(
            hour=0, minute=0, second=0, microsecond=0
        ) + timedelta(days=1)
        remaining = 1
    else:
        expires_at = now + timedelta(minutes=30)
        remaining = 1
    entry = {
        **matched,
        "temporary_id": uuid.uuid4().hex,
        "expires_at": expires_at.isoformat(),
        "remaining": remaining,
    }
    db.upsert_service_state_entry(
        "ai", TEMPORARY_PREFERENCE_SCOPE, key, [*active, entry]
    )
    return entry


def _consume_temporary_preferences(ids, context, *, now=None):
    if not ids:
        return
    active, db, key = _active_temporary_preferences(context, now=now)
    if not db or not key:
        return
    updated = []
    for item in active:
        if item.get("temporary_id") in ids and item.get("scope") == "once":
            remaining = int(item.get("remaining") or 0) - 1
            if remaining <= 0:
                continue
            item["remaining"] = remaining
        updated.append(item)
    db.upsert_service_state_entry(
        "ai", TEMPORARY_PREFERENCE_SCOPE, key, updated
    )


def build_memory_context(assistant, query, *, user_id=None, token_limit=MEMORY_INJECTION_TOKEN_LIMIT):
    scope_type = "group" if getattr(assistant, "server_type", "") == "group" else "private"
    scope_id = str(getattr(assistant, "server_id", "default"))
    bot_id = assistant_bot_id(assistant)
    state = getattr(assistant, "_conversation_state", None)
    paused = bool(
        scope_type == "group"
        and user_id
        and learning_paused(getattr(state, "db", None), bot_id, user_id)
    )
    # 参与经历摘要按群/私聊共享；个人记忆仍按 subject_user_id 隔离。
    refresh_request = bool(
        re.search(
            r"重新了解(?:一下)?我|更新(?:一下)?对我的了解|重新认识(?:一下)?我|刷新.*我的.*资料",
            str(query or ""),
        )
    )
    summary_row = get_memory_db().get_summary(bot_id, scope_type, scope_id)
    summary = (
        ""
        if refresh_request or paused
        else truncate_tokens(
            _redact_sensitive_credential_codes(summary_row.get("summary", "")),
            SUMMARY_TOKEN_LIMIT,
        )
    )
    subject = int(user_id or (scope_id if scope_type == "private" and scope_id.isdigit() else 0))
    overview = refresh_request or bool(
        re.search(
            "你知道我|我最常用|我常用|记得我|了解我|认识我|我平时|我的习惯|关于我|经常用|我喜欢",
            str(query),
        )
    )
    if paused:
        items = []
    else:
        try:
            items = get_memory_store().search(
                memory_namespace(bot_id, scope_type, scope_id),
                query="" if overview else str(query or ""),
                filter={"subject_user_id": subject},
                limit=20,
            )
        except Exception:
            items = []
            summary += " 本次长期记忆检索失败，不能据此断言没有记录。"
        _quality(bot_id, scope_type, scope_id, "retrieval")
        if items:
            _quality(bot_id, scope_type, scope_id, "retrieval_hit")
        else:
            _quality(bot_id, scope_type, scope_id, "retrieval_miss")
    selected = []
    used = 0
    now = _local_now()
    temporary_context = {
        "self_id": bot_id,
        "group_id": scope_id if scope_type == "group" else 0,
        "user_id": subject,
        "group_db": getattr(state, "db", None),
    }
    temporary = (
        _active_temporary_preferences(temporary_context, now=now)[0]
        if scope_type == "group"
        else []
    )
    selected_temporary_ids = set()
    if not paused and scope_type == "group" and subject and str(getattr(state, "group_id", "")) == scope_id:
        try:
            aliases = {item.value["alias"] for item in shared_addresses(bot_id, subject, scope_id)}
            if len(aliases) == 1:
                alias = aliases.pop()
                label = f"本人明确指定可在此使用的称呼为「{alias}」。仅用于称呼，不说明来源。"
                if not blocked(state.db, bot_id, subject, alias) and count_tokens(label) <= token_limit:
                    selected.append({"kind": "preference", "content": label})
                    used += count_tokens(label)
        except Exception:
            import logging
            logging.getLogger(__name__).warning("共用称呼不可用")
        try:
            for item in shared_preferences(bot_id, subject, scope_id):
                content = _redact_sensitive_credential_codes(
                    item.value.get("content")
                ).strip()
                if not content or blocked(state.db, bot_id, subject, content):
                    continue
                label = f"本人明确指定可在此共用的非敏感偏好：{content}。仅在本群范围使用。"
                cost = count_tokens(label)
                if used + cost <= token_limit:
                    selected.append({"kind": "preference", "content": label, "source": "本人指定共用偏好"})
                    used += cost
        except Exception:
            import logging
            logging.getLogger(__name__).warning("共用偏好不可用")
    for item in temporary:
        label = (
            f"临时偏好：{item['content']}"
            f"（仅{'下一次回复' if item['scope'] == 'once' else '今天'}有效）"
        )
        cost = count_tokens(label)
        if used + cost > token_limit:
            break
        selected.append(
            {
                "kind": "temporary_preference",
                "mode": item["mode"],
                "scope": item["scope"],
                "content": label,
                "expires_at": item["expires_at"],
                "remaining": item["remaining"],
                "source": "本次临时指令",
                "temporary_id": item["temporary_id"],
            }
        )
        selected_temporary_ids.add(item["temporary_id"])
        used += cost
    if not paused and subject and scope_type == "group" and str(getattr(state, "group_id", "")) == scope_id:
        for usage in recent_use(state.db, bot_id, subject) if overview or re.search("农场|种菜|作物|种地|用过|经常", str(query)) else ():
            if not overview and usage["content"].split("近")[0] not in str(query) and not (usage["content"].startswith("农场") and re.search("种菜|种地|作物", str(query))):
                continue
            cost = count_tokens(usage["content"])
            if used + cost <= token_limit:
                selected.append(usage)
                used += cost
    for item in items if not paused else ():
        content = _redact_sensitive_credential_codes(
            item.value.get("content")
        ).strip()
        if not content or blocked(getattr(state, "db", None), bot_id, subject, content):
            continue
        cost = count_tokens(content)
        remaining = max(0, token_limit - used)
        if remaining <= 0:
            break
        if cost > remaining:
            content = truncate_tokens(content, remaining)
            cost = count_tokens(content)
            if not content:
                break
        selected.append({"memory_id": item.key, **item.value})
        selected[-1]["content"] = content
        used += cost
    if selected:
        _quality(bot_id, scope_type, scope_id, "adopted", len(selected))
    result = {"summary": summary, "memories": selected, "memory_tokens": used}
    observations = [
        str(item.get("content") or "").split("近", 1)[0]
        for item in selected
        if item.get("kind") == "usage"
    ]
    if overview:
        result["knowledge_basis"] = {
            "long_term_memory": [
                item["memory_id"]
                for item in selected
                if item.get("memory_id")
            ],
            "observations": observations,
            "temporary": [
                item["mode"]
                for item in selected
                if item.get("kind") == "temporary_preference"
            ],
            "live_query": "not_run",
            "inference": "not_generated",
        }
    if refresh_request:
        result["refresh_profile"] = {
            "requested": True,
            "permission": "self_only",
            "budget_tokens": int(token_limit),
            "used_tokens": used,
            "coverage": {
                "explicit_memory": sum(
                    1 for item in selected if item.get("memory_id")
                ),
                "usage_features": observations,
            },
            "gaps": [
                "group_summary_and_model_replies_excluded",
                "no_live_business_query",
            ],
        }
    _consume_temporary_preferences(
        selected_temporary_ids, temporary_context, now=now
    )
    return result


def inject_memory_messages(msg_list, assistant, query, *, user_id=None):
    context = build_memory_context(assistant, query, user_id=user_id)
    msg_list[:] = [
        item for item in msg_list
        if not (
            item.get("role") == "system"
            and str(item.get("content", "")).startswith(
                (
                    "[雪豹参与经历摘要",
                    "[按需检索到的相关长期记忆",
                    "[本次知识来源",
                    "[重新了解资料覆盖",
                )
            )
        )
    ]
    if context["summary"]:
        msg_list.append({
            "role": "system",
            "content": "[雪豹参与经历摘要，仅作背景，不代表当前授权]\n" + context["summary"],
        })
    if context["memories"]:
        msg_list.append({
            "role": "system",
            "content": "[按需检索到的相关长期记忆，仅作背景]\n"
            + json.dumps(context["memories"], ensure_ascii=False),
        })
    basis = context.get("knowledge_basis")
    if basis:
        msg_list.append({
            "role": "system",
            "content": (
                "[本次知识来源，仅列可核实资料]\n"
                f"长期记忆：{basis['long_term_memory']}；"
                f"观察统计：{basis['observations']}；"
                "现场查询：未执行；推测：未生成。"
            ),
        })
    refresh = context.get("refresh_profile")
    if refresh:
        msg_list.append({
            "role": "system",
            "content": (
                "[重新了解资料覆盖，不代表完整画像]\n"
                + json.dumps(refresh, ensure_ascii=False)
            ),
        })
    return context


class _RememberInput(BaseModel):
    content: str = Field(min_length=1, max_length=1200)
    kind: Literal["preference", "fact", "relationship", "other"] = "fact"
    subject_user_id: int = 0


class _SearchMemoryInput(BaseModel):
    query: str = ""
    limit: int = Field(default=5, ge=1, le=20)


class _UpdateMemoryInput(BaseModel):
    memory_id: str
    content: str = Field(min_length=1, max_length=1200)


class _ForgetMemoryInput(BaseModel):
    memory_id: str


def _registered_tool(name, description, model, handler):
    async def execute(args, context):
        try:
            validated = model(**args)
        except Exception as exc:
            return {
                "success": False,
                "message": f"记忆工具参数无效：{exc}",
                "not_submitted": True,
                "parameter_error": True,
            }
        try:
            return await handler(validated, context)
        except Exception as exc:
            return {"success": False, "message": f"记忆工具执行失败：{type(exc).__name__}"}

    tool_registry.register(
        ToolDefinition(
            name=name,
            description=description,
            parameters=model.model_json_schema(),
            handler=execute,
            category="memory",
        )
    )


_tools_registered = False


def register_memory_tools():
    global _tools_registered
    if _tools_registered:
        return
    _registered_tool(
        "remember_long_term_memory",
        "用户明确要求记住，或当前参与交流中出现值得长期保留的稳定偏好、明确长期事实或已有记忆变化时调用。不得保存游戏身份、推理猜测、临时情绪和角色扮演。",
        _RememberInput,
        lambda args, context: remember_memory(
            args.content,
            args.kind,
            args.subject_user_id,
            context,
        ),
    )
    _registered_tool(
        "search_long_term_memory",
        "按当前群或私聊权限查询相关长期记忆。查询历史本身不强制写入记忆。",
        _SearchMemoryInput,
        lambda args, context: search_memories(args.query, args.limit, context),
    )
    _registered_tool(
        "update_long_term_memory",
        "用户要求纠正某条长期记忆时调用。只能修改当前群或当前私聊可见的记忆。",
        _UpdateMemoryInput,
        lambda args, context: update_memory(args.memory_id, args.content, context),
    )
    _registered_tool(
        "forget_long_term_memory",
        "用户明确要求忘记某条长期记忆时调用。只能删除当前群或当前私聊可见的记忆。",
        _ForgetMemoryInput,
        lambda args, context: forget_memory(args.memory_id, context),
    )
    _tools_registered = True


__all__ = [
    "HISTORY_RESULT_TOKEN_LIMIT",
    "HISTORY_TURN_TOKEN_LIMIT",
    "MemoryDatabase",
    "build_memory_context",
    "forget_memory",
    "get_memory_db",
    "get_memory_store",
    "inject_memory_messages",
    "maybe_update_summary",
    "record_participation",
    "register_memory_tools",
    "remember_memory",
    "search_memories",
    "update_memory",
]
