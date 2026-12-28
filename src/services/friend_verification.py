"""好友申请密码签发与账号级自动核验。"""

import hashlib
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

from src.support.core import ToolDefinition, tool_registry
from src.support.tool_delivery import record_delivery


PASSWORD_TTL_SECONDS = 10 * 60
PASSWORD_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PASSWORD_PATTERN = re.compile(r"(?<![A-Z0-9])([A-Z0-9]{8})(?![A-Z0-9])")
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_SALT_BYTES = 16
FRIEND_VERIFICATION_TOOL_DESCRIPTION = (
    "用户询问如何添加雪豹好友时调用。程序会绑定当前机器人、当前 QQ 和来源群，"
    "生成或沿用 10 分钟好友验证密码（验证码）并只通过私聊发送给本人。"
    "工具结果不含密码，不要自行编造密码，也不要要求用户在群里公开密码。"
)


def _normalize_password(password):
    return str(password or "").strip().upper()


def _hash_password(password):
    normalized = _normalize_password(password)
    salt = secrets.token_bytes(SCRYPT_SALT_BYTES)
    digest = hashlib.scrypt(
        normalized.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return (
        f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}"
        f"${salt.hex()}${digest.hex()}"
    )


def _parse_password_hash(value):
    parts = str(value or "").split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return None
    try:
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = bytes.fromhex(parts[4])
        digest = bytes.fromhex(parts[5])
    except (TypeError, ValueError):
        return None
    if (n, r, p, len(salt), len(digest)) != (
        SCRYPT_N, SCRYPT_R, SCRYPT_P, SCRYPT_SALT_BYTES, SCRYPT_DKLEN,
    ):
        return None
    return salt, digest


def _is_password_hash(value):
    return _parse_password_hash(value) is not None


