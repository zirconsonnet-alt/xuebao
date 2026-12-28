import asyncio
from datetime import datetime
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.services.sign_in import SignInService, SignInUseCase
from src.support.affinity import (
    affinity_level,
    apply_affinity_multiplier,
    format_affinity_value,
)
from src.support.db import GroupDatabase


def test_affinity_multiplier_uses_confirmed_five_tiers():
    assert apply_affinity_multiplier(10, 0) == 8
    assert apply_affinity_multiplier(10, 19) == 8
    assert apply_affinity_multiplier(10, 20) == 9
    assert apply_affinity_multiplier(10, 39) == 9
    assert apply_affinity_multiplier(10, 40) == 10
    assert apply_affinity_multiplier(10, 59) == 10
    assert apply_affinity_multiplier(10, 60) == 11
    assert apply_affinity_multiplier(10, 79) == 11
    assert apply_affinity_multiplier(10, 80) == 12
    assert apply_affinity_multiplier(10, 100) == 12


def test_affinity_multiplier_rounds_half_up():
    assert apply_affinity_multiplier(1, 19) == 1
    assert apply_affinity_multiplier(5, 29) == 5
    assert apply_affinity_multiplier(5, 79) == 6


def test_affinity_levels_and_formatting_cover_boundaries():
    assert affinity_level(0).name == "冷淡"
    assert affinity_level(39).sign_in_percent == 90
    assert affinity_level(40).name == "熟悉"
    assert affinity_level(100).sign_in_percent == 120
    assert format_affinity_value(85) == "85/100（信赖，签到 120%）"


def test_affinity_is_isolated_per_group_and_daily_interaction_is_idempotent(tmp_path):
    first_group = GroupDatabase(group_id=101, data_root=tmp_path)
    second_group = GroupDatabase(group_id=202, data_root=tmp_path)
    try:
        assert first_group.get_affinity_score(user_id=7) == 50
        score, granted = first_group.grant_daily_interaction_affinity(
            user_id=7,
            event_date="2026-11-20",
        )
        assert (score, granted) == (51, True)

        duplicate_score, duplicate = first_group.grant_daily_interaction_affinity(
            user_id=7,
            event_date="2026-11-20",
        )
        assert (duplicate_score, duplicate) == (51, False)
        assert second_group.get_affinity_score(user_id=7) == 50

        next_day_score, next_day = first_group.grant_daily_interaction_affinity(
            user_id=7,
            event_date="2026-11-21",
        )
        assert (next_day_score, next_day) == (52, True)
    finally:
        first_group.conn.close()
        second_group.conn.close()


def test_admin_affinity_set_is_clamped_and_persisted(tmp_path):
    db = GroupDatabase(group_id=101, data_root=tmp_path)
    try:
        assert db.set_affinity_score(user_id=7, score=88) == 88
        assert db.get_affinity_score(user_id=7) == 88
        assert db.set_affinity_score(user_id=7, score=-10) == 0
        assert db.set_affinity_score(user_id=7, score=140) == 100
    finally:
        db.conn.close()


def test_sign_in_is_the_only_reward_adjusted_by_affinity(tmp_path):
    db = GroupDatabase(group_id=101, data_root=tmp_path)
    try:
        db.set_affinity_score(user_id=7, score=80)
        use_case = SignInUseCase(points_sampler=lambda: 10)

        result = use_case.execute(
            db=db,
            group_id=101,
            user_id=7,
            now=datetime(2026, 11, 20, 9, 0, 0),
        )

        assert result.base_points == 10
        assert result.affinity_score == 80
        assert result.sign_in_percent == 120
        assert result.awarded_points == 12
        assert result.points_balance == 12
    finally:
        db.conn.close()


def test_admin_affinity_command_accepts_at_target_and_score(tmp_path):
    db = GroupDatabase(group_id=101, data_root=tmp_path)
    service = object.__new__(SignInService)
    service.group = SimpleNamespace(
        db=db,
        send_msg=AsyncMock(),
    )
    event = SimpleNamespace(user_id=1)
    arg = Message(MessageSegment.at(7) + " 88")
    try:
        asyncio.run(service.set_affinity(event, arg))
        assert db.get_affinity_score(user_id=7) == 88
        response = service.group.send_msg.await_args.args[0]
        assert "88/100" in response
        assert "签到 120%" in response
    finally:
        db.conn.close()
