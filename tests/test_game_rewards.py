from concurrent.futures import ThreadPoolExecutor
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.support.db import GroupDatabase
from src.support.economy_rewards import GameRewardCoordinator


def make_coordinator(tmp_path, *, clock=lambda: 1_800_000_000.0, factory=None):
    return GameRewardCoordinator(
        tmp_path / "economy" / "game_rewards.db",
        group_db_factory=factory or (lambda group_id: GroupDatabase(group_id, data_root=tmp_path)),
        clock=clock,
    )


def balance(tmp_path, group_id, user_id):
    db = GroupDatabase(group_id, data_root=tmp_path)
    try:
        return db.get_balance(user_id=user_id, currency="points")
    finally:
        db.conn.close()


def test_game_rewards_have_per_game_and_five_game_daily_caps(tmp_path):
    coordinator = make_coordinator(tmp_path)
    try:
        for index in range(3):
            result = coordinator.award_game_win(
                bot_id="bot", group_id=123, user_id=7, game="math24", event_id=f"m{index}",
            )
            assert result["awarded"] == 1
        assert coordinator.award_game_win(
            bot_id="bot", group_id=123, user_id=7, game="math24", event_id="m3",
        )["awarded"] == 0
        assert coordinator.award_game_win(
            bot_id="bot", group_id=123, user_id=7, game="turtle_soup", event_id="t1",
        )["awarded"] == 3
        assert coordinator.award_game_win(
            bot_id="bot", group_id=123, user_id=7, game="werewolf", event_id="w1",
        )["awarded"] == 3
        assert coordinator.award_game_win(
            bot_id="bot", group_id=456, user_id=7, game="who_is_spy", event_id="s1",
        )["awarded"] == 2
        assert coordinator.award_game_win(
            bot_id="bot", group_id=456, user_id=7, game="logic_bingo", event_id="b1",
        )["awarded"] == 4
    finally:
        coordinator.conn.close()
    assert balance(tmp_path, 123, 7) == 9
    assert balance(tmp_path, 456, 7) == 6


def test_reward_event_is_idempotent_and_credits_the_winning_group(tmp_path):
    coordinator = make_coordinator(tmp_path)
    try:
        first = coordinator.award_game_win(
            bot_id="bot", group_id=123, user_id=7, game="werewolf", event_id="same",
        )
        second = coordinator.award_game_win(
            bot_id="bot", group_id=999, user_id=7, game="werewolf", event_id="same",
        )
        assert first["awarded"] == 3
        assert second["awarded"] == 3 and second["duplicate"]
    finally:
        coordinator.conn.close()
    assert balance(tmp_path, 123, 7) == 3
    assert balance(tmp_path, 999, 7) == 0


def test_reward_delivery_failure_does_not_consume_quota_and_can_retry(tmp_path):
    calls = {"count": 0}

    def flaky_factory(group_id):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("ledger unavailable")
        return GroupDatabase(group_id, data_root=tmp_path)

    coordinator = make_coordinator(tmp_path, factory=flaky_factory)
    try:
        failed = coordinator.award_game_win(
            bot_id="bot", group_id=123, user_id=7, game="turtle_soup", event_id="retry",
        )
        retried = coordinator.award_game_win(
            bot_id="bot", group_id=123, user_id=7, game="turtle_soup", event_id="retry",
        )
        assert failed["awarded"] == 0
        assert retried["awarded"] == 3 and retried["duplicate"]
    finally:
        coordinator.conn.close()
    assert balance(tmp_path, 123, 7) == 3


def test_startup_recovery_finishes_reserved_reward_without_duplicate(tmp_path):
    coordinator = make_coordinator(tmp_path)
    key = coordinator._idempotency_key("bot", 7, "werewolf", "pending")
    with coordinator.conn:
        coordinator.conn.execute(
            """INSERT INTO game_reward_settlements (
                bot_id, user_id, reward_date, game, event_id, group_id,
                base_amount, awarded_amount, status, idempotency_key
            ) VALUES ('bot', 7, ?, 'werewolf', 'pending', 123, 3, 3, 'reserved', ?)""",
            (coordinator._reward_date(), key),
        )
    try:
        assert coordinator.recover_pending() == 1
        assert coordinator.recover_pending() == 0
    finally:
        coordinator.conn.close()
    assert balance(tmp_path, 123, 7) == 3


def test_concurrent_duplicate_events_do_not_double_award(tmp_path):
    coordinator = make_coordinator(tmp_path)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(
                lambda _: coordinator.award_game_win(
                    bot_id="bot",
                    group_id=123,
                    user_id=7,
                    game="logic_bingo",
                    event_id="concurrent",
                ),
                range(8),
            ))
        assert sum(int(item["awarded"]) for item in results if not item["duplicate"]) == 6
        assert sum(1 for item in results if item["duplicate"]) == 7
    finally:
        coordinator.conn.close()
    assert balance(tmp_path, 123, 7) == 6


def test_reward_date_uses_beijing_calendar_day(tmp_path):
    current = [1_800_000_000.0]
    coordinator = make_coordinator(tmp_path, clock=lambda: current[0])
    try:
        coordinator.award_game_win(
            bot_id="bot", group_id=123, user_id=7, game="math24", event_id="d1",
        )
        current[0] += 24 * 60 * 60
        result = coordinator.award_game_win(
            bot_id="bot", group_id=123, user_id=7, game="math24", event_id="d2",
        )
        assert result["awarded"] == 1
    finally:
        coordinator.conn.close()


