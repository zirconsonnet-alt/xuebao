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
        self.member_list: list[dict] = [{"user_id": 999, "role": "owner"}, {"user_id": self._self_id, "role": "member"}]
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
        role = "member"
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


def test_backup_first_stays_temporary_until_ratification_and_records_handoff() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        for user_id in range(100, 105):
            _add_member(storage, user_id)

        asyncio.run(
            manager.register_backup_first_command(
                _make_event(100),
                "原群机器人失控 | 备份群入口由元老会保管 | 临时主持人U100 | 72h",
            )
        )
        case = storage.find_open_case_by_type("migration_succession")
        assert case is not None
        full_case = storage.get_case(int(case["case_id"]))
        payload = full_case["payload"]
        assert full_case["phase"] == "emergency_backup_open"
        assert payload["trigger_kind"] == "emergency_backup_first"
        assert payload["successor_group_status"] == "pending_ratification"
        assert payload["handoff_actions"]
        assert "临时备份渠道" in group.sent_messages[-1]

        asyncio.run(manager.show_status(_make_event(101)))
        assert "迁移/备份承接" in group.sent_messages[-1]
        assert "待追认" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()
