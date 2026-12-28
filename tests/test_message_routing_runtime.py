import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai import command_history
from src.services import menu_navigation


class Conversation:
    def __init__(self):
        self.tasks = []
        self.summoned = []

    def clock(self):
        return 100.0

    def summon(self, user_id, message_id, *, direct=True):
        self.summoned.append((user_id, message_id))
        self.direct = getattr(self, "direct", []) + [direct]

    def observe(self, event, *, effective):
        return {"message_id": event.message_id, "effective": effective}

    def save(self, key, value):
        return None


def command_event(message_id=10):
    return SimpleNamespace(
        self_id=99,
        group_id=123,
        user_id=7,
        message_id=message_id,
        get_message=lambda: Message("/帮助"),
    )


def test_command_interaction_opens_window_and_closes_existing_menu(monkeypatch):
    conversation = Conversation()
    matcher = SimpleNamespace(state={})
    closed = []
    monkeypatch.setattr(command_history, "_state", lambda *args: conversation)
    monkeypatch.setattr(
        menu_navigation,
        "cancel_active_menu",
        lambda **kwargs: closed.append(kwargs),
    )

    asyncio.run(
        command_history.before_command(
            matcher,
            command_event(),
            {},
        )
    )

    assert conversation.summoned == [(7, 10)]
    assert conversation.direct == [False]
    assert closed == [{"self_id": 99, "group_id": 123, "user_id": 7}]


def test_menu_response_prioritizes_numbers_and_help_without_consuming_chat():
    assert menu_navigation.is_menu_response("1")
    assert menu_navigation.is_menu_response("1help")
    assert menu_navigation.is_menu_response("1 HELP")
    assert menu_navigation.is_menu_response("返回")
    assert not menu_navigation.is_menu_response("雪豹你好")
    assert not menu_navigation.is_menu_response("/点歌 晴天")
    assert menu_navigation.is_menu_response("随便说点什么", arguments=True)


def test_submit_request_coalesces_stop_propagation(monkeypatch):
    from nonebot.adapters.onebot.v11 import GroupMessageEvent
    from src.services import local_interactions
    from src.services._meme_library import automatic

    event = GroupMessageEvent(
        time=0,
        self_id=99,
        post_type="message",
        message_type="group",
        sub_type="normal",
        user_id=7,
        group_id=123,
        message_id=42,
        message=Message("本群禁用这张表情"),
        raw_message="本群禁用这张表情",
        font=0,
        sender={"user_id": 7, "nickname": "测试", "role": "member"},
    )
    matcher = Mock()

    async def control(manager, event, stop_guard, value):
        stop_guard.stop_propagation()
        return True

    monkeypatch.setattr(automatic, "control", control)

    assert asyncio.run(local_interactions.submit_request(SimpleNamespace(), None, event, matcher))
    matcher.stop_propagation.assert_called_once()
