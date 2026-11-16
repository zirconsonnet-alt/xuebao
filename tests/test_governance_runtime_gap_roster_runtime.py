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
        self.member_list: list[dict] = [{"user_id": self._self_id, "role": "owner"}]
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
        return list(self.member_list)

    def get_all_laws(self):
        return []


class _FakeService:
    def __init__(self, group):
        self.group = group
        self._config = dict(GOVERNANCE_DEFAULT_CONFIG)

    def get_config_value(self, key, default=None):
        return self._config.get(key, default)


def _make_event(user_id: int, *, role: str = "member"):
    return SimpleNamespace(group_id=9527, user_id=int(user_id), self_id=114514, sender=SimpleNamespace(role=role))


def _add_member(storage, user_id: int, *, active: bool) -> None:
    now = datetime.now()
    storage.upsert_member_profile(
        {
            "user_id": int(user_id),
            "nickname": f"U{user_id}",
            "card": "",
            "role": "member",
            "title": "",
            "join_time": int((now - timedelta(days=45)).timestamp()),
            "last_sent_time": int((now - timedelta(days=1)).timestamp()) if active else None,
        }
    )


def test_active_confirmation_and_roster_confirmation_record_denominator() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage

        for user_id, active in ((100, True), (101, True), (102, True), (103, False), (104, False)):
            _add_member(storage, user_id, active=active)

        asyncio.run(manager.create_active_confirmation_command(_make_event(100), "周期确认"))
        active_case = storage.find_open_case_by_type("active_confirmation")
        assert active_case is not None
        active_payload = storage.get_case(int(active_case["case_id"]))["payload"]
        assert set(active_payload["deferred_threshold_member_ids"]) == {103, 104}
        assert "暂缓计入投票人数门槛分母：2 人" in group.sent_messages[-1]

        linked_case_id = storage.create_case(
            case_type="ordinary_proposal",
            title="重大事项",
            description="测试",
            proposer_id=100,
            target_user_id=None,
            status="active",
            phase="discussion",
            support_threshold=0,
            vote_duration_seconds=300,
            payload={"proposal_type": "constitutional_amendment"},
        )
        asyncio.run(manager.create_voter_roster_confirmation_command(_make_event(100), f"{linked_case_id} | 宪制修订案"))
        roster_case = storage.find_latest_roster_confirmation_for_case(linked_case_id)
        assert roster_case is not None
        payload = roster_case["payload"]
        assert payload["roster_count_a"] == 5
        assert payload["deferred_count_b"] == 2
        assert payload["excluded_count_x"] == 0
        assert payload["threshold_denominator"] == 3
        assert "A-B-X：3" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()


def test_roster_objection_marks_member_as_disputed() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage

        for user_id in (100, 101, 102):
            _add_member(storage, user_id, active=True)
        linked_case_id = storage.create_case(
            case_type="ordinary_proposal",
            title="重大事项",
            description="测试",
            proposer_id=100,
            target_user_id=None,
            status="active",
            phase="discussion",
            support_threshold=0,
            vote_duration_seconds=300,
            payload={"proposal_type": "ordinary_proposal"},
        )
        asyncio.run(manager.create_voter_roster_confirmation_command(_make_event(100), f"{linked_case_id} | 普通议题案"))
        roster_case = storage.find_latest_roster_confirmation_for_case(linked_case_id)
        assert roster_case is not None

        asyncio.run(
            manager.create_roster_objection_command(
                _make_event(101),
                f"{roster_case['case_id']} [CQ:at,qq=102] 疑似重复账号，待核验",
            )
        )
        updated = storage.get_case(int(roster_case["case_id"]))
        payload = updated["payload"]
        assert payload["disputed_member_ids"] == [102]
        assert payload["objections"][0]["objector_id"] == 101
        assert "争议票封存" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()
