"""好友申请密码签发与账号级自动核验。"""

import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Optional

import nonebot
from nonebot import on_request
from nonebot.adapters.onebot.v11 import Bot, FriendRequestEvent
from nonebot.internal.matcher import Matcher

from src.support.core import EmptyInput, ToolDefinition, ai_tool, tool_registry


PASSWORD_TTL_SECONDS = 10 * 60
PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PASSWORD_PATTERN = re.compile(r"(?<![A-Z0-9])([A-Z0-9]{8})(?![A-Z0-9])")


class FriendVerificationStore:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or Path("data") / "friend_verification" / "passwords.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.lock = threading.RLock()
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS friend_passwords (
                    bot_id TEXT NOT NULL,
                    requester_id INTEGER NOT NULL,
                    source_group_id INTEGER NOT NULL,
                    password TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    used_at REAL,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (bot_id, requester_id)
                );
                CREATE TABLE IF NOT EXISTS friend_request_events (
                    event_key TEXT PRIMARY KEY,
                    bot_id TEXT NOT NULL,
                    requester_id INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('approved')),
                    created_at REAL NOT NULL
                );
                """
            )

    @staticmethod
    def _password_message(bot_id, password):
        return (
            f"请添加雪豹（QQ {bot_id}），验证消息填写：{password}。\n"
            "10 分钟内有效，仅限当前 QQ，且申请时仍需在来源群。"
        )

    async def issue(self, bot, *, requester_id, source_group_id):
        bot_id = str(bot.self_id)
        now = time.time()
        try:
            friends = await bot.get_friend_list()
            if any(int(item.get("user_id") or 0) == int(requester_id) for item in friends):
                return {"success": True, "message": "你已经是雪豹的好友，无需重复申请。", "already_friend": True}
        except Exception:
            return {"success": False, "message": "暂时无法确认好友状态，请稍后再试。"}

        try:
            member_info = await bot.get_group_member_info(
                group_id=int(source_group_id),
                user_id=int(requester_id),
                no_cache=True,
            )
        except Exception:
            return {"success": False, "message": "暂时无法确认你是否仍在来源群，请稍后再试。"}
        if (
            not member_info
            or int((member_info or {}).get("user_id") or 0) != int(requester_id)
        ):
            return {"success": False, "message": "你当前不在来源群，无法生成好友申请密码。"}

        with self.lock:
            row = self.conn.execute(
                """SELECT source_group_id, password, expires_at, used_at
                FROM friend_passwords
                WHERE bot_id = ? AND requester_id = ?""",
                (bot_id, int(requester_id)),
            ).fetchone()
            if (
                row
                and int(row["source_group_id"]) == int(source_group_id)
                and not row["used_at"]
                and float(row["expires_at"]) > now
            ):
                return {
                    "success": True,
                    "message": self._password_message(bot_id, row["password"]),
                    "expires_at": float(row["expires_at"]),
                }

        password = "".join(secrets.choice(PASSWORD_ALPHABET) for _ in range(8))
        expires_at = now + PASSWORD_TTL_SECONDS
        with self.lock, self.conn:
            self.conn.execute(
                """INSERT INTO friend_passwords (
                    bot_id, requester_id, source_group_id, password,
                    expires_at, used_at, created_at
                ) VALUES (?, ?, ?, ?, ?, NULL, ?)
                ON CONFLICT(bot_id, requester_id) DO UPDATE SET
                    source_group_id = excluded.source_group_id,
                    password = excluded.password,
                    expires_at = excluded.expires_at,
                    used_at = NULL,
                    created_at = excluded.created_at""",
                (bot_id, int(requester_id), int(source_group_id), password, expires_at, now),
            )
        return {
            "success": True,
            "message": self._password_message(bot_id, password),
            "expires_at": expires_at,
        }

    def event_approved(self, event_key):
        row = self.conn.execute(
            "SELECT 1 FROM friend_request_events WHERE event_key = ?",
            (str(event_key),),
        ).fetchone()
        return row is not None

    def matching_password(self, *, bot_id, requester_id, password, now=None):
        now = float(now or time.time())
        with self.lock:
            row = self.conn.execute(
                """SELECT source_group_id, password, expires_at, used_at
                FROM friend_passwords
                WHERE bot_id = ? AND requester_id = ?""",
                (str(bot_id), int(requester_id)),
            ).fetchone()
            if (
                not row
                or row["used_at"]
                or float(row["expires_at"]) <= now
                or not secrets.compare_digest(str(row["password"]), str(password))
            ):
                return None
            return int(row["source_group_id"])

    def consume_password(self, *, bot_id, requester_id, now=None):
        with self.lock, self.conn:
            cursor = self.conn.execute(
                """UPDATE friend_passwords SET used_at = ?
                WHERE bot_id = ? AND requester_id = ?
                  AND used_at IS NULL AND expires_at > ?""",
                (
                    float(now or time.time()),
                    str(bot_id),
                    int(requester_id),
                    float(now or time.time()),
                ),
            )
            return cursor.rowcount > 0

    def mark_event_approved(self, *, event_key, bot_id, requester_id):
        with self.lock, self.conn:
            self.conn.execute(
                """INSERT OR IGNORE INTO friend_request_events (
                    event_key, bot_id, requester_id, status, created_at
                ) VALUES (?, ?, ?, 'approved', ?)""",
                (str(event_key), str(bot_id), int(requester_id), time.time()),
            )


_store = None
_registered = False


def get_friend_verification_store():
    global _store
    if _store is None:
        _store = FriendVerificationStore()
    return _store


@ai_tool(
    name="get_friend_verification_password",
    category="info",
    input_model=EmptyInput,
    desc=(
        "用户询问如何添加雪豹好友时调用。程序会绑定当前机器人、当前 QQ 和来源群，"
        "生成或返回仍有效的 10 分钟密码。不要自行编造密码。"
    ),
)
async def get_friend_verification_password(
    user_id: int,
    group_id: int,
    self_id: int = 0,
    _tool_context=None,
    **kwargs,
):
    context = _tool_context or {}
    bot = context.get("bot")
    event = context.get("event")
    if bot is None and event is not None:
        bot = getattr(event, "bot", None)
    if bot is None:
        bot = nonebot.get_bot()
    requester_id = int(getattr(event, "user_id", user_id))
    source_group_id = int(getattr(event, "group_id", group_id))
    return await get_friend_verification_store().issue(
        bot,
        requester_id=requester_id,
        source_group_id=source_group_id,
    )


async def handle_friend_request(bot: Bot, event: FriendRequestEvent, store=None):
    if not isinstance(event, FriendRequestEvent):
        return
    event_key = f"{event.self_id}:{event.flag}"
    store = store or get_friend_verification_store()
    if store.event_approved(event_key):
        return
    match = PASSWORD_PATTERN.search(str(event.comment or "").upper())
    if not match:
        return
    source_group_id = store.matching_password(
        bot_id=event.self_id,
        requester_id=event.user_id,
        password=match.group(1),
    )
    if source_group_id is None:
        return
    try:
        member_info = await bot.get_group_member_info(
            group_id=source_group_id,
            user_id=event.user_id,
            no_cache=True,
        )
    except Exception:
        return
    if not member_info or int((member_info or {}).get("user_id") or 0) != int(event.user_id):
        return
    try:
        await bot.set_friend_add_request(flag=event.flag, approve=True)
    except Exception:
        return
    if not store.consume_password(
        bot_id=event.self_id,
        requester_id=event.user_id,
    ):
        return
    store.mark_event_approved(
        event_key=event_key,
        bot_id=event.self_id,
        requester_id=event.user_id,
    )


def register_friend_verification():
    global _registered
    if _registered:
        return

    async def tool_handler(args, context):
        return await get_friend_verification_password(
            user_id=int(context.get("user_id") or 0),
            group_id=int(context.get("group_id") or 0),
            self_id=int(context.get("self_id") or 0),
            _tool_context=context,
        )

    tool_registry.register(
        ToolDefinition(
            name="get_friend_verification_password",
            description=get_friend_verification_password.__ai_tool__["desc"],
            parameters={
                "type": "object",
                "properties": {},
                "required": [],
            },
            handler=tool_handler,
            category="info",
        )
    )
    matcher = on_request(priority=4, block=False)

    @matcher.handle()
    async def _(bot: Bot, event: FriendRequestEvent):
        await handle_friend_request(bot, event)

    _registered = True


__all__ = [
    "FriendVerificationStore",
    "get_friend_verification_password",
    "handle_friend_request",
    "register_friend_verification",
]
