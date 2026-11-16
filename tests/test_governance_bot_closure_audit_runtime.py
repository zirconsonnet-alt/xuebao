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


def test_register_anonymous_audit_keeps_public_summary_private() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        case_id = storage.create_case(
            case_type="honor_owner_election",
            title="荣誉群主选举",
            description="选举",
            proposer_id=100,
            target_user_id=200,
            status="voting",
            phase="vote",
            support_threshold=0,
            vote_duration_seconds=0,
            payload={"anonymous": True, "tally": {"approve": 3, "reject": 1, "abstain": 0}},
        )

        asyncio.run(manager.register_anonymous_audit_command(_event(100), Message(f"{case_id} 重复投票 审计人A 保存至2099-05-07")))

        records = storage.get_case_closure_section(storage.get_case(case_id), "anonymous_audits")
        assert len(records) == 1
        assert records[0]["audit_reason"] == "duplicate_vote"
        assert records[0]["status"] == "retention_active"
        public_text = group.sent_messages[-1]
        assert "匿名审计已登记" in public_text
        assert "不公开个人票向" in public_text
        assert "QQ:" not in public_text
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()


def test_register_anonymous_audit_disposal_state() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        case_id = storage.create_case(
            case_type="elder_reboot",
            title="重组元老会",
            description="重组",
            proposer_id=100,
            target_user_id=None,
            status="approved",
            phase="closed",
            support_threshold=0,
            vote_duration_seconds=0,
            payload={},
        )

        asyncio.run(manager.register_anonymous_audit_command(_event(100), Message(f"{case_id} 计票错误 审计人A 处理：匿名化")))

        records = storage.get_case_closure_section(storage.get_case(case_id), "anonymous_audits")
        assert records[0]["status"] == "anonymized"
        assert records[0]["disposal"] == "anonymized"
        assert "匿名化" in group.sent_messages[-1]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()
