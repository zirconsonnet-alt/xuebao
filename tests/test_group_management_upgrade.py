import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nonebot.adapters.onebot.v11 import Message

import src.services.join_review as join_review_module
from src.services.join_review import (
    _run_join_review_vote,
    should_handle_join_review_reply,
    start_join_review_vote,
)
from src.services.member_legacy import (
    claim_member_legacy,
    notify_member_legacy,
)
from src.support.db import GroupDatabase


def test_member_legacy_is_escrowed_then_claimed_once(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        db.insert_ledger(
            user_id=7,
            currency="points",
            delta=80,
            reason="test",
            idempotency_key="seed:legacy",
        )
        legacy = db.create_member_legacy(
            user_id=7,
            display_name="甲",
            event_key="leave-1",
        )

        assert legacy["points"] == 80
        assert db.get_balance(user_id=7, currency="points") == 0
        assert db.has_pending_member_legacy()
        assert db.create_member_legacy(
            user_id=7,
            display_name="甲",
            event_key="leave-1",
        ) is None

        claimed = db.claim_member_legacy(claimant_id=8)
        assert claimed["points"] == 80
        assert claimed["display_name"] == "甲"
        assert db.get_balance(user_id=8, currency="points") == 80
        assert not db.has_pending_member_legacy()
        assert db.claim_member_legacy(claimant_id=9) is None
    finally:
        db.conn.close()


def test_join_review_notification_expires_after_24_hours(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        review = db.create_join_review_request(
            requester_id=7,
            request_flag="join-flag",
            sub_type="add",
            display_name="甲",
            comment="北京",
            ttl_seconds=24 * 60 * 60,
            now=1000,
        )
        db.attach_join_review_notification(review["request_id"], 55)
        assert db.get_join_review_by_notification(55)["status"] == "pending"

        expired = db.claim_join_review_for_vote(
            notification_message_id=55,
            vote_duration_seconds=300,
            now=1000 + 24 * 60 * 60 + 1,
        )
        assert expired["status"] == "expired"
        assert db.claim_join_review_for_vote(
            notification_message_id=55,
            vote_duration_seconds=300,
            now=1000 + 10,
        ) is None
    finally:
        db.conn.close()


def test_join_review_vote_start_is_atomic(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        review = db.create_join_review_request(
            requester_id=7,
            request_flag="join-flag-2",
            sub_type="add",
            display_name="甲",
            comment="北京",
            now=1000,
        )
        db.attach_join_review_notification(review["request_id"], 56)

        first = db.claim_join_review_for_vote(
            notification_message_id=56,
            vote_duration_seconds=300,
            now=1001,
        )
        second = db.claim_join_review_for_vote(
            notification_message_id=56,
            vote_duration_seconds=300,
            now=1002,
        )

        assert first["status"] == "voting"
        assert second is None
    finally:
        db.conn.close()


def test_join_review_start_claims_group_vote_before_async_task(
    tmp_path,
    monkeypatch,
):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    review = db.create_join_review_request(
        requester_id=7,
        request_flag="join-start-flag",
        sub_type="add",
        display_name="甲",
        comment="北京",
    )
    db.attach_join_review_notification(review["request_id"], 66)
    group = _JoinVoteGroup(db)
    manager = SimpleNamespace(get_group=lambda *args, **kwargs: group)
    event = SimpleNamespace(
        group_id=123,
        self_id=99,
        user_id=9,
        reply=SimpleNamespace(message_id=66),
    )
    scheduled = []

    def schedule(coroutine):
        coroutine.close()
        scheduled.append(True)
        return SimpleNamespace()

    monkeypatch.setattr(
        join_review_module.asyncio,
        "create_task",
        schedule,
    )
    try:
        asyncio.run(
            start_join_review_vote(
                SimpleNamespace(),
                manager,
                event,
            )
        )
        assert scheduled == [True]
        assert group.is_voting is True
        assert db.get_join_review_by_notification(66)["status"] == "voting"

        asyncio.run(
            start_join_review_vote(
                SimpleNamespace(),
                manager,
                event,
            )
        )
        assert scheduled == [True]
        assert any("已有投票" in message for message in group.sent)
    finally:
        db.conn.close()


def test_join_review_reply_requires_live_referenced_notification(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    review = db.create_join_review_request(
        requester_id=7,
        request_flag="join-reply-flag",
        sub_type="add",
        display_name="甲",
        comment="北京",
    )
    db.attach_join_review_notification(review["request_id"], 55)
    group = SimpleNamespace(db=db)
    manager = SimpleNamespace(get_group=lambda *args, **kwargs: group)

    def event(*, text="处理入群", message_id=55):
        return SimpleNamespace(
            group_id=123,
            self_id=99,
            reply=(
                SimpleNamespace(message_id=message_id)
                if message_id
                else None
            ),
            get_message=lambda: Message(text),
        )

    try:
        assert should_handle_join_review_reply(manager, event())
        assert not should_handle_join_review_reply(
            manager,
            event(message_id=0),
        )
        assert not should_handle_join_review_reply(
            manager,
            event(text="开始处理"),
        )

        db.claim_join_review_for_vote(
            notification_message_id=55,
            vote_duration_seconds=300,
        )
        assert not should_handle_join_review_reply(manager, event())
    finally:
        db.conn.close()


def test_member_leave_notice_and_first_claim_are_sent_to_group(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    sent = []

    async def send_msg(message):
        sent.append(str(message))
        return {"message_id": len(sent)}

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        db=db,
        send_msg=send_msg,
    )
    manager = SimpleNamespace(get_group=lambda *args, **kwargs: group)
    bot = SimpleNamespace()
    try:
        db.insert_ledger(
            user_id=7,
            currency="points",
            delta=20,
            reason="test",
            idempotency_key="seed:notice",
        )
        leave_event = SimpleNamespace(
            group_id=123,
            user_id=7,
            self_id=99,
            time=100,
            sub_type="leave",
        )
        asyncio.run(notify_member_legacy(bot, manager, leave_event))
        assert "QQ 7离开了群聊" in sent[-1]
        assert "20 分" in sent[-1]

        claim_event = SimpleNamespace(
            group_id=123,
            user_id=8,
            self_id=99,
            sender=SimpleNamespace(card="乙", nickname="乙"),
            get_message=lambda: Message("扣1"),
        )
        asyncio.run(claim_member_legacy(manager, claim_event))
        assert "乙 成功扣1" in sent[-1]
        assert db.get_balance(user_id=8, currency="points") == 20
    finally:
        db.conn.close()


def test_member_leave_zero_points_is_announced_once(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    sent = []

    async def send_msg(message):
        sent.append(str(message))
        return {"message_id": len(sent)}

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        db=db,
        send_msg=send_msg,
    )
    manager = SimpleNamespace(get_group=lambda *args, **kwargs: group)
    event = SimpleNamespace(
        group_id=123,
        user_id=7,
        self_id=99,
        time=100,
        sub_type="leave",
    )
    try:
        asyncio.run(notify_member_legacy(SimpleNamespace(), manager, event))
        asyncio.run(notify_member_legacy(SimpleNamespace(), manager, event))

        assert len(sent) == 1
        assert "0 分" in sent[0]
    finally:
        db.conn.close()


class _VoteRepository:
    def reserve_vote_record(self, **_kwargs):
        return True


class _JoinVoteMetadata:
    def __init__(self, *, start_result=True):
        self.vote_repo = _VoteRepository()
        self.start_result = start_result
        self.finished = []

    def start_vote_session(self, **_kwargs):
        return self.start_result

    def finish_vote_session(self, **kwargs):
        self.finished.append(kwargs)


class _JoinVoteMatcher:
    def __init__(self):
        self.handler = None
        self.destroyed = False

    def append_handler(self, handler):
        self.handler = handler

    def destroy(self):
        self.destroyed = True


class _JoinVoteGroup:
    def __init__(self, db):
        self.group_id = 123
        self.db = db
        self.sent = []
        self._is_voting = False

    async def send_msg(self, message):
        self.sent.append(str(message))
        return {"message_id": len(self.sent)}

    @property
    def is_voting(self):
        return self._is_voting

    def set_voting(self, value):
        self._is_voting = bool(value)


class _JoinVoteBot:
    def __init__(self, *, error=None):
        self.error = error
        self.approvals = []

    async def set_group_add_request(self, **kwargs):
        if self.error:
            raise self.error
        self.approvals.append(kwargs)


def _run_join_vote_case(
    tmp_path,
    monkeypatch,
    *,
    votes,
    start_result=True,
    platform_error=None,
):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    review = db.create_join_review_request(
        requester_id=7,
        request_flag="join-vote-flag",
        sub_type="add",
        display_name="甲",
        comment="北京",
    )
    db.attach_join_review_notification(review["request_id"], 77)
    review = db.get_join_review_by_notification(77)

    group = _JoinVoteGroup(db)
    group.set_voting(True)
    metadata = _JoinVoteMetadata(start_result=start_result)
    matcher = _JoinVoteMatcher()
    bot = _JoinVoteBot(error=platform_error)

    def build_handler(vote_manager, _group):
        async def handle_vote(event):
            choice = int(event.get_message().extract_plain_text())
            vote_manager.vote(event.user_id, choice)

        return handle_vote

    async def cast_votes(_condition, _timeout):
        for index, choice in enumerate(votes, 1):
            event = SimpleNamespace(
                user_id=1000 + index,
                get_message=lambda value=choice: Message(str(value)),
            )
            await matcher.handler(event)

    monkeypatch.setattr(
        join_review_module,
        "build_vote_metadata_facade",
        lambda _group: metadata,
    )
    monkeypatch.setattr(
        join_review_module,
        "on_alconna",
        lambda _command: matcher,
    )
    monkeypatch.setattr(
        join_review_module,
        "build_vote_handler",
        build_handler,
    )
    monkeypatch.setattr(
        join_review_module,
        "wait_for_condition",
        cast_votes,
    )

    asyncio.run(
        _run_join_review_vote(
            bot,
            group,
            review,
            initiator_id=9,
        )
    )
    return db, group, metadata, matcher, bot


def test_join_review_vote_approves_with_five_agree_votes(
    tmp_path,
    monkeypatch,
):
    db, group, metadata, matcher, bot = _run_join_vote_case(
        tmp_path,
        monkeypatch,
        votes=[1, 1, 1, 1, 1],
    )
    try:
        assert db.get_join_review_by_notification(77)["status"] == "approved"
        assert bot.approvals == [
            {"flag": "join-vote-flag", "sub_type": "add", "approve": True}
        ]
        assert group.is_voting is False
        assert matcher.destroyed is True
        assert len(metadata.finished) == 1
    finally:
        db.conn.close()


def test_join_review_vote_rejects_without_five_voters(
    tmp_path,
    monkeypatch,
):
    db, group, _metadata, _matcher, bot = _run_join_vote_case(
        tmp_path,
        monkeypatch,
        votes=[1, 1, 1, 1],
    )
    try:
        assert db.get_join_review_by_notification(77)["status"] == "rejected"
        assert bot.approvals == []
        assert any("未通过" in message for message in group.sent)
    finally:
        db.conn.close()


def test_join_review_vote_rejects_tie(
    tmp_path,
    monkeypatch,
):
    db, _group, _metadata, _matcher, bot = _run_join_vote_case(
        tmp_path,
        monkeypatch,
        votes=[1, 1, 2, 2, 2],
    )
    try:
        assert db.get_join_review_by_notification(77)["status"] == "rejected"
        assert bot.approvals == []
    finally:
        db.conn.close()


def test_join_review_platform_failure_is_not_marked_approved(
    tmp_path,
    monkeypatch,
):
    db, group, _metadata, _matcher, _bot = _run_join_vote_case(
        tmp_path,
        monkeypatch,
        votes=[1, 1, 1, 1, 1],
        platform_error=RuntimeError("secret platform error"),
    )
    try:
        assert db.get_join_review_by_notification(77)["status"] == "rejected"
        assert any("平台审批失败" in message for message in group.sent)
        assert all("secret platform error" not in message for message in group.sent)
    finally:
        db.conn.close()


def test_join_review_session_start_failure_is_finalized(
    tmp_path,
    monkeypatch,
):
    db, group, metadata, matcher, bot = _run_join_vote_case(
        tmp_path,
        monkeypatch,
        votes=[],
        start_result=False,
    )
    try:
        assert db.get_join_review_by_notification(77)["status"] == "rejected"
        assert bot.approvals == []
        assert group.is_voting is False
        assert matcher.destroyed is False
        assert len(metadata.finished) == 1
    finally:
        db.conn.close()