def _verify_password_hash(stored, candidate):
    parsed = _parse_password_hash(stored)
    normalized = _normalize_password(candidate)
    if parsed is None or not normalized:
        return False
    salt, expected = parsed
    actual = hashlib.scrypt(
        normalized.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return secrets.compare_digest(actual, expected)


class FriendVerificationStore:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = Path(db_path or Path("data") / "friend_verification" / "passwords.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA secure_delete = ON")
        self.lock = threading.RLock()
        self._issued_passwords = {}
        self._ensure_schema()

    @staticmethod
    def _create_password_table(conn):
        conn.execute(
            """
            CREATE TABLE friend_passwords (
                bot_id TEXT NOT NULL,
                requester_id INTEGER NOT NULL,
                source_group_id INTEGER NOT NULL,
                password_hash TEXT NOT NULL,
                expires_at REAL NOT NULL,
                used_at REAL,
                created_at REAL NOT NULL,
                PRIMARY KEY (bot_id, requester_id)
            )
            """
        )

    def _ensure_schema(self):
        self.conn.commit()
        columns = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(friend_passwords)").fetchall()
        }
        if not columns:
            with self.conn:
                self._create_password_table(self.conn)
        elif "password" in columns or "password_hash" not in columns:
            self._migrate_plaintext_passwords()
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS friend_request_events (
                    event_key TEXT PRIMARY KEY,
                    bot_id TEXT NOT NULL,
                    requester_id INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('approved')),
                    created_at REAL NOT NULL
                );
                """
            )

    def _migrate_plaintext_passwords(self):
        self.conn.commit()
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            rows = [
                dict(row)
                for row in self.conn.execute("SELECT * FROM friend_passwords").fetchall()
            ]
            self.conn.execute(
                "ALTER TABLE friend_passwords RENAME TO friend_passwords_legacy"
            )
            self._create_password_table(self.conn)
            for row in rows:
                stored_hash = row.get("password_hash")
                plaintext = row.get("password")
                if _is_password_hash(stored_hash):
                    password_hash = stored_hash
                elif plaintext is not None:
                    password_hash = _hash_password(plaintext)
                elif stored_hash is not None:
                    password_hash = _hash_password(stored_hash)
                else:
                    continue
                self.conn.execute(
                    """INSERT INTO friend_passwords (
                        bot_id, requester_id, source_group_id, password_hash,
                        expires_at, used_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (
                        row["bot_id"],
                        row["requester_id"],
                        row["source_group_id"],
                        password_hash,
                        row["expires_at"],
                        row.get("used_at"),
                        row["created_at"],
                    ),
                )
            self.conn.execute("DROP TABLE friend_passwords_legacy")
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise
        # Rebuild the page file and truncate WAL so legacy plaintext does not remain.
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        self.conn.execute("VACUUM")
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    @staticmethod
    def _password_message(bot_id, password):
        return (
            f"请添加雪豹（QQ {bot_id}），验证消息填写：{password}。\n"
            "10 分钟内有效，仅限当前 QQ，且申请时仍需在来源群。"
        )

    async def _deliver_private_password(self, bot, requester_id, source_group_id, password):
        message = self._password_message(bot.self_id, password)
        try:
            receipt = await bot.send_private_msg(
                user_id=int(requester_id),
                group_id=int(source_group_id),
                message=message,
            )
        except Exception:
            return False
        record_delivery(receipt, message="好友验证码已私聊发送。")
        return True

    async def issue(self, bot, *, requester_id, source_group_id):
        bot_id = str(bot.self_id)
        requester_id = int(requester_id)
        source_group_id = int(source_group_id)
        now = time.time()
        try:
            friends = await bot.get_friend_list()
            if any(int(item.get("user_id") or 0) == requester_id for item in friends):
                return {"success": True, "message": "你已经是雪豹的好友，无需重复申请。", "already_friend": True}
        except Exception:
            return {"success": False, "message": "暂时无法确认好友状态，请稍后再试。"}

        try:
            member_info = await bot.get_group_member_info(
                group_id=source_group_id,
                user_id=requester_id,
                no_cache=True,
            )
        except Exception:
            return {"success": False, "message": "暂时无法确认你是否仍在来源群，请稍后再试。"}
        if (
            not member_info
            or int((member_info or {}).get("user_id") or 0) != requester_id
        ):
            return {"success": False, "message": "你当前不在来源群，无法生成好友申请密码。"}

        cache_key = (bot_id, requester_id)
        password = None
        expires_at = None
        with self.lock, self.conn:
            row = self.conn.execute(
                """SELECT source_group_id, password_hash, expires_at, used_at
                FROM friend_passwords
                WHERE bot_id = ? AND requester_id = ?""",
                (bot_id, requester_id),
            ).fetchone()
            if (
                row
                and int(row["source_group_id"]) == source_group_id
                and not row["used_at"]
                and float(row["expires_at"]) > now
            ):
                cached = self._issued_passwords.get(cache_key)
                if (
                    cached
                    and cached[1] == float(row["expires_at"])
                    and secrets.compare_digest(cached[2], str(row["password_hash"]))
                ):
                    password, expires_at = cached[0], float(row["expires_at"])
                else:
                    password = "".join(
                        secrets.choice(PASSWORD_ALPHABET) for _ in range(8)
                    )
                    expires_at = now + PASSWORD_TTL_SECONDS
                    password_hash = _hash_password(password)
                    self.conn.execute(
                        """UPDATE friend_passwords
                        SET password_hash = ?, expires_at = ?, used_at = NULL, created_at = ?
                        WHERE bot_id = ? AND requester_id = ?""",
                        (password_hash, expires_at, now, bot_id, requester_id),
                    )
                    self._issued_passwords[cache_key] = (
                        password,
                        expires_at,
                        password_hash,
                    )
            else:
                password = "".join(
                    secrets.choice(PASSWORD_ALPHABET) for _ in range(8)
                )
                expires_at = now + PASSWORD_TTL_SECONDS
                password_hash = _hash_password(password)
                self.conn.execute(
                    """INSERT INTO friend_passwords (
                        bot_id, requester_id, source_group_id, password_hash,
                        expires_at, used_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?)
                    ON CONFLICT(bot_id, requester_id) DO UPDATE SET
                        source_group_id = excluded.source_group_id,
                        password_hash = excluded.password_hash,
                        expires_at = excluded.expires_at,
                        used_at = NULL,
                        created_at = excluded.created_at""",
                    (
                        bot_id,
                        requester_id,
                        source_group_id,
                        password_hash,
                        expires_at,
                        now,
                    ),
                )
                self._issued_passwords[cache_key] = (
                    password,
                    expires_at,
                    password_hash,
                )
        if not await self._deliver_private_password(
            bot,
            requester_id,
            source_group_id,
            password,
        ):
            return {
                "success": False,
                "message": "暂时无法私聊发送好友验证码，请确认可接收雪豹私聊后重试。",
            }
        return {
            "success": True,
            "delivered": True,
            "message": "好友验证码已私聊发送给你，10 分钟内有效，仅限当前 QQ，且申请时仍需在来源群。",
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
                """SELECT source_group_id, password_hash, expires_at, used_at
                FROM friend_passwords
                WHERE bot_id = ? AND requester_id = ?""",
                (str(bot_id), int(requester_id)),
            ).fetchone()
            if (
                not row
                or row["used_at"]
                or float(row["expires_at"]) <= now
                or not _verify_password_hash(row["password_hash"], password)
            ):
                return None
            return int(row["source_group_id"])

    def consume_password(self, *, bot_id, requester_id, now=None):
        cache_key = (str(bot_id), int(requester_id))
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
            consumed = cursor.rowcount > 0
        if consumed:
            with self.lock:
                self._issued_passwords.pop(cache_key, None)
        return consumed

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
        bots = nonebot.get_bots()
        bot_id = str(context.get("self_id") or getattr(event, "self_id", "") or "")
        if bot_id:
            bot = bots.get(bot_id)
        elif bots:
            bot = next(iter(bots.values()))
        if bot is None and not bots:
            bot = nonebot.get_bot()
    if bot is None:
        return {"success": False, "message": "当前无法确认来源机器人，暂时不能发送好友验证码。"}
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
            description=FRIEND_VERIFICATION_TOOL_DESCRIPTION,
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
