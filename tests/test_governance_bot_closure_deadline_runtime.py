import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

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

    async def get_group_member_list(self):
        return [
            {"user_id": 100, "nickname": "U100", "card": "", "role": "member", "title": ""},
        ]

    def get_all_laws(self):
        return []


class _FakeService:
    def __init__(self, group):
        self.group = group
        self._config = dict(GOVERNANCE_DEFAULT_CONFIG)

    def get_config_value(self, key, default=None):
        return self._config.get(key, default)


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


def _load_closure_events(db) -> list[dict]:
    rows = db.conn.execute(
        """
        SELECT result, context_json
        FROM audit_events
        WHERE action = 'governance_closure_summary_recorded'
        ORDER BY event_id
        """
    ).fetchall()
    return [{"result": row[0], "context": json.loads(row[1] or "{}")} for row in rows]


def test_closure_scan_advances_expired_discussion_and_records_summary() -> None:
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
            case_type="ordinary_proposal",
            title="普通议题",
            description="测试",
            proposer_id=100,
            target_user_id=None,
            status="active",
            phase="discussion",
            support_threshold=0,
            vote_duration_seconds=300,
            payload={
                "proposal_type": "ordinary_proposal",
                "discussion_closes_at": (datetime.now() - timedelta(minutes=5)).isoformat(),
            },
        )
        started_case_ids: list[int] = []

        async def _fake_queue_case_vote_start(*, case_id: int, event):
            started_case_ids.append(case_id)
            storage.update_case_fields(
                case_id,
                {
                    "status": "voting",
                    "phase": "vote",
                    "vote_started_at": datetime.now().isoformat(),
                },
            )
            return True

        manager._queue_case_vote_start = _fake_queue_case_vote_start

        result = asyncio.run(manager.scan_governance_closure(case_id=case_id, actor_id=100))

        assert started_case_ids == [case_id]
        assert len(result["advanced_items"]) == 1
        assert result["advanced_items"][0]["node"] == "proposal_discussion_elapsed"
        assert result["blocked_items"] == []
        latest_case = storage.get_case(case_id)
        assert latest_case["status"] == "voting"

        events = _load_closure_events(db)
        assert any(event["result"] == "auto_progress_allowed" for event in events)
        assert any(event["result"] == "advanced" for event in events)
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()


def test_closure_scan_blocks_high_risk_formal_discipline_outcome() -> None:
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
            description="测试",
            proposer_id=100,
            target_user_id=200,
            status="active",
            phase="defense_window",
            support_threshold=0,
            vote_duration_seconds=300,
            payload={
                "target_member_id": 200,
                "current_sanction": "remove_member",
                "defense_closes_at": (datetime.now() - timedelta(minutes=5)).isoformat(),
            },
        )

        result = asyncio.run(manager.scan_governance_closure(case_id=case_id, actor_id=100))

        assert result["advanced_items"] == []
        assert result["blocked_items"] == []
        assert len(result["handoff_items"]) == 1
        assert result["handoff_items"][0]["node"] == "defense_due"
        assert storage.get_case(case_id)["phase"] == "defense_window"

        events = _load_closure_events(db)
        assert events[-1]["result"] == "handoff_required"
        assert "机器人不得替代实体裁判" in events[-1]["context"]["minimum_conditions"]
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()


def test_closure_scan_reports_periodic_obligations_and_status_output() -> None:
    tmp = TemporaryDirectory()
    db = None
    try:
        root = Path(tmp.name)
        db = GroupDatabase(9527, root)
        group = _FakeGroup(db, root)
        manager = build_governance_manager(_FakeService(group))
        storage = manager.storage
        _add_member(storage, 100)

        expired_at = datetime.now() - timedelta(days=1)
        storage.create_case(
            case_type="technical_custodian_registration",
            title="技术保管登记",
            description="摘要",
            proposer_id=100,
            target_user_id=100,
            status="active",
            phase="registered",
            support_threshold=0,
            vote_duration_seconds=0,
            payload={
                "custodian_user_id": 100,
                "registered_at": (datetime.now() - timedelta(days=91)).isoformat(),
                "expires_at": expired_at.isoformat(),
                "review_channel": "群内复核",
            },
        )

        result = asyncio.run(manager.scan_governance_closure(actor_id=100))

        periodic_items = result["periodic_items"]
        assert any(item["obligation_type"] == "active_confirmation" for item in periodic_items)
        assert any(item["obligation_type"] == "technical_custodian_registration" for item in periodic_items)
        assert any("技术保管登记" in item["next_action"] for item in periodic_items)

        asyncio.run(manager.show_status(type("Evt", (), {"user_id": 100})()))
        status_message = group.sent_messages[-1]
        assert "周期义务" in status_message
        assert "活跃确认" in status_message
        assert "技术保管登记" in status_message

        events = _load_closure_events(db)
        assert any(event["context"].get("obligation_type") == "technical_custodian_registration" for event in events)
    finally:
        if db is not None:
            db.conn.close()
        tmp.cleanup()
