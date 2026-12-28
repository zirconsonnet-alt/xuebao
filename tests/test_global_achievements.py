import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from src.support import achievements
from src.support.db import GroupDatabase


def use_temp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(
        achievements,
        'ACHIEVEMENT_DB_PATH',
        tmp_path / 'achievements.db',
    )


def test_first_chat_unlocks_snow_leopard_friend(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)

    unlocks = achievements.record_chat_interaction(1001)
    repeated = achievements.record_chat_interaction(1001)

    assert [item.achievement.name for item in unlocks] == ['雪豹之友']
    assert repeated == []


def test_achievement_reward_uses_rarity_and_first_unlock_group(
    monkeypatch,
    tmp_path,
):
    use_temp_db(monkeypatch, tmp_path)
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    group = SimpleNamespace(db=db)
    from src.services.registry import service_manager

    monkeypatch.setattr(
        service_manager,
        "get_group",
        lambda group_id: group,
    )
    try:
        unlocks = achievements.record_chat_interaction(
            1001,
            group_id=123,
        )
        repeated = achievements.record_chat_interaction(
            1001,
            group_id=123,
        )

        assert len(unlocks) == 1
        assert unlocks[0].achievement.rarity.name == "普通"
        assert unlocks[0].reward_points == 5
        assert db.get_balance(user_id=1001, currency="points") == 5
        assert repeated == []
        assert db.get_balance(user_id=1001, currency="points") == 5
    finally:
        db.conn.close()


def test_every_achievement_has_a_confirmed_rarity():
    assert set(achievements.ACHIEVEMENTS_BY_ID) == set(
        achievements.ACHIEVEMENT_RARITY_BY_ID
    )
    assert {
        rarity.name: rarity.points
        for rarity in achievements.ACHIEVEMENT_RARITIES.values()
    } == {
        "普通": 5,
        "稀有": 10,
        "史诗": 20,
        "传说": 40,
    }


def test_legacy_achievement_is_not_backfilled(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    store = achievements.AchievementStore()
    with store.conn:
        store.conn.execute(
            """
            INSERT INTO achievement_unlocks (
                user_id, achievement_id, unlocked_at, game_id
            ) VALUES (?, ?, ?, ?)
            """,
            (1001, "snow_leopard_friend", "2026-01-01", ""),
        )
    store.close()

    db = GroupDatabase(group_id=123, data_root=tmp_path)
    group = SimpleNamespace(db=db)
    from src.services.registry import service_manager

    monkeypatch.setattr(
        service_manager,
        "get_group",
        lambda group_id: group,
    )
    try:
        unlocks = achievements.record_chat_interaction(
            1001,
            group_id=123,
        )
        assert unlocks == []
        assert db.get_balance(user_id=1001, currency="points") == 0
    finally:
        db.conn.close()


def test_all_four_games_unlock_global_milestone(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)

    all_unlocks = []
    for game in ('werewolf', 'math24', 'turtle_soup', 'who_is_spy'):
        all_unlocks.extend(achievements.record_game_result(
            1001,
            game,
            won=True,
            game_id=game,
        ))

    names = {item.achievement.name for item in all_unlocks}
    assert '初入豹群' in names
    assert '首胜' in names
    assert '四艺俱全' in names


def test_global_profile_contains_all_game_progress(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    achievements.record_chat_interaction(1001)
    achievements.record_game_result(1001, 'math24', won=True)
    achievements.record_game_result(1001, 'turtle_soup', won=True)
    achievements.record_game_result(1001, 'who_is_spy', won=False)

    profile = achievements.format_achievement_profile(1001, '测试玩家')

    assert '🏆 雪豹成就 · 测试玩家' in profile
    assert '交流：1 次；游戏：3 局；胜场：2' in profile
    assert '24点：1；海龟汤：1；谁是卧底：0' in profile


def test_who_is_spy_winner_reports_global_achievements(monkeypatch, tmp_path):
    use_temp_db(monkeypatch, tmp_path)
    from src.services import who_is_spy

    game = who_is_spy.build_game(
        123,
        999,
        1,
        3,
        {1: '甲', 2: '乙'},
        ai_count=1,
    )
    ai_player = next(iter(game.ai_players))
    game.roles = {1: 'spy', 2: 'civilian', ai_player: 'civilian'}
    game.civilian_word = '苹果'
    game.spy_word = '梨'
    game.event_id = 'spy-1'
    send_group = AsyncMock()
    monkeypatch.setattr(who_is_spy, 'send_group', send_group)
    monkeypatch.setattr(who_is_spy, 'award_game_win', Mock())

    asyncio.run(who_is_spy.finish_with_winner(game, 'spy'))

    assert send_group.await_count == 2
    achievement_message = str(send_group.await_args_list[-1].args[1])
    assert '🏆 新成就' in achievement_message
    assert '潜伏成功' in achievement_message
