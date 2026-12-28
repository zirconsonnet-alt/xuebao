import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.services import local_interactions as local


def private_event(text="帮我签到", *, user_id=456, message_id=10, self_id=99):
    return SimpleNamespace(
        self_id=self_id,
        user_id=user_id,
        message_id=message_id,
        message_type="private",
        get_message=lambda: Message(text),
    )


class _Bot:
    def __init__(self):
        self.private_messages = []
        self.deleted = []

    async def send_private_msg(self, *, user_id, message):
        self.private_messages.append((int(user_id), message))
        return {"message_id": 700 + len(self.private_messages)}

    async def delete_msg(self, *, message_id):
        self.deleted.append(message_id)


class _BaseGroup:
    def __init__(self):
        self.sent = []

    async def send_msg(self, message, **_kwargs):
        self.sent.append(message)
        return {"message_id": 900}

    async def delete_msg(self, message_id):
        raise AssertionError("private flow must not delete group messages")


def test_private_group_choice_persists_across_store_restart(tmp_path, monkeypatch):
    path = tmp_path / "assistant_state.db"
    monkeypatch.setattr(local, "_group_choices", {})
    monkeypatch.setattr(local, "_private_state_store", local._PrivateInteractionStateStore(path))
    event = private_event("帮我签到")
    assert local._save_group_choice(event, "帮我签到", (123, 456))

    monkeypatch.setattr(local, "_group_choices", {})
    monkeypatch.setattr(local, "_private_state_store", local._PrivateInteractionStateStore(path))
    choices = local._load_group_choices(event)
    assert choices
    assert choices[0]["previous"] == "帮我签到"
    assert choices[0]["eligible"] == (123, 456)

    local._clear_group_choices(event)
    monkeypatch.setattr(local, "_group_choices", {})
    monkeypatch.setattr(local, "_private_state_store", local._PrivateInteractionStateStore(path))
    assert local._load_group_choices(event) == []


def test_private_group_adapter_sends_only_to_private_chat_and_strips_at():
    bot = _Bot()
    base = _BaseGroup()
    group = local._PrivateGroup(base, bot, 7)

    receipt = asyncio.run(group.send_msg(
        Message(MessageSegment.at(7)) + Message("结果"),
    ))
    assert receipt["message_id"] == 701
    assert base.sent == []
    assert bot.private_messages == [
        (7, Message("结果")),
    ]
    with pytest.raises(PermissionError):
        asyncio.run(group.send_private_msg(user_id=8, message="越权"))


def test_private_public_operation_is_rejected_before_service_execution():
    manager = SimpleNamespace(_service_classes={})
    intent = local._classify_private_intent(manager, "把入群问题的答案设为42")
    assert intent["mode"] == "reject"
    assert "目标群内办理" in intent["message"]
    assert local._classify_private_intent(manager, "删除重名文件")["mode"] == "reject"


def test_private_reminder_create_uses_schedule_validation_and_tool(monkeypatch):
    calls = []

    async def fake_tool(scope, name, arguments, source_text):
        calls.append((name, arguments, source_text))
        return {"success": False, "pending": True}

    class _Schedule:
        enabled = True

        def _validate_schedule(self, task_type, schedule):
            return task_type == "once" and schedule == "2026-12-29 09:00"

        def _validate_future_once_schedule(self, task_type, schedule):
            return True, ""

    monkeypatch.setattr(local, "_reminder_tool", fake_tool)
    manager = SimpleNamespace(get_service=AsyncMock(return_value=_Schedule()))
    event = private_event("提醒我明天九点交作业")
    scope = {
        "group_id": 123,
        "event": event,
        "manager": manager,
        "group": local._PrivateGroup(_BaseGroup(), _Bot(), event.user_id),
        "bot": _Bot(),
    }
    asyncio.run(local._private_reminder_create(
        scope,
        "交作业",
        {"task_type": "once", "time": "2026-12-29 09:00"},
    ))
    assert calls == [(
        "create_reminder",
        {
            "message": "交作业",
            "time": "2026-12-29 09:00",
            "task_type": "once",
        },
        "提醒我交作业",
    )]
    manager.get_service.assert_awaited_once()
