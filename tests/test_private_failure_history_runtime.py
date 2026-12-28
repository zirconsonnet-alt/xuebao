from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from nonebot.adapters.onebot.v11 import Message

from src.services._ai import api_runtime
from src.services._ai.assistant import PrivateAIAssistant


class MemoryStore:
    def recent_turns(self, *_args, **_kwargs):
        return []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "failure_text",
    [
        "对话服务暂时不可用，请稍后再试。",
        "这次没能完整读取图片，请重新发送原图。",
    ],
)
async def test_private_failure_reply_is_sent_without_polluting_history(
    monkeypatch, failure_text
):
    assistant = object.__new__(PrivateAIAssistant)
    assistant.server_id = 123
    assistant.server_type = "private"
    assistant.bot_self_id = "99"
    assistant.msg_list = []
    assistant._history_scope = lambda: ("99", "123")
    assistant._restore_private_history = Mock()
    assistant.add_message = Mock(side_effect=lambda item: assistant.msg_list.append(item))
    assistant._persist_private_turn = Mock()
    assistant.call_api = AsyncMock(return_value=failure_text)
    assistant.send = AsyncMock(return_value={"message_id": 1})
    assistant._get_runtime_bot = Mock(return_value=None)
    assistant._get_service_manager = Mock(return_value=None)

    monkeypatch.setattr(
        "src.services._memory.runtime.get_memory_db",
        lambda: MemoryStore(),
    )
    monkeypatch.setattr(
        "src.services._memory.runtime.maybe_update_summary",
        AsyncMock(),
    )
    monkeypatch.setattr(
        "src.services._memory.runtime.inject_memory_messages",
        Mock(),
    )
    participation = Mock()
    monkeypatch.setattr(
        "src.services._memory.runtime.record_participation",
        participation,
    )
    interaction = Mock(return_value=[])
    monkeypatch.setattr(
        "src.support.achievements.record_chat_interaction",
        interaction,
    )

    event = SimpleNamespace(
        message_id=456,
        user_id=123,
        self_id=99,
        group_id=None,
        message_type="private",
        reply=None,
        get_message=lambda: Message("你好"),
    )

    await assistant.reply(event)

    assert api_runtime.is_fixed_failure_reply(failure_text)
    assistant.send.assert_awaited_once_with(failure_text)
    assistant._persist_private_turn.assert_called_once()
    assert assistant._persist_private_turn.call_args.args[:2] == ("user", "你好")
    interaction.assert_not_called()
    participation.assert_not_called()
