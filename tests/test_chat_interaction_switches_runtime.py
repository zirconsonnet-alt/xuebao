import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from operation_helpers import source
from src.services.chat import ChatService
from src.services.natural_commands import interpret
from src.services.operations import invoke_command
from src.services.registry import ServiceManager
from src.support import authorization as auth
from src.support.core import Services
from src.support.db import GroupDatabase


def _runtime(tmp_path, monkeypatch, *, enabled=True):
    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    sent = []

    async def send_msg(message):
        sent.append(message)
        return {"message_id": 800 + len(sent)}

    async def member_info(user_id):
        return {"role": "owner", "user_id": user_id}

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        db=db,
        send_msg=send_msg,
        delete_msg=AsyncMock(),
        get_group_member_info=member_info,
    )
    service = object.__new__(ChatService)
    service.group = group
    service._config = dict(ChatService.default_config)
    service._config["enabled"] = enabled
    service.config_file = tmp_path / "chat.json"
    service._liked_users = []
    manager = ServiceManager.__new__(ServiceManager)
    manager._service_classes = {Services.Chat: ChatService}
    manager.service_commands = {}
    manager._collect_service_commands(ChatService)

    async def get_service(*_args, **_kwargs):
        return service

    manager.get_service = get_service
    manager.get_group = lambda *_args, **_kwargs: group
    return manager, service, db, sent


@pytest.mark.parametrize(
    "text, attr, expected",
    [
        ("关闭自动点赞", "auto_like_enabled", False),
        ("打开自动表情", "auto_emoji_enabled", True),
        ("关闭自动表情回复", "auto_emoji_enabled", False),
    ],
)
def test_chat_natural_switch_requires_confirmation_and_applies_desired_state(
    tmp_path, monkeypatch, text, attr, expected,
):
    manager, service, db, sent = _runtime(tmp_path, monkeypatch)
    current = bool(getattr(service, attr))
    if current == expected:
        service._config[attr] = not expected
    original = bool(getattr(service, attr))
    assert interpret(text, addressed=True).command in {"自动点赞", "自动表情回复"}
    event = source(text, user_id=456, message_id=10)
    context = {
        "event": event,
        "bot": None,
        "matcher": SimpleNamespace(stop_propagation=lambda: None),
        "user_id": 456,
        "self_id": 99,
        "group_id": 123,
        "message": text,
        "service_manager": manager,
        "message_id": 10,
    }
    try:
        result = asyncio.run(invoke_command(
            manager,
            Services.Chat,
            "toggle_auto_emoji" if attr == "auto_emoji_enabled" else "toggle_auto_like",
            {},
            context,
        ))
        assert result["pending"] is True
        assert bool(getattr(service, attr)) is original
        assert sent
        assert asyncio.run(auth.respond(source("确认", user_id=456, message_id=11)))
        assert bool(getattr(service, attr)) is expected
        assert not asyncio.run(auth.respond(source("确认", user_id=456, message_id=12)))
    finally:
        db.conn.close()


def test_chat_switch_can_be_configured_while_chat_service_is_disabled(tmp_path, monkeypatch):
    manager, service, db, sent = _runtime(tmp_path, monkeypatch, enabled=False)
    original = bool(service.auto_like_enabled)
    event = source("关闭自动点赞", user_id=456, message_id=20)
    context = {
        "event": event,
        "bot": None,
        "matcher": SimpleNamespace(stop_propagation=lambda: None),
        "user_id": 456,
        "self_id": 99,
        "group_id": 123,
        "message": "关闭自动点赞",
        "service_manager": manager,
        "message_id": 20,
    }
    try:
        result = asyncio.run(invoke_command(
            manager, Services.Chat, "toggle_auto_like", {}, context,
        ))
        assert result["pending"] is True
        assert asyncio.run(auth.respond(source("确认", user_id=456, message_id=21)))
        assert service.auto_like_enabled is False
        assert isinstance(original, bool)
    finally:
        db.conn.close()
