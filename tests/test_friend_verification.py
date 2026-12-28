import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

from nonebot.adapters.onebot.v11 import FriendRequestEvent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.friend_verification import (
    FriendVerificationStore,
    handle_friend_request,
)


class Bot:
    def __init__(self, *, friends=None, member_error=False, approve_error=False):
        self.self_id = "99"
        self.friends = friends or []
        self.member_error = member_error
        self.approve_error = approve_error
        self.member_checks = []
        self.approvals = []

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


def issue_password(store, bot, requester_id=7, group_id=123):
    return asyncio.run(store.issue(bot, requester_id=requester_id, source_group_id=group_id))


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
        password = issued["message"].split("验证消息填写：", 1)[1].split("。", 1)[0]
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
        issue_password(store, bot)
        asyncio.run(handle_friend_request(bot, request_event(comment="ABCD2345"), store))
        assert not bot.approvals

        issued = issue_password(store, bot)
        password = issued["message"].split("验证消息填写：", 1)[1].split("。", 1)[0]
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
        password = issued["message"].split("验证消息填写：", 1)[1].split("。", 1)[0]
        asyncio.run(handle_friend_request(bot, request_event(comment=password), store))
        row = store.conn.execute(
            "SELECT used_at FROM friend_passwords WHERE bot_id = '99' AND requester_id = 7"
        ).fetchone()
        assert row["used_at"] is None
    finally:
        store.conn.close()
