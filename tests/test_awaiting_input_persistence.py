import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from operation_helpers import source
from src.services import farm, local_interactions, registry as service_registry
from src.support import authorization, core
from src.support.core import ToolDefinition, ToolRegistry
from src.support.db import GroupDatabase


@pytest.mark.asyncio
async def test_farm_draft_persistence_restores_context_without_authorization(tmp_path, monkeypatch):
    db = GroupDatabase(123, tmp_path)
    monkeypatch.setattr(farm, "_sessions", {})
    current = source("雪豹帮我买点种子", user_id=7, message_id=11)
    try:
        session = farm._Session(context="上次请求买点种子，还没有确定品种。", draft=True)
        farm._remember(current, session, db)
        saved = db.get_service_state_entry(*farm._draft_key(current))
        assert saved["draft"] is True
        assert saved["context"] == session.context
        assert set(saved) == {
            "self_id", "group_id", "user_id", "draft", "context",
            "expires_at", "request_message_id",
        }

        items = farm.peek_draft(db, self_id=99, group_id=123, user_id=7)
        assert len(items) == 1
        assert items[0]["kind"] == "farm_draft"
        assert "还没有确定品种" in items[0]["preview"]
        assert farm.peek_draft(db, self_id=99, group_id=123, user_id=8) == []
        assert farm.peek_draft(db, self_id=98, group_id=123, user_id=7) == []

        farm._sessions.clear()
        restored = farm._restore_draft(current, db)
        assert restored is not None and restored.draft is True
        assert restored.context == session.context
        assert restored.pending is None and restored.request_id is None
        assert restored.due is None and restored.proposal_id is None

        other = source("我也要买种子", user_id=8, message_id=12)
        assert farm._restore_draft(other, db) is None

        farm._sessions.clear()
        player = object.__new__(farm.FarmService)
        player._config = {"enabled": True}
        player.group = SimpleNamespace(
            group_id=123, db=db, send_msg=AsyncMock(return_value={"message_id": 20}),
        )
        followup = source("就选胡萝卜", user_id=7, message_id=13)
        await player._farm_turn(
            followup, None, from_tool=True, interpreted={"answer": "请补充数量。"},
        )
        saved = db.get_service_state_entry(*farm._draft_key(current))
        assert "还没有确定品种" in saved["context"]
        assert saved["draft"] is False

        farm._sessions.clear()
        farm._remember(current, farm._Session(context="刚查询过农场状态。"), db)
        assert farm.peek_draft(db, self_id=99, group_id=123, user_id=7) == []
        restored_context = farm._restore_draft(current, db)
        assert restored_context is not None and restored_context.draft is False
        assert restored_context.context == "刚查询过农场状态。"

        saved = db.get_service_state_entry(*farm._draft_key(current))
        db.upsert_service_state_entry(
            *farm._draft_key(current), {**saved, "draft": True, "expires_at": time.time() - 1},
        )
        farm._sessions.clear()
        assert farm._restore_draft(current, db) is None
        assert db.get_service_state_entry(*farm._draft_key(current)) is None
    finally:
        db.conn.close()


@pytest.mark.asyncio
async def test_reminder_draft_persists_across_restart_and_keeps_expiry(tmp_path, monkeypatch):
    db = GroupDatabase(123, tmp_path)
    sent = AsyncMock(return_value={"message_id": 10})
    group = SimpleNamespace(
        group_id=123,
        db=db,
        send_msg=sent,
        delete_msg=AsyncMock(),
        get_group_member_info=AsyncMock(return_value={"role": "member"}),
    )
    ai = SimpleNamespace(enabled=True, tools_enable=True)
    manager = SimpleNamespace(
        get_group=lambda *args, **kwargs: group,
        get_service=AsyncMock(return_value=ai),
    )
    registry = ToolRegistry()
    created = AsyncMock(return_value={"success": True, "delivered": True, "message": "已创建"})
    registry.register(ToolDefinition(
        name="create_reminder",
        handler=created,
        parameters={},
        description="create reminder",
    ))
    matcher = SimpleNamespace(stop_propagation=lambda: None)
    monkeypatch.setattr(local_interactions, "_drafts", {})
    monkeypatch.setattr(local_interactions, "_recent", {})
    monkeypatch.setattr(authorization, "_pending", {})
    monkeypatch.setattr(authorization, "_seen", {})
    monkeypatch.setattr(core, "tool_registry", registry)
    try:
        assert await local_interactions.group_request(
            manager, None, source("提醒我交作业", message_id=1), matcher,
        )
        saved = db.get_service_state_entry(
            "local_interactions", "draft", "99:123:456",
        )
        assert saved["content"] == "交作业"

        items = local_interactions.peek_draft(
            db, self_id=99, group_id=123, user_id=456,
        )
        assert len(items) == 1 and items[0]["kind"] == "reminder_draft"
        assert "交作业" in items[0]["preview"]
        assert local_interactions.peek_draft(
            db, self_id=99, group_id=123, user_id=457,
        ) == []
        assert local_interactions.peek_draft(
            db, self_id=99, group_id=124, user_id=456,
        ) == []

        local_interactions._drafts.clear()
        assert await local_interactions.group_request(
            manager, None, source("明天下午三点", message_id=2), matcher,
        )
        assert db.get_service_state_entry(
            "local_interactions", "draft", "99:123:456",
        ) is None
        assert await authorization.respond(source("确认", message_id=5))
        args = created.await_args.args[0]
        assert args["message"] == "交作业"
        assert args["time"].endswith("15:00")
        assert args["task_type"] == "once"

        local_interactions._drafts.clear()
        created.reset_mock()
        assert await local_interactions.group_request(
            manager, None, source("提醒我喝水", message_id=3), matcher,
        )
        saved = db.get_service_state_entry(
            "local_interactions", "draft", "99:123:456",
        )
        db.upsert_service_state_entry(
            "local_interactions", "draft", "99:123:456",
            {**saved, "expires_at": time.time() - 1},
        )
        local_interactions._drafts.clear()
        assert not await local_interactions.group_request(
            manager, None, source("明天下午三点", message_id=4), matcher,
        )
        created.assert_not_awaited()
        assert db.get_service_state_entry(
            "local_interactions", "draft", "99:123:456",
        ) is None
    finally:
        db.conn.close()
