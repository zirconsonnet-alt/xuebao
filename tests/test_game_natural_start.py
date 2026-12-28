import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import nonebot

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()

from src.services import math_game, sp, werewolf
from src.support.core import tool_registry


def test_game_start_and_help_tools_are_registered():
    expected = {
        werewolf.WerewolfService: {"start_werewolf_game", "show_werewolf_help"},
        math_game.MathGameService: {"start_math24_game", "show_math24_help"},
        sp.TurtleSoupService: {"show_turtle_soup_help"},
    }
    for service_cls, names in expected.items():
        registered = {
            meta["name"]
            for attr in dir(service_cls)
            if (method := getattr(service_cls, attr, None))
            and (meta := getattr(method, "__ai_tool__", None))
        }
        assert names <= registered


def test_math_natural_start_reuses_existing_game_flow(monkeypatch):
    created = []
    started = []

    class Manager:
        def is_player_in_game(self, user_id): return False
        def is_group_in_game(self, group_id): return False
        def add_group(self, group_id): return True
        def add_player(self, group_id, user_id): return True

    class Game:
        def __init__(self, group_id, user_id):
            self.group_id = group_id
            self.user_id = user_id

        async def start_game(self):
            started.append("normal")

        async def start_long_game(self):
            started.append("long")

    def create_task(coro):
        created.append(coro)
        coro.close()
        return SimpleNamespace()

    monkeypatch.setattr(math_game, "PlayerManager", Manager)
    monkeypatch.setattr(math_game, "TwentyFourGame", Game)
    monkeypatch.setattr(math_game.asyncio, "create_task", create_task)
    service = object.__new__(math_game.MathGameService)
    service._config = {"enabled": True}
    service.group = SimpleNamespace(send_msg=AsyncMock())
    result = asyncio.run(service.start_math24_core(7, 123, mode="long"))
    assert result["success"]
    assert len(created) == 1


def test_werewolf_natural_start_spawns_the_existing_configuration_flow(monkeypatch):
    created = []

    class Handler:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

        async def _start_game(self):
            return None

    def create_task(coro):
        created.append(coro)
        coro.close()
        return SimpleNamespace()

    monkeypatch.setattr(werewolf, "_WerewolfCommandHandler", Handler)
    monkeypatch.setattr(werewolf.asyncio, "create_task", create_task)
    service = object.__new__(werewolf.WerewolfService)
    service._config = {"enabled": True}
    service.group = SimpleNamespace(db=object(), send_msg=AsyncMock())
    result = asyncio.run(service.start_werewolf_core(
        user_id=7,
        group_id=123,
        self_id=99,
        message_id=1,
        message="雪豹开狼人杀",
    ))
    assert result["success"]
    assert len(created) == 1


def test_friend_password_tool_is_available_to_ai():
    from src.services.friend_verification import register_friend_verification

    register_friend_verification()
    tool = tool_registry.get_tool("get_friend_verification_password")
    assert tool is not None
    assert "密码" in tool.description
