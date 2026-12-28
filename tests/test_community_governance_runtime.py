import asyncio
from pathlib import Path
import sys
import time
from types import SimpleNamespace


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from nonebot.adapters.onebot.v11 import Message

from src.services import community_governance as governance
from src.services import private_votes
from src.services import reputation as reputation_service
from src.services.private_votes import ActivePrivateVote
from src.services.feature_hierarchy import (
    HierarchyEntry,
    set_entry_enabled,
)
from src.services.feature_catalog import FEATURES
from src.services.vote import VoteService
from src.support.db import GroupDatabase
from src.support.reputation import (
    ADMIN_CANDIDATE_REPUTATION,
    TOPIC_PROPOSAL_REPUTATION,
    format_reputation_name,
    reputation_title,
)


class GovernanceBot:
    def __init__(self, members, *, self_role="owner"):
        self.members = members
        self.self_role = self_role
        self.self_id = 999
        self.private_messages = []
        self.admin_updates = []

    async def get_group_member_list(self, **_kwargs):
        return [
            {
                "user_id": member["user_id"],
                "role": member.get("role", "member"),
                "title": member.get("title", ""),
            }
            for member in self.members
        ]

    async def get_group_member_info(self, *, group_id, user_id):
        for member in self.members:
            if int(member["user_id"]) == int(user_id):
                return {
                    **member,
                    "role": (
                        self.self_role
                        if int(user_id) == 999
                        else member.get("role", "member")
                    ),
                }
        raise RuntimeError("member not found")

    async def send_private_msg(self, *, user_id, message):
        self.private_messages.append((int(user_id), str(message)))


class GovernanceGroup:
    def __init__(self, tmp_path):
        self.group_id = 123
        self.self_id = 999
        self.db = GroupDatabase(group_id=123, data_root=tmp_path)
        self.sent = []
        self.kicked = []
        self.banned = []
        self.admin_updates = []
        self.titles = []

    async def send_msg(self, message):
        self.sent.append(str(message))
        return {"message_id": len(self.sent)}

    async def kick(self, user_id):
        self.kicked.append(int(user_id))

    async def ban(self, user_id, duration):
        self.banned.append((int(user_id), int(duration)))

    async def set_group_admin(self, user_id, enabled):
        self.admin_updates.append((int(user_id), bool(enabled)))

    async def set_special_title(self, user_id, title):
        self.titles.append((int(user_id), str(title)))


def _members(count=10):
    members = [
        {"user_id": 1, "role": "owner", "card": "群主"},
        {"user_id": 2, "role": "admin", "card": "管理甲"},
        {"user_id": 3, "role": "admin", "card": "管理乙"},
    ]
    for user_id in range(4, max(4, count + 1)):
        members.append(
            {"user_id": user_id, "role": "member", "card": f"成员{user_id}"}
        )
    members.append({"user_id": 999, "role": "owner", "card": "雪豹"})
    return members


def test_reputation_thresholds_are_stable():
    assert TOPIC_PROPOSAL_REPUTATION == 5
    assert ADMIN_CANDIDATE_REPUTATION == 20
    assert reputation_title(4) == "◇ 普通群友"
    assert reputation_title(5) == "🌱 见习群友"
    assert reputation_title(20) == "🐾 候选管理员"
    assert reputation_title(50) == "🛡 群务骨干"
    assert reputation_title(80) == "🔥 资深群友"
    assert reputation_title(100) == "🏔 雪豹长老"
    assert reputation_title(200) == "🏔 雪豹长老"
    assert format_reputation_name("甲", 20) == "🐾 甲"