def test_farm_harvest_reward_is_once_per_day_across_groups_without_using_game_cap(tmp_path):
    current = [1_800_000_000.0]
    coordinator = make_coordinator(tmp_path, clock=lambda: current[0])
    try:
        first = coordinator.award_farm_harvest(
            bot_id="bot", group_id=123, user_id=7, event_id="farm-1",
        )
        second = coordinator.award_farm_harvest(
            bot_id="bot", group_id=456, user_id=7, event_id="farm-2",
        )
        game = coordinator.award_game_win(
            bot_id="bot", group_id=456, user_id=7, game="logic_bingo", event_id="bingo-1",
        )
        for game_name, event_id, expected in (
            ("logic_bingo", "bingo-2", 6),
            ("who_is_spy", "spy-1", 2),
            ("who_is_spy", "spy-2", 1),
            ("math24", "math-1", 0),
        ):
            result = coordinator.award_game_win(
                bot_id="bot",
                group_id=456,
                user_id=7,
                game=game_name,
                event_id=event_id,
            )
            assert result["awarded"] == expected
        usage = coordinator.usage(bot_id="bot", user_id=7)
        assert first["awarded"] == 3
        assert second["awarded"] == 0
        assert game["awarded"] == 6
        assert usage == {"five_game_total": 15, "farm_harvest": 3}
    finally:
        coordinator.conn.close()
    assert balance(tmp_path, 123, 7) == 3
    assert balance(tmp_path, 456, 7) == 15


def test_pending_farm_reward_keeps_original_reward_date_across_midnight(tmp_path):
    current = [1_800_000_000.0]
    coordinator = make_coordinator(tmp_path, clock=lambda: current[0])
    key = coordinator._idempotency_key("bot", 7, "farm_harvest", "late")
    original_date = coordinator._reward_date()
    with coordinator.conn:
        coordinator.conn.execute(
            """INSERT INTO game_reward_settlements (
                bot_id, user_id, reward_date, game, event_id, group_id,
                base_amount, awarded_amount, status, idempotency_key
            ) VALUES ('bot', 7, ?, 'farm_harvest', 'late', 123, 3, 3, 'reserved', ?)""",
            (original_date, key),
        )
    current[0] += 24 * 60 * 60
    try:
        assert coordinator.recover_pending() == 1
        row = coordinator.conn.execute(
            "SELECT reward_date, status FROM game_reward_settlements WHERE event_id='late'"
        ).fetchone()
        assert row["reward_date"] == original_date
        assert row["status"] == "delivered"
    finally:
        coordinator.conn.close()
    assert balance(tmp_path, 123, 7) == 3


def test_farm_reward_failure_remains_processing_and_recovers(tmp_path):
    calls = {"count": 0}

    def flaky_factory(group_id):
        calls["count"] += 1
        if calls["count"] == 1:
            raise RuntimeError("ledger unavailable")
        return GroupDatabase(group_id, data_root=tmp_path)

    coordinator = make_coordinator(tmp_path, factory=flaky_factory)
    try:
        failed = coordinator.award_farm_harvest(
            bot_id="bot", group_id=123, user_id=7, event_id="processing",
        )
        pending = coordinator.conn.execute(
            "SELECT status FROM game_reward_settlements WHERE event_id='processing'"
        ).fetchone()
        retried = coordinator.award_farm_harvest(
            bot_id="bot", group_id=123, user_id=7, event_id="processing",
        )
        assert failed["reason"] == "delivery_failed"
        assert pending["status"] == "reserved"
        assert retried["awarded"] == 3 and retried["duplicate"]
    finally:
        coordinator.conn.close()
    assert balance(tmp_path, 123, 7) == 3


def test_math_game_awards_question_winner_once(monkeypatch):
    from src.vendors.nonebot_plugin_math_game import math_game

    award = Mock(return_value={"awarded": 1})
    monkeypatch.setattr(math_game, "award_game_win", award)
    monkeypatch.setattr(math_game.nonebot, "get_bot", lambda: SimpleNamespace(self_id=99))
    game = math_game.TwentyFourGame(123, 7)
    game.winner = 8
    assert game._award_winner()["awarded"] == 1
    game._award_winner()
    assert award.call_count == 2
    assert {call.kwargs["event_id"] for call in award.call_args_list} == {game.reward_event_id}
    assert all(call.kwargs["game"] == "math24" for call in award.call_args_list)


def test_solo_turtle_soup_awards_formal_winner(monkeypatch):
    from src.vendors.nonebot_plugin_sp import solo
    from src.vendors.nonebot_plugin_sp.question_bank import Puzzle

    award = Mock(return_value={"awarded": 3})
    monkeypatch.setattr(solo, "award_game_win", award)
    monkeypatch.setattr(solo.nonebot, "get_bot", lambda: SimpleNamespace(self_id=99))
    game = solo.SoloTurtleSoupGame(123, 7, "99", request_id=12)
    game.puzzle = Puzzle(
        id="p", title="题", surface="面", bottom="底", hints=(), sources=(),
    )
    game.winner = 8
    game.send = AsyncMock()
    asyncio.run(game.finish_game("猜中"))
    kwargs = award.call_args.kwargs
    assert kwargs["bot_id"] == "99"
    assert kwargs["group_id"] == 123
    assert kwargs["user_id"] == 8
    assert kwargs["game"] == "turtle_soup"
