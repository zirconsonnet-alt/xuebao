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


def test_technical_custodian_registration_is_queryable_and_overdue_is_visible() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        for user_id in (100, 101):
            _add_member(storage, user_id)

        asyncio.run(
            manager.register_technical_custodian_command(
                _make_event(100),
                "[CQ:at,qq=101] | 平台群主账号 | owner | 机器人密钥保管摘要 | 72小时内配合交接 | 群内复核",
            )
        )
        case = storage.find_open_case("technical_custodian_registration", 101)
        assert case is not None
        full_case = storage.get_case(int(case["case_id"]))
        assert full_case["payload"]["custodian_user_id"] == 101
        assert full_case["payload"]["status"] == "active"

        asyncio.run(manager.show_status(_make_event(100)))
        assert "技术保管人：U101(QQ:101)" in group.sent_messages[-1]
        assert "更新期限" in group.sent_messages[-1]

        storage.update_case_payload(
            int(case["case_id"]),
            manager._merge_case_payload(
                full_case,
                {"expires_at": (datetime.now() - timedelta(days=1)).isoformat()},
            ),
        )
        asyncio.run(manager.show_status(_make_event(100)))
        assert "已超期" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()


def test_technical_custodian_registration_rejects_plaintext_secret() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        for user_id in (100, 101):
            _add_member(storage, user_id)

        asyncio.run(
            manager.register_technical_custodian_command(
                _make_event(100),
                "[CQ:at,qq=101] | 平台群主账号 | owner | token=abcdef123456 | 交接义务 | 复核渠道",
            )
        )
        assert storage.find_open_case("technical_custodian_registration", 101) is None
        assert "疑似包含明文" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()
