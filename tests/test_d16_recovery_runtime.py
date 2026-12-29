import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from operation_helpers import source
from src.services.ai import AIService
from src.services.local_interactions import group_request
from src.support import authorization as auth
from src.support.core import Services
from src.support.db import GroupDatabase


@pytest.mark.asyncio
async def test_disabled_ai_recovery_uses_real_confirmation_and_never_calls_model(
    tmp_path, monkeypatch,
):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    sent = []

    async def send_msg(message):
        sent.append(str(message))
        return {"message_id": 600 + len(sent)}

    async def member_info(user_id):
        return {"role": "admin" if user_id in {7, 99} else "member", "user_id": user_id}

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        group_path=tmp_path,
        db=db,
        send_msg=send_msg,
        delete_msg=AsyncMock(),
        get_group_member_info=member_info,
    )
    service = AIService(group)
    service.enabled = False

    manager = SimpleNamespace(
        get_group=lambda *_args, **_kwargs: group,
        get_service=AsyncMock(return_value=service),
    )
    matcher = SimpleNamespace(stop_propagation=lambda: None)
    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})

    def unexpected_model(*_args, **_kwargs):
        raise AssertionError("AI 恢复入口不得调用模型")

    monkeypatch.setattr("src.services._ai.model_requests.create_completion", unexpected_model)
    event = source("雪豹，恢复AI", user_id=7, message_id=10)
    try:
        assert await group_request(manager, None, event, matcher)
        assert service.enabled is False
        assert any("待确认" in item or "预演" in item for item in sent)
        assert await auth.respond(source("确认", user_id=7, message_id=11))
        assert service.enabled is True
        assert not auth._pending
    finally:
        db.conn.close()


@pytest.mark.asyncio
async def test_disabled_tools_recovery_uses_real_confirmation_and_never_calls_model(
    tmp_path, monkeypatch,
):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    sent = []

    async def send_msg(message):
        sent.append(str(message))
        return {"message_id": 700 + len(sent)}

    async def member_info(user_id):
        return {"role": "admin" if user_id in {7, 99} else "member", "user_id": user_id}

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        group_path=tmp_path,
        db=db,
        send_msg=send_msg,
        delete_msg=AsyncMock(),
        get_group_member_info=member_info,
    )
    service = AIService(group)
    service.enabled = True
    service.tools_enable = False
    manager = SimpleNamespace(
        get_group=lambda *_args, **_kwargs: group,
        get_service=AsyncMock(return_value=service),
    )
    matcher = SimpleNamespace(stop_propagation=lambda: None)
    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})
    monkeypatch.setattr(
        "src.services._ai.model_requests.create_completion",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("不得调用模型")),
    )
    event = source("雪豹，开启工具", user_id=7, message_id=20)
    try:
        assert await group_request(manager, None, event, matcher)
        assert service.tools_enable is False
        assert await auth.respond(source("确认", user_id=7, message_id=21))
        assert service.tools_enable is True
        assert not auth._pending
    finally:
        db.conn.close()
