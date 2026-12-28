import asyncio
import inspect
import time
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
import nonebot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()

from src.vendors.nonebot_plugin_math_game.math_game import (
    PlayerManager,
    TwentyFourGame,
    get_math24_game_context,
)


def event(text, *, user_id=7, group_id=123, message_id=1):
    return GroupMessageEvent(
        time=0,
        self_id=99,
        post_type="message",
        message_type="group",
        sub_type="normal",
        user_id=user_id,
        group_id=group_id,
        message_id=message_id,
        message=Message(text),
        raw_message=text,
        font=0,
        sender={"user_id": user_id, "nickname": "群友"},
    )


@pytest.mark.parametrize(
    "text",
    [
        "5*3*(4-1)",
        "（5+3）*（4-1）",
        "五乘三乘（四减一）",
        "24 / (3 + 1)",
    ],
)
def test_math_expression_candidate_accepts_arithmetic(text):
    assert TwentyFourGame.is_expression_candidate(text)


@pytest.mark.parametrize(
    "text",
    [
        "雪豹，这题你自己会做吗？",
        "我算不出来",
        "答案是24吗",
        "5 3 4 1",
        "雪豹 5*3*(4-1)",
        "(__import__('os'))",
    ],
)
def test_math_expression_candidate_rejects_chat_and_code(text):
    assert not TwentyFourGame.is_expression_candidate(text)


def test_math_expression_uses_exact_numbers_and_rejects_python_syntax():
    game = TwentyFourGame(123, 7)
    game.numbers = [1, 5, 3, 4]

    result, valid = game.is_valid_expression("（5+3）*（4-1）")
    assert result == 24
    assert valid

    result, valid = game.is_valid_expression("(5-4-1)*3")
    assert result == 0
    assert valid

    result, valid = game.is_valid_expression("2**10")
    assert result is None
    assert not valid


def test_game_expression_rule_passes_chat_to_other_handlers():
    game = TwentyFourGame(123, 7)

    async def check(text, **kwargs):
        rule = game.expression_checker()
        result = rule(
            SimpleNamespace(self_id=99),
            event(text, **kwargs),
            {},
        )
        if inspect.isawaitable(result):
            result = await result
        return result

    assert asyncio.run(check("（5+3）*（4-1）"))
    assert not asyncio.run(check("雪豹，这题你自己会做吗？"))
    assert not asyncio.run(check("5*3*(4-1)", group_id=456))


def test_active_game_context_is_available_without_exposing_solution():
    manager = PlayerManager()
    game = TwentyFourGame(123, 7)
    game.numbers = [1, 5, 3, 4]
    game.times = 2
    game.started_at = time.time() - 20
    game.last_attempt = {
        "user_id": 7,
        "expression": "5*3*(4-1)",
        "result": 45,
        "valid_expression": True,
    }
    manager.register_game(game)
    try:
        context = get_math24_game_context(123)
    finally:
        manager.remove_player(123, 7)

    assert context["numbers"] == [1, 5, 3, 4]
    assert context["remaining_tries"] == 2
    assert 35 <= context["remaining_seconds"] <= 42
    assert context["last_attempt"]["result"] == 45
    assert "resolution" not in context
