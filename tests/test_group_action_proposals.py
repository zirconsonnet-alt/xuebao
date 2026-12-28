import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from nonebot.adapters.onebot.v11 import Message

import src.vendors.nonebot_plugin_law.controller as controller_module
from src.services.group_action_proposals import (
    GroupActionProposal,
    build_group_action_proposal,
    execute_group_action_proposal,
    validate_group_action_proposal,
)
from src.services.vote import VoteService
from src.support.db import GroupDatabase
from src.vendors.nonebot_plugin_law.controller import VoteController
from src.vendors.nonebot_plugin_law.strategies import TopicStrategy


def test_group_proposal_tool_exposes_structured_action_parameters():
    meta = VoteService.start_topic_vote.__service_action__

    assert meta["need_arg"] is True
    assert meta["tool_callable"] is True
    assert "group_notice.publish" in meta["tool_arg_description"]
    assert "member.kick" in meta["tool_parameter_descriptions"]["action_type"]
    assert "QQ 号" in meta["tool_parameter_descriptions"]["target"]


def test_group_action_parser_builds_group_notice():
    proposal, error = build_group_action_proposal(
        raw_text="发布群公告：本周六 20:00 暂停群活动",
    )

    assert error == ""
    assert proposal.action_type == "group_notice.publish"
    assert proposal.content == "本周六 20:00 暂停群活动"
    assert proposal.summary.startswith("发布群公告")


def test_group_action_parser_builds_mute_with_duration_and_reason():
    proposal, error = build_group_action_proposal(
        raw_text="禁言 12345678 10分钟 连续刷屏",
    )

    assert error == ""
    assert proposal.action_type == "member.mute"
    assert proposal.target_id == 12345678
    assert proposal.duration_seconds == 600
    assert proposal.reason == "连续刷屏"


def test_group_action_parser_builds_short_message_target():
    proposal, error = build_group_action_proposal(
        action_type="essence.set",
        target="42",
        raw_text="设为精华 42",
    )

    assert error == ""
    assert proposal.target_id == 42


def test_group_action_parser_blocks_forbidden_action():
    proposal, error = build_group_action_proposal(
        raw_text="解散群聊",
    )

    assert proposal is None
    assert "永久禁止" in error


class _ActionGroup:
    def __init__(self, tmp_path: Path):
        self.group_id = 123
        self.self_id = 999
        self.db = GroupDatabase(group_id=123, data_root=tmp_path)
        self.roles = {999: "owner", 7: "member", 8: "admin"}
        self.sent = []
        self.notices = []
        self.actions = []
        self._is_voting = False

    async def send_msg(self, message):
        self.sent.append(str(message))
        return {"message_id": len(self.sent)}

    async def get_group_member_info(self, user_id):
        role = self.roles.get(int(user_id))
        if role is None:
            raise RuntimeError("member not found")
        return {
            "user_id": int(user_id),
            "role": role,
            "card": f"U{user_id}",
            "nickname": f"U{user_id}",
        }

    async def send_notice(self, content):
        self.notices.append(str(content))
        self.actions.append(("send_notice", str(content)))

    async def set_msg(self, message_id):
        self.actions.append(("set_msg", int(message_id)))

    async def ban(self, user_id, duration):
        self.actions.append(("ban", int(user_id), int(duration)))

    async def kick(self, user_id):
        self.actions.append(("kick", int(user_id)))

    async def set_group_admin(self, user_id, enabled):
        self.actions.append(
            ("set_group_admin", int(user_id), bool(enabled))
        )

    async def set_special_title(self, user_id, title):
        self.actions.append(
            ("set_special_title", int(user_id), str(title))
        )

    @property
    def is_voting(self):
        return self._is_voting

    def set_voting(self, value):
        self._is_voting = bool(value)


def test_group_action_executor_blocks_forbidden_action_object(tmp_path):
    group = _ActionGroup(tmp_path)
    proposal = GroupActionProposal(
        action_type="group.dismiss",
        label="解散群聊",
        summary="解散群聊",
    )
    try:
        validation_error = asyncio.run(
            validate_group_action_proposal(group, proposal)
        )
        result = asyncio.run(
            execute_group_action_proposal(group, proposal)
        )
        assert "永久禁止" in validation_error
        assert result.success is False
        assert group.actions == []
    finally:
        group.db.conn.close()


