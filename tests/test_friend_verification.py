import asyncio
import json
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace

from nonebot.adapters.onebot.v11 import FriendRequestEvent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import src.services.friend_verification as friend_verification
from src.services.friend_verification import (
    FriendVerificationStore,
    handle_friend_request,
)


class Bot:
    def __init__(
        self,
        *,
        friends=None,
        member_error=False,
        approve_error=False,
        private_error=False,
    ):
        self.self_id = "99"
        self.friends = friends or []
        self.member_error = member_error
        self.approve_error = approve_error
        self.private_error = private_error
        self.member_checks = []
        self.approvals = []
        self.private_messages = []

    async def get_friend_list(self):
        return self.friends

    async def get_group_member_info(self, **kwargs):
        self.member_checks.append(kwargs)
        if self.member_error:
            raise RuntimeError("member unavailable")
        return {"user_id": kwargs["user_id"], "group_id": kwargs["group_id"]}

    async def set_friend_add_request(self, **kwargs):
        if self.approve_error:
            raise RuntimeError("platform unavailable")
        self.approvals.append(kwargs)
        return {"ok": True}

    async def send_private_msg(self, **kwargs):
        if self.private_error:
            raise RuntimeError("private unavailable")
        self.private_messages.append(kwargs)
        return {"message_id": len(self.private_messages)}


def issue_password(store, bot, requester_id=7, group_id=123):
    return asyncio.run(store.issue(bot, requester_id=requester_id, source_group_id=group_id))


def private_password(bot, index=-1):
    message = bot.private_messages[index]["message"]
    return message.split("验证消息填写：", 1)[1].split("。", 1)[0]


def wrong_code(code):
    return ("A" if code[0] != "A" else "B") + code[1:]


def request_event(user_id=7, comment="ABCD2345", flag="flag-1"):
    return FriendRequestEvent(
        time=0,
        self_id=99,
        post_type="request",
        request_type="friend",
        user_id=user_id,
        comment=comment,
        flag=flag,
    )


def test_password_is_reused_for_ten_minutes_and_bound_to_requester(tmp_path):
    store = FriendVerificationStore(tmp_path / "passwords.db")
    bot = Bot()
    try:
        first = issue_password(store, bot)
        second = issue_password(store, bot)
        assert first["success"] and second["success"]
        assert first["message"] == second["message"]
        assert first["expires_at"] == second["expires_at"]
        first_code = private_password(bot, 0)
        assert private_password(bot, 1) == first_code
        assert first_code not in json.dumps(first, ensure_ascii=False)
        row = store.conn.execute(
            "SELECT password_hash FROM friend_passwords WHERE bot_id = '99' AND requester_id = 7"
        ).fetchone()
        columns = {
            item["name"]
            for item in store.conn.execute("PRAGMA table_info(friend_passwords)").fetchall()
        }
        assert "password" not in columns
        assert row["password_hash"].startswith("scrypt$")
        assert first_code not in row["password_hash"]
        assert first_code.encode() not in store.db_path.read_bytes()
    finally:
        store.conn.close()


def test_existing_friend_does_not_receive_a_password(tmp_path):
    store = FriendVerificationStore(tmp_path / "passwords.db")
    bot = Bot(friends=[{"user_id": 7}])
    try:
        result = issue_password(store, bot)
        assert result["already_friend"]
        assert "无需重复申请" in result["message"]
        assert store.conn.execute("SELECT COUNT(*) FROM friend_passwords").fetchone()[0] == 0
    finally:
        store.conn.close()


def test_member_or_friend_lookup_failure_does_not_create_password(tmp_path):
    store = FriendVerificationStore(tmp_path / "passwords.db")
    bot = Bot(member_error=True)
    try:
        result = issue_password(store, bot)
        assert not result["success"]
        assert store.conn.execute("SELECT COUNT(*) FROM friend_passwords").fetchone()[0] == 0
    finally:
        store.conn.close()


def test_matching_request_is_approved_once_and_password_is_consumed(tmp_path):
    store = FriendVerificationStore(tmp_path / "passwords.db")
    bot = Bot()
    try:
        issued = issue_password(store, bot)
        password = private_password(bot)
        assert bot.private_messages[0]["user_id"] == 7
        assert bot.private_messages[0]["group_id"] == 123
        assert password not in json.dumps(issued, ensure_ascii=False)
        event = request_event(comment=f"好友申请 {password}")
        asyncio.run(handle_friend_request(bot, event, store))
        asyncio.run(handle_friend_request(bot, event, store))
        assert len(bot.approvals) == 1
        row = store.conn.execute(
            "SELECT used_at FROM friend_passwords WHERE bot_id = '99' AND requester_id = 7"
        ).fetchone()
        assert row["used_at"] is not None
        assert store.event_approved("99:flag-1")
    finally:
        store.conn.close()


def test_wrong_password_or_membership_failure_leaves_request_for_manual_review(tmp_path):
    store = FriendVerificationStore(tmp_path / "passwords.db")
    bot = Bot()
    try:
        issued = issue_password(store, bot)
        assert issued["success"]
        code = private_password(bot)
        asyncio.run(handle_friend_request(bot, request_event(comment=wrong_code(code)), store))
        assert not bot.approvals

        issue_password(store, bot)
        password = private_password(bot)
        bot.member_error = True
        asyncio.run(handle_friend_request(bot, request_event(comment=password, flag="flag-2"), store))
        assert not bot.approvals
        row = store.conn.execute(
            "SELECT used_at FROM friend_passwords WHERE bot_id = '99' AND requester_id = 7"
        ).fetchone()
        assert row["used_at"] is None
    finally:
        store.conn.close()


