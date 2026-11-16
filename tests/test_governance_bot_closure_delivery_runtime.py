import asyncio
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from nonebot.adapters.onebot.v11 import Message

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


class _FakeService:
    def __init__(self, group):
        self.group = group
        self._config = dict(GOVERNANCE_DEFAULT_CONFIG)

    def get_config_value(self, key, default=None):
        return self._config.get(key, default)


def _event(user_id: int = 100):
    return type("Evt", (), {"user_id": user_id, "group_id": 9527})()


def _add_member(storage, user_id: int) -> None:
    storage.upsert_member_profile(
        {
            "user_id": int(user_id),
            "nickname": f"U{user_id}",
            "card": "",
            "role": "member",
            "title": "",
        }
    )


def test_register_delivery_records_deemed_delivery_and_followup() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        _add_member(storage, 100)
        _add_member(storage, 200)
        case_id = storage.create_case(
            case_type="formal_discipline",
            title="正式处分",
            description="事实",
            proposer_id=100,
            target_user_id=200,
            status="active",
            phase="notice_in_progress",
            support_threshold=0,
            vote_duration_seconds=0,
            payload={},
        )

        asyncio.run(
            manager.register_delivery_command(
                _event(100),
                Message(f"{case_id} @200 机器人私信 已发送 复核渠道：群内申辩"),
            )
        )

        refreshed = storage.get_case(case_id)
        records = storage.get_case_closure_section(refreshed, "deliveries")
        assert len(records) == 1
        assert records[0]["method"] == "bot_private_message"
        assert records[0]["result"] == "sent"
        assert records[0]["deemed_delivered_at"]
        assert records[0]["followup_channel"] == "群内申辩"
        assert "送达记录已登记" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()


def test_register_fallback_supplement_marks_manual_record_and_privacy() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        _add_member(storage, 100)
        case_id = storage.create_case(
            case_type="migration_succession",
            title="迁移承接",
            description="危机",
            proposer_id=100,
            target_user_id=None,
            status="active",
            phase="ratification_pending",
            support_threshold=0,
            vote_duration_seconds=0,
            payload={},
        )

        asyncio.run(manager.register_fallback_supplement_command(_event(100), Message(f"{case_id} 投票 临时主持人 见证A,见证B 匿名票向已封存，仅公开统计")))

        records = storage.get_case_closure_section(storage.get_case(case_id), "fallback_supplements")
        assert len(records) == 1
        assert records[0]["record_origin"] == "manual_fallback"
        assert records[0]["privacy_level"] == "restricted_summary"
        assert "不得替代追认" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()
