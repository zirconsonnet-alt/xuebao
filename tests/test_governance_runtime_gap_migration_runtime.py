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
        self.member_role = "member"
        self.member_list: list[dict] = [{"user_id": 999, "role": "owner"}, {"user_id": self._self_id, "role": self.member_role}]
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
        role = self.member_role if int(user_id) == self._self_id else "member"
        return {"user_id": int(user_id), "nickname": f"U{user_id}", "role": role, "card": "", "title": ""}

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


def test_migration_succession_records_handoff_and_ratification_result() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        for user_id in range(100, 110):
            _add_member(storage, user_id)

        asyncio.run(
            manager.create_migration_succession_command(
                _make_event(100),
                "平台封禁风险 | 备份群入口由两名成员保管 | 新群 owner 与机器人分离 | 旧群公告和日志摘要保全 | 72h",
            )
        )
        case = storage.find_open_case_by_type("migration_succession")
        assert case is not None
        full_case = storage.get_case(int(case["case_id"]))
        payload = full_case["payload"]
        assert payload["trigger_kind"] == "planned_migration"
        assert payload["successor_group_status"] == "pending_ratification"
        assert payload["handoff_actions"]

        result_text = asyncio.run(
            manager._finalize_migration_succession_vote(
                case_id=int(full_case["case_id"]),
                case=full_case,
                tallies={1: 7, 2: 0},
                voter_count=7,
            )
        )
        updated = storage.get_case(int(full_case["case_id"]))
        assert updated["status"] == "approved"
        assert updated["payload"]["successor_group_status"] == "ratified_successor"
        assert updated["payload"]["original_group_status"] == "superseded_by_ratified_successor"
        assert "承接结论" in result_text
        assert "待平台群主或保管人接力" in result_text or updated["payload"]["handoff_actions"]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()