def test_reputation_is_normalized_and_capped_at_100(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        granted, balance = db.grant_reputation(
            user_id=7,
            amount=90,
            reason="test",
            idempotency_key="reputation:test:90",
        )
        assert granted is True
        assert balance == 90

        granted, balance = db.grant_reputation(
            user_id=7,
            amount=20,
            reason="test",
            idempotency_key="reputation:test:20",
        )
        assert granted is True
        assert balance == 100

        granted, balance = db.grant_reputation(
            user_id=7,
            amount=1,
            reason="test",
            idempotency_key="reputation:test:1",
        )
        assert granted is False
        assert balance == 100
    finally:
        db.conn.close()


def test_old_governance_commands_are_hidden_but_compact_commands_remain():
    assert (
        VoteService.show_governance_status.__service_action__["visible"]
        is False
    )
    assert (
        VoteService.show_community_governance.__service_action__["visible"]
        is True
    )
    assert (
        VoteService.community_admin_kick.__service_action__["visible"]
        is True
    )


def test_governance_features_cannot_be_disabled():
    vote_feature = next(item for item in FEATURES if item.key == "vote")
    request_feature = next(item for item in FEATURES if item.key == "request")
    group = SimpleNamespace(db=SimpleNamespace())
    event = SimpleNamespace(self_id=999)

    for feature in (vote_feature, request_feature):
        entry = HierarchyEntry(
            "module",
            feature.key,
            feature.title,
            feature.category,
            feature=feature,
        )
        ok, message = asyncio.run(
            set_entry_enabled(
                None,
                group,
                event,
                entry,
                False,
            )
        )
        assert ok is False
        assert "治理功能" in message


def test_invite_reputation_is_delayed_unique_and_daily_capped(tmp_path):
    group = GovernanceGroup(tmp_path)
    bot = GovernanceBot(_members(24))
    now = 1_000_000.0
    try:
        for invitee_id in range(20, 25):
            assert group.db.create_reputation_invite_reward(
                inviter_id=7,
                invitee_id=invitee_id,
                due_at=now - 1,
            )
        assert not group.db.create_reputation_invite_reward(
            inviter_id=7,
            invitee_id=20,
            due_at=now - 1,
        )

        awarded = asyncio.run(
            reputation_service.settle_due_invite_reputation(
                bot,
                group,
                now=now,
            )
        )
        assert awarded == 3
        assert group.db.get_balance(user_id=7, currency="honor") == 3
        assert group.db.count_daily_reputation_invite_rewards(
            inviter_id=7,
            local_date=time.strftime(
                "%Y-%m-%d",
                time.localtime(),
            ),
        ) == 3

        asyncio.run(
            reputation_service.settle_due_invite_reputation(
                bot,
                group,
                now=now + 10,
            )
        )
        assert group.db.get_balance(user_id=7, currency="honor") == 3
    finally:
        group.db.conn.close()


def test_invite_event_queues_reputation_once(tmp_path):
    group = GovernanceGroup(tmp_path)
    event = SimpleNamespace(
        sub_type="invite",
        operator_id=7,
        user_id=20,
        self_id=999,
        time=1000,
    )
    try:
        assert reputation_service.queue_invite_reputation(group, event) is True
        assert reputation_service.queue_invite_reputation(group, event) is False
        row = group.db.conn.execute(
            """
            SELECT inviter_id, invitee_id, status
            FROM reputation_invite_rewards
            """
        ).fetchone()
        assert row == (7, 20, "pending")
    finally:
        group.db.conn.close()


def test_private_vote_can_be_cast_without_group_speaking():
    private_votes.clear_private_votes()

    class VoteManager:
        def __init__(self):
            self.votes = []

        def vote(self, user_id, choice):
            self.votes.append((user_id, choice))
            return True

    manager = VoteManager()
    private_votes.register_private_vote(
        ActivePrivateVote(
            vote_id="test",
            group_id=123,
            title="测试议题",
            options={1: "同意", 2: "不同意"},
            vote_manager=manager,
        )
    )
    bot = GovernanceBot(_members(6))
    event = SimpleNamespace(
        user_id=4,
        get_message=lambda: Message("投票 1"),
    )
    try:
        from src.support.authorization import respond
        event.self_id, event.message_id = bot.self_id, 90
        async def submit():
            handled = await private_votes.handle_private_vote(bot, event)
            assert not manager.votes
            await respond(SimpleNamespace(user_id=4, self_id=bot.self_id, message_id=91, get_message=lambda: Message("确认")))
            return handled
        handled = asyncio.run(submit())
        assert handled is True
        assert manager.votes == [(4, 1)]
        assert bot.private_messages
    finally:
        private_votes.clear_private_votes()


def test_vote_prompt_can_detect_active_group_mute():
    group = SimpleNamespace(
        get_group_member_list=lambda: asyncio.sleep(
            0,
            result=[{"user_id": 4, "shut_up_timestamp": int(time.time()) + 60}],
        )
    )

    assert asyncio.run(private_votes.group_has_active_mutes(group)) is True


def test_term_support_starts_election_and_private_votes_finish_it(tmp_path):
    private_votes.clear_private_votes()
    group = GovernanceGroup(tmp_path)
    bot = GovernanceBot(_members(12))
    try:
        term = asyncio.run(governance.ensure_community_term(bot, group))
        admins = governance.get_community_admins(group)
        assert len(admins) == 3
        assert [item["user_id"] for item in admins] == [1, 2, 3]

        with group.db.conn:
            group.db.conn.execute(
                "UPDATE community_terms SET ends_at=? WHERE term_id=?",
                (time.time() - 1, term["term_id"]),
            )
        asyncio.run(governance.tick_community_governance(bot, group))
        assert governance.get_current_community_term(group)["status"] == "review"

        threshold = asyncio.run(governance.support_threshold(bot, group))
        for user_id in range(4, 4 + threshold):
            asyncio.run(
                governance.add_term_review_support(
                    bot,
                    group,
                    user_id,
                )
            )
        election = group.db.conn.execute(
            """
            SELECT election_id, ends_at
            FROM community_elections
            WHERE status='voting'
            """
        ).fetchone()
        assert election is not None

        active = [
            vote
            for vote in private_votes.active_private_votes()
            if vote.group_id == group.group_id
        ]
        assert len(active) == 1
        for user_id in range(4, 4 + threshold):
            ok, _message = active[0].cast(user_id, 1)
            assert ok
        with group.db.conn:
            group.db.conn.execute(
                """
                UPDATE community_elections SET ends_at=?
                WHERE election_id=?
                """,
                (time.time() - 1, int(election[0])),
            )
        asyncio.run(governance.tick_community_governance(bot, group))

        new_admins = governance.get_community_admins(group)
        assert new_admins[0]["user_id"] == 1
        assert group.admin_updates
    finally:
        private_votes.clear_private_votes()
        group.db.conn.close()


def test_governance_tick_does_not_proactively_scan_member_titles(tmp_path):
    group = GovernanceGroup(tmp_path)
    members = _members(12)
    next(
        member for member in members if member["user_id"] == 4
    )["title"] = "一剑封喉"
    bot = GovernanceBot(members)
    try:
        asyncio.run(governance.ensure_community_term(bot, group))
        asyncio.run(governance.tick_community_governance(bot, group))

        assert group.titles == []
    finally:
        group.db.conn.close()


def test_dangerous_admin_action_freezes_then_second_attempt_revokes(tmp_path):
    private_votes.clear_private_votes()
    group = GovernanceGroup(tmp_path)
    bot = GovernanceBot(_members(12))
    try:
        asyncio.run(governance.ensure_community_term(bot, group))
        ok, _message = asyncio.run(
            governance.perform_community_admin_action(
                bot,
                group,
                admin_id=1,
                target_id=4,
                action_type="kick",
            )
        )
        assert ok is True
        assert group.kicked == [4]
        assert group.db.conn.execute(
            """
            SELECT status FROM community_admins
            WHERE user_id=1
            """
        ).fetchone()[0] == "frozen"

        ok, message = asyncio.run(
            governance.perform_community_admin_action(
                bot,
                group,
                admin_id=1,
                target_id=5,
                action_type="kick",
            )
        )
        assert ok is False
        assert "临时撤销" in message
        assert group.kicked == [4]
        assert group.db.conn.execute(
            """
            SELECT status FROM community_admins
            WHERE user_id=1
            """
        ).fetchone()[0] == "temporary_revoked"
    finally:
        group.db.conn.close()


def test_short_mute_is_direct_and_long_mute_enters_dispute(tmp_path):
    group = GovernanceGroup(tmp_path)
    bot = GovernanceBot(_members(12))
    try:
        asyncio.run(governance.ensure_community_term(bot, group))
        ok, _message = asyncio.run(
            governance.perform_community_admin_action(
                bot,
                group,
                admin_id=1,
                target_id=4,
                action_type="mute",
                duration_seconds=24 * 60 * 60,
            )
        )
        assert ok is True
        assert group.banned == [(4, 24 * 60 * 60)]
        assert group.db.conn.execute(
            "SELECT COUNT(*) FROM community_disputes"
        ).fetchone()[0] == 0

        ok, _message = asyncio.run(
            governance.perform_community_admin_action(
                bot,
                group,
                admin_id=2,
                target_id=5,
                action_type="mute",
                duration_seconds=24 * 60 * 60 + 1,
            )
        )
        assert ok is True
        assert group.db.conn.execute(
            "SELECT COUNT(*) FROM community_disputes WHERE status='active'"
        ).fetchone()[0] == 1
    finally:
        group.db.conn.close()


def test_enough_dispute_support_restores_admin(tmp_path):
    private_votes.clear_private_votes()
    group = GovernanceGroup(tmp_path)
    bot = GovernanceBot(_members(12))
    try:
        asyncio.run(governance.ensure_community_term(bot, group))
        asyncio.run(
            governance.perform_community_admin_action(
                bot,
                group,
                admin_id=1,
                target_id=4,
                action_type="kick",
            )
        )
        asyncio.run(
            governance.perform_community_admin_action(
                bot,
                group,
                admin_id=1,
                target_id=5,
                action_type="kick",
            )
        )
        threshold = asyncio.run(governance.support_threshold(bot, group))
        for user_id in range(4, 4 + threshold):
            message = asyncio.run(
                governance.support_end_dispute(
                    bot,
                    group,
                    user_id=user_id,
                )
            )
        assert "提前结束" in message
        assert governance.is_effective_community_admin(group, 1)
    finally:
        group.db.conn.close()
