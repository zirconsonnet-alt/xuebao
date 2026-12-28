from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import Message

from src.services import local_interactions
from src.support import authorization
from src.support.core import ToolDefinition, tool_registry


@pytest.mark.asyncio
async def test_recent_reminder_survives_restart_for_followup_delete(monkeypatch, tmp_path):
    from src.support.db import GroupDatabase

    group_id = 123
    self_id = 99
    user_id = 7
    db = GroupDatabase(group_id, tmp_path)
    sent = []
    group = SimpleNamespace(
        group_id=group_id,
        self_id=self_id,
        db=db,
        send_msg=AsyncMock(side_effect=lambda message: sent.append(message)),
    )
    schedule = SimpleNamespace(
        enabled=True,
        tools_enable=True,
        _list_scheduler_tasks=lambda: {"task-a": {"description": "交作业", "schedule": "16:00"}},
        can_manage=AsyncMock(return_value=True),
    )
    manager = SimpleNamespace(
        get_group=lambda *_args, **_kwargs: group,
        get_service=AsyncMock(return_value=schedule),
    )
    event = SimpleNamespace(
        self_id=self_id,
        group_id=group_id,
        user_id=user_id,
        message_id=1,
        message_type="group",
        reply=None,
        get_message=lambda: Message("取消刚才那个"),
    )
    monkeypatch.setattr(local_interactions, "_recent", {})
    monkeypatch.setattr(authorization, "_pending", {})
    monkeypatch.setattr(authorization, "_seen", {})
    deleted = AsyncMock(return_value={"success": True, "message": "已删除"})
    monkeypatch.setattr(
        tool_registry,
        "tools",
        {
            "manage_reminder": ToolDefinition(
                name="manage_reminder",
                handler=deleted,
                parameters={},
                description="manage reminder",
            )
        },
    )

    local_interactions.remember_task(event, "task-a", db)
    local_interactions._recent.clear()
    matcher = SimpleNamespace(stop_propagation=lambda: None)

    handled = await local_interactions.reminder_turn(
        manager,
        None,
        event,
        matcher,
        matcher,
        "取消刚才那个",
        group,
    )

    assert handled is True
    assert authorization._pending
    deleted.assert_not_awaited()
    try:
        assert await authorization.respond(
            SimpleNamespace(
                self_id=self_id,
                group_id=group_id,
                user_id=user_id,
                message_id=2,
                message_type="group",
                reply=None,
                get_message=lambda: Message("确定删掉"),
            ),
            group=group,
        )
        assert db.get_service_state_entry(
            "local_interactions",
            "recent_task",
            f"{self_id}:{group_id}:{user_id}",
        ) is None
    finally:
        db.conn.close()
    deleted.assert_awaited_once()