def test_group_action_permission_and_execution_are_rechecked(tmp_path):
    group = _ActionGroup(tmp_path)
    proposal, error = build_group_action_proposal(
        raw_text="发布群公告：停赛通知",
    )
    try:
        assert error == ""
        result = asyncio.run(
            execute_group_action_proposal(group, proposal)
        )
        assert result.success is True
        assert group.notices == ["停赛通知"]

        group.roles[999] = "member"
        validation_error = asyncio.run(
            validate_group_action_proposal(group, proposal)
        )
        assert "不是管理员或群主" in validation_error
        result = asyncio.run(
            execute_group_action_proposal(group, proposal)
        )
        assert result.success is False
        assert group.notices == ["停赛通知"]
    finally:
        group.db.conn.close()


class _VoteRepository:
    def reserve_vote_record(self, **_kwargs):
        return True


class _VoteMetadata:
    def __init__(self, group):
        self.vote_repo = _VoteRepository()
        self.group = group
        self.sessions = {}
        self.audits = []

    def cleanup_expired_sessions(self):
        return 0

    def get_session(self, session_key):
        return self.sessions.get(session_key)

    def start_vote_session(self, *, session_key, **_kwargs):
        self.sessions[session_key] = SimpleNamespace(
            version=0,
            is_active=lambda: True,
        )
        return True

    def update_session_step(self, *, session_key, step, **_kwargs):
        session = self.sessions[session_key]
        session.version = int(step)
        return True

    def cancel_session(self, session_key):
        self.sessions.pop(session_key, None)
        return True

    def finish_vote_session(self, **kwargs):
        self.audits.append(("finish", kwargs))

    def record_audit_event(self, **kwargs):
        self.audits.append(("event", kwargs))


class _Matcher:
    def __init__(self):
        self.handler = None
        self.results = []
        self.destroyed = False

    def append_handler(self, handler):
        self.handler = handler

    async def send(self, message):
        self.results.append(str(message))

    def destroy(self):
        self.destroyed = True


def _run_controller_vote(
    tmp_path,
    monkeypatch,
    *,
    votes,
):
    group = _ActionGroup(tmp_path)
    metadata = _VoteMetadata(group)
    matcher = _Matcher()
    event = SimpleNamespace(
        group_id=123,
        self_id=999,
        user_id=7,
        event_id=100,
        message_id=100,
    )
    proposal, error = build_group_action_proposal(
        raw_text="发布群公告：停赛通知",
    )
    assert error == ""

    def build_handler(vote_manager, _group, **_kwargs):
        async def handle_vote(vote_event):
            choice = int(
                vote_event.get_message().extract_plain_text()
            )
            vote_manager.vote(vote_event.user_id, choice)

        return handle_vote

    async def cast_votes(_condition, _timeout):
        for index, choice in enumerate(votes, 1):
            await matcher.handler(
                SimpleNamespace(
                    user_id=1000 + index,
                    get_message=lambda value=choice: Message(str(value)),
                )
            )

    monkeypatch.setattr(
        controller_module,
        "on_alconna",
        lambda _command: matcher,
    )
    monkeypatch.setattr(
        controller_module,
        "build_vote_handler",
        build_handler,
    )
    monkeypatch.setattr(
        controller_module,
        "wait_for_condition",
        cast_votes,
    )
    def reserved(*_args, **_kwargs):
        return True

    monkeypatch.setattr(controller_module, "_reserve_side_effect", reserved)
    monkeypatch.setattr(
        controller_module,
        "_record_side_effect_audit",
        lambda *_args, **_kwargs: None,
    )

    controller = VoteController(
        group,
        TopicStrategy(),
        metadata,
        proposal=proposal,
    )
    asyncio.run(controller.vote(event))
    topic_id = group.db.get_all_topics()[0]["topic_id"]
    return group, metadata, matcher, topic_id


def test_vote_controller_executes_frozen_action_after_pass(
    tmp_path,
    monkeypatch,
):
    group, _metadata, matcher, topic_id = _run_controller_vote(
        tmp_path,
        monkeypatch,
        votes=[1, 1, 1, 1, 1],
    )
    try:
        snapshot = group.db.get_topic_action_snapshot(topic_id)
        assert snapshot["status"] == "executed"
        assert group.notices == ["停赛通知"]
        assert any("议题通过" in result for result in matcher.results)
        assert matcher.destroyed is True
        assert group.is_voting is False
    finally:
        group.db.conn.close()


def test_vote_controller_does_not_execute_rejected_action(
    tmp_path,
    monkeypatch,
):
    group, _metadata, matcher, topic_id = _run_controller_vote(
        tmp_path,
        monkeypatch,
        votes=[2, 2, 2, 2, 2],
    )
    try:
        snapshot = group.db.get_topic_action_snapshot(topic_id)
        assert snapshot["status"] == "rejected"
        assert group.notices == []
        assert any("未执行任何群操作" in result for result in matcher.results)
    finally:
        group.db.conn.close()
