import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.support.db import GroupDatabase  # noqa: E402
from src.vendors.nonebot_plugin_law.service import build_governance_manager  # noqa: E402
from src.vendors.nonebot_plugin_law.spec import GOVERNANCE_DEFAULT_CONFIG  # noqa: E402


class _FakeGroup:
    def __init__(self, db, root: Path):
        self.group_id = 9527
        self.db = db
        self._self_id = 114514
        self.laws_path = root / "laws"
        self.laws_path.mkdir(parents=True, exist_ok=True)
        self.sent_messages: list[str] = []
        self._is_voting = False

    @property
    def self_id(self) -> int:
        return self._self_id

    @property
    def is_voting(self) -> bool:
        return self._is_voting

    def set_voting(self, value: bool) -> None:
        self._is_voting = bool(value)

    async def send_msg(self, message):
        self.sent_messages.append(str(message))

    async def ban(self, user_id, duration_seconds):
        return None

    async def kick(self, user_id):
        return None

    async def set_group_admin(self, user_id, enable):
        return None

    async def get_group_member_info(self, user_id):
        return {"user_id": int(user_id), "nickname": f"U{user_id}", "role": "member", "card": "", "title": ""}

    async def get_group_member_list(self):
        return []

    def get_all_laws(self):
        return []


class _FakeService:
    def __init__(self, group):
        self.group = group
        self._config = dict(GOVERNANCE_DEFAULT_CONFIG)

    def get_config_value(self, key, default=None):
        return self._config.get(key, default)


def _make_event(user_id: int):
    return SimpleNamespace(group_id=9527, user_id=int(user_id), self_id=114514, sender=SimpleNamespace(role="member"))


def _add_member(storage, user_id: int) -> None:
    storage.upsert_member_profile(
        {
            "user_id": int(user_id),
            "nickname": f"U{user_id}",
            "card": "",
            "role": "member",
            "title": "",
            "join_time": int((datetime.now() - timedelta(days=45)).timestamp()),
            "last_sent_time": int((datetime.now() - timedelta(days=1)).timestamp()),
        }
    )


def test_vote_result_summary_keeps_included_and_excluded_dispute_views() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage

        for user_id in range(100, 106):
            _add_member(storage, user_id)
        case_id = storage.create_case(
            case_type="ordinary_proposal",
            title="争议票测试",
            description="测试",
            proposer_id=100,
            target_user_id=None,
            status="voting",
            phase="vote",
            support_threshold=0,
            vote_duration_seconds=300,
            payload={
                "proposal_type": "ordinary_proposal",
                "proposal_type_label": "普通议题案",
            },
        )
        storage.create_case(
            case_type="voter_roster_confirmation",
            title="名册确认：争议票测试",
            description="测试",
            proposer_id=100,
            target_user_id=None,
            status="active",
            phase="ready_for_vote",
            support_threshold=0,
            vote_duration_seconds=0,
            payload={
                "linked_case_id": case_id,
                "roster_count_a": 6,
                "deferred_count_b": 0,
                "excluded_count_x": 0,
                "threshold_denominator": 6,
                "disputed_member_ids": [105],
                "objections": [{"target_user_id": 105, "status": "unresolved"}],
            },
        )
        for user_id, choices in ((101, [1]), (102, [1]), (103, [2]), (104, [3]), (105, [2])):
            assert storage.reserve_case_votes(case_id, user_id, choices)

        result_text = asyncio.run(
            manager._finalize_proposal_vote(
                case_id=case_id,
                case=storage.get_case(case_id),
                tallies=storage.count_case_votes(case_id),
                voter_count=storage.count_case_voters(case_id),
            )
        )
        assert "包含争议票视图" in result_text
        assert "排除争议票视图" in result_text
        assert "待复核" in result_text

        proposal = storage.get_case(case_id)
        summary = proposal["payload"]["runtime_gap_tally_summary"]
        assert summary["disputed_count"] == 1
        assert summary["included_view"]["approved"] is False
        assert summary["excluding_disputes_view"]["approved"] is True
        assert "待复核" in summary["final_conclusion"]

        asyncio.run(manager.show_governance_vote_result_command(_make_event(100), str(case_id)))
        assert "赞成/反对/弃权/无效/争议：2/2/1/0/1" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()
