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


def test_register_elder_council_collective_decision() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        for user_id in [100, 101, 102]:
            _add_member(storage, user_id)
            storage.set_role_status(user_id=user_id, role_code="elder", status="active", source="test", operator_id=100, notes="test")
        case_id = storage.create_case(
            case_type="ordinary_proposal",
            title="提案",
            description="文本",
            proposer_id=200,
            target_user_id=None,
            status="active",
            phase="procedural_review",
            support_threshold=0,
            vote_duration_seconds=0,
            payload={},
        )

        asyncio.run(
            manager.register_elder_council_record_command(
                _event(100),
                Message(f"{case_id} 提案审查 参与:100,101,102;回避:;赞成:100,101;反对:;弃权:102 结论:通过;理由:格式完整"),
            )
        )

        records = storage.get_case_closure_section(storage.get_case(case_id), "elder_council_records")
        assert len(records) == 1
        assert records[0]["result"] == "accepted"
        assert records[0]["is_collective_decision"] is True
        assert records[0]["threshold"]["required"] == 2
        assert "形成元老会集体决定" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()


def test_register_elder_council_timeout_and_individual_opinion() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        for user_id in [100, 101, 102]:
            _add_member(storage, user_id)
            storage.set_role_status(user_id=user_id, role_code="elder", status="active", source="test", operator_id=100, notes="test")
        case_id = storage.create_case(
            case_type="ordinary_proposal",
            title="提案",
            description="文本",
            proposer_id=200,
            target_user_id=None,
            status="active",
            phase="procedural_review",
            support_threshold=0,
            vote_duration_seconds=0,
            payload={},
        )

        asyncio.run(
            manager.register_elder_council_record_command(
                _event(100),
                Message(f"{case_id} 提案审查 参与:100;回避:;赞成:100;未回应:101,102 结论:超时"),
            )
        )

        records = storage.get_case_closure_section(storage.get_case(case_id), "elder_council_records")
        assert records[0]["result"] == "timed_out"
        assert records[0]["is_collective_decision"] is False
        assert records[0]["next_actor"] == "机器人/已公告日常代理/其他未回避元老/任意2表决权成员"
        assert "个人意见" in group.sent_messages[-1]
        assert "自动推进或补位" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()