def test_platform_approval_failure_does_not_consume_password(tmp_path):
    store = FriendVerificationStore(tmp_path / "passwords.db")
    bot = Bot(approve_error=True)
    try:
        issued = issue_password(store, bot)
        assert issued["success"]
        password = private_password(bot)
        asyncio.run(handle_friend_request(bot, request_event(comment=password), store))
        row = store.conn.execute(
            "SELECT used_at FROM friend_passwords WHERE bot_id = '99' AND requester_id = 7"
        ).fetchone()
        assert row["used_at"] is None
    finally:
        store.conn.close()


def test_private_delivery_failure_does_not_expose_or_return_code(tmp_path):
    store = FriendVerificationStore(tmp_path / "passwords.db")
    bot = Bot(private_error=True)
    try:
        result = issue_password(store, bot)
        assert not result["success"]
        assert "私聊" in result["message"]
        assert not friend_verification.PASSWORD_PATTERN.search(
            json.dumps(result, ensure_ascii=False)
        )
        assert bot.private_messages == []
    finally:
        store.conn.close()


def test_legacy_plaintext_password_is_migrated_and_still_verifies(tmp_path):
    db_path = tmp_path / "passwords.db"
    conn = sqlite3.connect(db_path)
    now = time.time()
    conn.executescript(
        """
        CREATE TABLE friend_passwords (
            bot_id TEXT NOT NULL,
            requester_id INTEGER NOT NULL,
            source_group_id INTEGER NOT NULL,
            password TEXT NOT NULL,
            expires_at REAL NOT NULL,
            used_at REAL,
            created_at REAL NOT NULL,
            PRIMARY KEY (bot_id, requester_id)
        );
        """
    )
    conn.execute(
        """INSERT INTO friend_passwords (
            bot_id, requester_id, source_group_id, password,
            expires_at, used_at, created_at
        ) VALUES (?, ?, ?, ?, ?, NULL, ?)""",
        ("99", 7, 123, "ABCD2345", now + 600, now),
    )
    conn.commit()
    conn.close()

    store = FriendVerificationStore(db_path)
    bot = Bot()
    try:
        columns = {
            item["name"]
            for item in store.conn.execute("PRAGMA table_info(friend_passwords)").fetchall()
        }
        assert "password" not in columns
        assert "password_hash" in columns
        row = store.conn.execute(
            "SELECT password_hash FROM friend_passwords WHERE bot_id = '99' AND requester_id = 7"
        ).fetchone()
        assert row["password_hash"].startswith("scrypt$")
        assert "ABCD2345" not in row["password_hash"]
        for suffix in ("", "-wal", "-shm"):
            path = Path(f"{db_path}{suffix}")
            if path.exists():
                assert b"ABCD2345" not in path.read_bytes()
        assert store.matching_password(
            bot_id="99", requester_id=7, password="ABCD2345", now=now + 1,
        ) == 123
        asyncio.run(handle_friend_request(bot, request_event(comment="ABCD2345"), store))
        assert len(bot.approvals) == 1
    finally:
        store.conn.close()


def test_tool_result_history_and_summary_never_contain_verification_code(
    tmp_path,
    monkeypatch,
):
    from src.services._memory import runtime as memory_runtime
    from src.services._memory.sqlite_store import SQLiteLangGraphStore

    store = FriendVerificationStore(tmp_path / "friend_passwords.db")
    memory_db = memory_runtime.MemoryDatabase(tmp_path / "memory.db")
    memory_store = SQLiteLangGraphStore(tmp_path / "memory_store.db")
    monkeypatch.setattr(friend_verification, "_store", store)
    monkeypatch.setattr(memory_runtime, "_memory_db", memory_db)
    monkeypatch.setattr(memory_runtime, "_memory_store", memory_store)
    bot = Bot()
    event = SimpleNamespace(user_id=7, group_id=123, self_id=99, bot=bot)
    try:
        friend_verification.register_friend_verification()
        tool = friend_verification.tool_registry.get_tool(
            "get_friend_verification_password"
        )
        result = asyncio.run(tool.handler(
            {},
            {"bot": bot, "event": event, "user_id": 7, "group_id": 123, "self_id": 99},
        ))
        assert result["success"]
        code = private_password(bot)
        assert code not in json.dumps(result, ensure_ascii=False)
        assert "私聊" in result["message"]

        assistant = SimpleNamespace(
            server_type="group",
            server_id=123,
            _runtime_bot_self_id="99",
        )
        memory_runtime.record_participation(
            assistant,
            text="怎么加你好友",
            reply=result["message"],
            message_id=1,
            user_id=7,
        )
        memory_runtime.record_participation(
            assistant,
            text=f"好友验证码是{code}",
            reply=f"验证消息填写：{code}",
            message_id=2,
            user_id=7,
        )
        memory_db.append_turn(
            "99",
            "private",
            "7",
            "assistant",
            f"好友验证码：{code}",
            message_id=3,
        )
        summary_inputs = memory_db.get_summary_inputs("99", "group", "123")
        turns = memory_db.recent_turns("99", "private", "7")
        serialized = json.dumps([summary_inputs, turns], ensure_ascii=False)
        assert code not in serialized
        assert "[已脱敏]" in serialized

        remembered = asyncio.run(memory_runtime.remember_memory(
            f"好友验证码：{code}",
            "fact",
            7,
            {"self_id": 99, "group_id": 123, "user_id": 7},
        ))
        assert not remembered["success"]
        assert "敏感凭据" in remembered["message"]
        assert not memory_runtime.get_memory_store().search(
            memory_runtime.memory_namespace("99", "group", "123"),
            query="",
            limit=10,
        )
    finally:
        store.conn.close()
        memory_db.close()
        memory_store.close()
