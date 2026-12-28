import asyncio
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services import personal_center
from src.services.sign_in import SignInService
from src.support.achievements import ACHIEVEMENTS_BY_ID


def sample_center():
    return personal_center.PersonalCenterData(
        user_id=7,
        display_name="唐豪瑟",
        points=128,
        affinity_score=72,
        affinity_name="亲近",
        achievement_unlocked=14,
        achievement_total=40,
        games_total=36,
        games_won=16,
        chat_count=245,
        signed_today=True,
        farm={
            "registered": True,
            "level": 7,
            "coins": 2480,
            "plots": 8,
            "planted": 5,
            "mature": 3,
            "growing": 2,
        },
        recent_achievements=(
            ACHIEVEMENTS_BY_ID["snow_leopard_friend"],
            ACHIEVEMENTS_BY_ID["winner_10"],
            ACHIEVEMENTS_BY_ID["white_wolf_king_bomb"],
        ),
        recent_game={
            "game": "werewolf",
            "mode": "标准模式",
            "player_count": 11,
            "result": {"winner": "雪豹阵营"},
        },
    )


def test_personal_center_renders_fast_local_jpeg():
    content = personal_center.render_personal_center(sample_center())
    image = Image.open(BytesIO(content))

    assert content.startswith(b"\xff\xd8")
    assert image.size == (960, 1160)
    assert image.convert("RGB").getbbox() is not None


def test_achievement_center_renders_as_separate_image(monkeypatch):
    monkeypatch.setattr(
        personal_center,
        "_achievement_data",
        lambda _user_id: {
            "unlocked_ids": {"snow_leopard_friend", "winner_10"},
            "unlocked_count": 2,
            "recent": (
                ACHIEVEMENTS_BY_ID["snow_leopard_friend"],
                ACHIEVEMENTS_BY_ID["winner_10"],
            ),
            "counters": {"chat_count": 5, "games_total": 8, "games_won": 4},
            "categories": {"互动": (3, 2), "狼人杀": (12, 1)},
        },
    )

    content = personal_center.render_achievement_center(
        user_id=7,
        display_name="唐豪瑟",
    )
    image = Image.open(BytesIO(content))

    assert content.startswith(b"\xff\xd8")
    assert image.size == (920, 1220)


def test_personal_center_flow_number_three_opens_achievement_image(monkeypatch):
    current = object.__new__(SignInService)
    current.group = SimpleNamespace(
        group_id=123,
        self_id=99,
        send_msg=AsyncMock(),
    )
    event = SimpleNamespace(
        group_id=123,
        self_id=99,
        user_id=7,
        sender=SimpleNamespace(card="唐豪瑟", nickname="唐豪瑟"),
    )
    monkeypatch.setattr(
        "src.services.sign_in.collect_personal_center_data",
        lambda **kwargs: sample_center(),
    )
    monkeypatch.setattr(
        "src.services.sign_in.render_personal_center",
        lambda data: b"personal-center",
    )
    monkeypatch.setattr(
        "src.services.sign_in.render_achievement_center",
        lambda **kwargs: b"achievement-center",
    )
    monkeypatch.setattr(
        "src.services.sign_in.wait_for_scoped",
        AsyncMock(return_value="3"),
    )

    asyncio.run(current.show_personal_center(event))

    assert current.group.send_msg.await_count == 2


def test_sign_in_when_already_signed_only_sends_personal_center(monkeypatch):
    current = object.__new__(SignInService)
    current._config = {"enabled": True}
    current.group = SimpleNamespace(
        group_id=123,
        self_id=99,
        db=SimpleNamespace(has_sign_in=lambda **kwargs: True),
        send_msg=AsyncMock(),
    )
    event = SimpleNamespace(
        group_id=123,
        self_id=99,
        user_id=7,
        sender=SimpleNamespace(card="唐豪瑟", nickname="唐豪瑟"),
    )
    monkeypatch.setattr(
        "src.services.sign_in.collect_personal_center_data",
        lambda **kwargs: sample_center(),
    )
    monkeypatch.setattr(
        "src.services.sign_in.render_personal_center",
        lambda data: b"personal-center",
    )
    monkeypatch.setattr(
        "src.services.sign_in.wait_for_scoped",
        AsyncMock(return_value=None),
    )

    asyncio.run(current.sign_in(event))

    assert current.group.send_msg.await_count == 1
