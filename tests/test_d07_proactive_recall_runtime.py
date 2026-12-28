import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from operation_helpers import source
from src.services.operations import recall
from src.support import authorization as auth


@pytest.fixture
def recall_group(monkeypatch):
    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})
    return SimpleNamespace(
        group_id=123,
        send_msg=AsyncMock(side_effect=[{"message_id": n} for n in range(500, 540)]),
        delete_msg=AsyncMock(),
        get_group_member_info=AsyncMock(return_value={"role": "member"}),
    )


def _reply(*, user_id, message_id, text="原消息", message=None):
    return SimpleNamespace(
        message_id=message_id,
        sender=SimpleNamespace(user_id=user_id),
        message=message if message is not None else Message(text),
    )


@pytest.mark.asyncio
async def test_recall_own_message_requires_confirmation_and_runs_once(recall_group):
    event = source("撤回这条", user_id=456, message_id=12)
    event.reply = _reply(user_id=456, message_id=77)
    result = await recall(recall_group, event)
    assert result["pending"] is True
    recall_group.delete_msg.assert_not_awaited()
    assert "撤回消息" in str(recall_group.send_msg.await_args.args[0])

    assert await auth.respond(source("确认", user_id=456, message_id=13))
    deleted = [call.args[0] for call in recall_group.delete_msg.await_args_list]
    assert deleted.count(77) == 1
    assert not await auth.respond(source("确认", user_id=456, message_id=14))
    deleted = [call.args[0] for call in recall_group.delete_msg.await_args_list]
    assert deleted.count(77) == 1


@pytest.mark.asyncio
async def test_recall_bot_message_requires_mentioning_requester(recall_group):
    event = source("撤回这条", user_id=456, message_id=12)
    event.reply = _reply(
        user_id=99,
        message_id=78,
        message=Message("给群友的回复"),
    )
    result = await recall(recall_group, event)
    assert "仅可撤回" in str(recall_group.send_msg.await_args.args[0])
    assert not auth.candidates(event)
    recall_group.delete_msg.assert_not_awaited()

    event2 = source("撤回这条", user_id=456, message_id=15)
    event2.reply = _reply(
        user_id=99,
        message_id=79,
        message=Message(MessageSegment.at(456)) + Message("给求助者的回复"),
    )
    result2 = await recall(recall_group, event2)
    assert result2["pending"] is True
    assert await auth.respond(source("确认", user_id=456, message_id=16))
    deleted = [call.args[0] for call in recall_group.delete_msg.await_args_list]
    assert deleted.count(79) == 1


@pytest.mark.asyncio
async def test_recall_other_message_requires_admin_and_rechecks_before_delete(recall_group):
    event = source("撤回这条", user_id=456, message_id=12)
    event.reply = _reply(user_id=8, message_id=80)
    result = await recall(recall_group, event)
    assert not auth.candidates(event)
    assert "仅可撤回" in str(recall_group.send_msg.await_args.args[0])
    recall_group.delete_msg.assert_not_awaited()

    recall_group.get_group_member_info.return_value = {"role": "admin"}
    event2 = source("撤回这条", user_id=456, message_id=13)
    event2.reply = _reply(user_id=8, message_id=81)
    result2 = await recall(recall_group, event2)
    assert result2["pending"] is True
    plan = next(iter(auth._pending.values()))
    recall_group.get_group_member_info.return_value = {"role": "member"}
    changed = await plan.execute()
    assert "权限已变化" in changed["message"]
    recall_group.delete_msg.assert_not_awaited()


@pytest.mark.asyncio
async def test_recall_requires_quote_and_reports_platform_failure(recall_group):
    no_reply = source("撤回这条", user_id=456, message_id=12)
    await recall(recall_group, no_reply)
    assert "请引用" in str(recall_group.send_msg.await_args.args[0])

    event = source("撤回这条", user_id=456, message_id=13)
    event.reply = _reply(user_id=456, message_id=82)
    await recall(recall_group, event)
    recall_group.delete_msg.side_effect = RuntimeError("platform rejected")
    with pytest.raises(RuntimeError, match="platform rejected"):
        await asyncio.wait_for(auth.respond(
            source("确认", user_id=456, message_id=14),
        ), timeout=1)
