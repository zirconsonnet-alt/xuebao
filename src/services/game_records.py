"""游戏结束后的短期程序结算记录。"""

import json
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import threading
import uuid

from pydantic import BaseModel, Field

from src.support.core import ToolDefinition, tool_registry
from src.support.timezone import BOT_TIMEZONE


RECORD_RETENTION_SECONDS = 24 * 60 * 60
RECORD_DB_PATH = Path("data") / "ai_game_records" / "records.db"


class _GameRecordStore:
    def __init__(self, path=None):
        self.path = Path(path or RECORD_DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.lock = threading.RLock()
        with self.conn:
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS game_settlements (
                    record_id TEXT PRIMARY KEY,
                    bot_id TEXT NOT NULL,
                    group_id TEXT NOT NULL,
                    game TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    payload_json TEXT NOT NULL
                )
                """
            )
            self.conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_game_settlements_scope
                ON game_settlements(bot_id, group_id, created_at DESC)
                """
            )

    def save(self, *, record_id, bot_id, group_id, game, payload, now=None):
        created = float(now if now is not None else datetime.now(timezone.utc).timestamp())
        expires = created + RECORD_RETENTION_SECONDS
        with self.lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO game_settlements (
                    record_id, bot_id, group_id, game, created_at, expires_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(record_id) DO UPDATE SET
                    payload_json=excluded.payload_json,
                    created_at=excluded.created_at,
                    expires_at=excluded.expires_at
                """,
                (
                    str(record_id),
                    str(bot_id),
                    str(group_id),
                    str(game),
                    created,
                    expires,
                    json.dumps(payload, ensure_ascii=False),
                ),
            )
        return str(record_id)

    def list(self, *, bot_id, group_id, game="", limit=5, now=None):
        current = float(now if now is not None else datetime.now(timezone.utc).timestamp())
        with self.lock, self.conn:
            self.conn.execute("DELETE FROM game_settlements WHERE expires_at <= ?", (current,))
            params = [str(bot_id), str(group_id), current]
            sql = (
                "SELECT * FROM game_settlements "
                "WHERE bot_id=? AND group_id=? AND expires_at>?"
            )
            if game:
                sql += " AND game=?"
                params.append(str(game))
            sql += " ORDER BY created_at DESC LIMIT ?"
            params.append(max(1, min(20, int(limit or 5))))
            rows = self.conn.execute(sql, params).fetchall()
        result = []
        for row in rows:
            try:
                payload = json.loads(row["payload_json"])
            except Exception:
                payload = {}
            created = datetime.fromtimestamp(float(row["created_at"]), BOT_TIMEZONE)
            result.append({
                "record_id": row["record_id"],
                "game": row["game"],
                "created_at": created.isoformat(),
                "retention_seconds": RECORD_RETENTION_SECONDS,
                **payload,
            })
        return result

    def close(self):
        self.conn.close()


_store = None
_store_lock = threading.RLock()


def get_game_record_store():
    global _store
    with _store_lock:
        if _store is None:
            _store = _GameRecordStore()
        return _store


def save_game_settlement(
    *,
    bot_id,
    group_id,
    game,
    participants,
    result,
    key_events=None,
    details=None,
    record_id="",
    now=None,
):
    identifier = str(record_id or f"{game}:{group_id}:{uuid.uuid4().hex}")
    payload = {
        "participants": list(participants or []),
        "result": result,
        "key_events": list(key_events or []),
        "details": dict(details or {}),
    }
    get_game_record_store().save(
        record_id=identifier,
        bot_id=bot_id,
        group_id=group_id,
        game=game,
        payload=payload,
        now=now,
    )
    return identifier


def list_game_settlements(*, bot_id, group_id, game="", limit=5, now=None):
    return get_game_record_store().list(
        bot_id=bot_id,
        group_id=group_id,
        game=game,
        limit=limit,
        now=now,
    )


def peek_game_settlements(*, bot_id, group_id, limit=3, now=None, path=None):
    """只读返回最近游戏记录的目录信息，不读取正文/结算/回放，不创建数据库。"""
    target = Path(path or RECORD_DB_PATH)
    if not target.is_file():
        return []
    current = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    try:
        connection = sqlite3.connect(f"file:{target.resolve().as_posix()}?mode=ro", uri=True, timeout=1)
    except sqlite3.Error:
        return []
    try:
        rows = connection.execute(
            "SELECT record_id, game, created_at FROM game_settlements "
            "WHERE bot_id=? AND group_id=? AND expires_at>? ORDER BY created_at DESC LIMIT ?",
            (str(bot_id), str(group_id), current, max(1, min(10, int(limit or 3)))),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        connection.close()
    return [
        {
            "record_id": str(row[0]),
            "game": str(row[1]),
            "created_at": datetime.fromtimestamp(float(row[2]), BOT_TIMEZONE).isoformat(),
        }
        for row in rows
    ]


def _compact_game_record(record):
    participants = []
    for item in (record.get("participants") or [])[:12]:
        if not isinstance(item, dict):
            continue
        participants.append({
            key: item.get(key)
            for key in ("seat", "name", "role", "camp", "dead", "winner")
            if item.get(key) not in (None, "")
        })
    details = record.get("details") or {}
    return {
        "record_id": record.get("record_id"),
        "game": record.get("game"),
        "created_at": record.get("created_at"),
        "mode": details.get("mode"),
        "player_count": details.get("players"),
        "result": record.get("result") or {},
        "participants": participants,
        "key_events": list(record.get("key_events") or [])[-8:],
    }


def build_recent_game_context(*, bot_id, group_id, limit=1, now=None):
    records = list_game_settlements(
        bot_id=bot_id,
        group_id=group_id,
        limit=max(1, min(3, int(limit or 1))),
        now=now,
    )
    return [_compact_game_record(record) for record in records]


def peek_recent_game_context(*, bot_id, group_id, limit=1, now=None, path=None):
    """只读返回当前群保留期内的紧凑结算事实，不创建存储或修改数据。"""
    target = Path(path or RECORD_DB_PATH)
    if not target.is_file():
        return []
    current = float(now if now is not None else datetime.now(timezone.utc).timestamp())
    try:
        connection = sqlite3.connect(
            f"file:{target.resolve().as_posix()}?mode=ro",
            uri=True,
            timeout=1,
        )
    except sqlite3.Error:
        return []
    try:
        rows = connection.execute(
            "SELECT record_id, game, created_at, payload_json FROM game_settlements "
            "WHERE bot_id=? AND group_id=? AND expires_at>? "
            "ORDER BY created_at DESC LIMIT ?",
            (
                str(bot_id),
                str(group_id),
                current,
                max(1, min(3, int(limit or 1))),
            ),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        connection.close()
    records = []
    for row in rows:
        try:
            payload = json.loads(row[3])
        except Exception:
            payload = {}
        record = {
            "record_id": str(row[0]),
            "game": str(row[1]),
            "created_at": datetime.fromtimestamp(
                float(row[2]), BOT_TIMEZONE,
            ).isoformat(),
            **payload,
        }
        records.append(_compact_game_record(record))
    return records


class _SettlementInput(BaseModel):
    game: str = ""
    limit: int = Field(default=3, ge=1, le=10)


_registered = False


def register_game_record_tools():
    global _registered
    if _registered:
        return

    async def execute(args, context):
        try:
            value = _SettlementInput(**args)
            group_id = int(context.get("group_id") or 0)
            if not group_id:
                return {"success": False, "message": "游戏结算记录只能在对应群内按需读取。"}
            records = list_game_settlements(
                bot_id=str(context.get("self_id") or "default"),
                group_id=group_id,
                game=value.game.strip(),
                limit=value.limit,
            )
            return {
                "success": True,
                "message": "已读取近期游戏结算记录。" if records else "当前群没有保留期内的游戏结算记录。",
                "data": {
                    "records": records,
                    "retention_hours": RECORD_RETENTION_SECONDS // 3600,
                },
            }
        except Exception as exc:
            return {
                "success": False,
                "message": f"游戏结算记录读取失败：{type(exc).__name__}",
            }

    tool_registry.register(
        ToolDefinition(
            name="get_game_settlement_record",
            description=(
                "在相关交流中按需读取当前群最近 24 小时的程序生成游戏结算记录。"
                "记录来自真实游戏状态，不自动常驻聊天上下文。"
            ),
            parameters=_SettlementInput.model_json_schema(),
            handler=execute,
            category="game_history",
        )
    )
    _registered = True


__all__ = [
    "RECORD_RETENTION_SECONDS",
    "build_recent_game_context",
    "get_game_record_store",
    "list_game_settlements",
    "peek_recent_game_context",
    "peek_game_settlements",
    "register_game_record_tools",
    "save_game_settlement",
]
