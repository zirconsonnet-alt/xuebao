from types import SimpleNamespace

from src.support import achievements as global_achievements
from src.vendors.nonebot_plugin_werewolf import achievements as werewolf_achievements
from src.vendors.nonebot_plugin_werewolf.enum import Kind, Mode, Role


class AchievementPlayer:
    def __init__(
        self,
        player_id,
        seat,
        name,
        role,
        kind,
        *,
        is_ai=False,
    ):
        self.id = player_id
        self.seat = seat
        self.name = name
        self.role = role
        self.kind = kind
        self.is_ai = is_ai
        self.dead = False
        self.death_cause = None

    @property
    def display_name(self):
        return f'{self.seat}.{self.name}'


def _target(player, *, dead_before=False, dead_after=True):
    return {
        'id': player.id,
        'name': player.name,
        'seat': player.seat,
        'dead_before': dead_before,
        'dead_after': dead_after,
    }


def test_standard_game_unlocks_milestones_and_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(
        global_achievements,
        'ACHIEVEMENT_DB_PATH',
        tmp_path / 'achievements.db',
    )
    player = AchievementPlayer(1, 1, '玩家', Role.VILLAGER, Kind.VILLAGER)
    manager = SimpleNamespace(
        all_players=[player],
        action_records=[],
        vote_results=[],
    )

    unlocks = werewolf_achievements.settle_achievements(
        manager,
        [player],
        mode=Mode.STANDARD.value,
        game_id='game-1',
    )
    names = {unlock.achievement.name for unlock in unlocks}
    assert {'初入豹群', '首胜'} <= names

    repeated = werewolf_achievements.settle_achievements(
        manager,
        [player],
        mode=Mode.STANDARD.value,
        game_id='game-2',
    )
    assert repeated == []
    store = global_achievements.AchievementStore()
    try:
        assert store.get_progress(player.id, 'games_total') == 2
        assert store.get_progress(player.id, 'games_won') == 2
    finally:
        store.close()


def test_role_event_achievement_unlocks_from_actual_action(tmp_path, monkeypatch):
    monkeypatch.setattr(
        global_achievements,
        'ACHIEVEMENT_DB_PATH',
        tmp_path / 'achievements.db',
    )
    hunter = AchievementPlayer(1, 1, '猎人', Role.HUNTER, Kind.VILLAGER)
    wolf = AchievementPlayer(2, 2, '狼人', Role.WEREWOLF, Kind.WEREWOLF)
    wolf.dead = True
    wolf.death_cause = 'shot'
    manager = SimpleNamespace(
        all_players=[hunter, wolf],
        action_records=[{
            'player_id': hunter.id,
            'action_type': 'shoot_at_day',
            'success': True,
            'targets': [_target(wolf)],
        }],
        vote_results=[],
    )

    unlocks = werewolf_achievements.settle_achievements(
        manager,
        [hunter],
        mode=Mode.STANDARD.value,
    )
    assert any(
        unlock.achievement.name == '枪响狼倒'
        for unlock in unlocks
    )
    assert global_achievements.has_achievement_title(hunter.id, '枪响狼倒')


def test_non_standard_mode_does_not_write_achievements(tmp_path, monkeypatch):
    monkeypatch.setattr(
        global_achievements,
        'ACHIEVEMENT_DB_PATH',
        tmp_path / 'achievements.db',
    )
    player = AchievementPlayer(1, 1, '玩家', Role.VILLAGER, Kind.VILLAGER)
    manager = SimpleNamespace(
        all_players=[player],
        action_records=[],
        vote_results=[],
    )

    assert werewolf_achievements.settle_achievements(
        manager,
        [player],
        mode=Mode.SUPER_HUNTER.value,
    ) == []


def test_achievement_profile_reports_progress(tmp_path, monkeypatch):
    monkeypatch.setattr(
        global_achievements,
        'ACHIEVEMENT_DB_PATH',
        tmp_path / 'achievements.db',
    )
    player = AchievementPlayer(1, 1, '玩家', Role.VILLAGER, Kind.VILLAGER)
    manager = SimpleNamespace(
        all_players=[player],
        action_records=[],
        vote_results=[],
    )
    werewolf_achievements.settle_achievements(
        manager,
        [player],
        mode=Mode.STANDARD.value,
    )

    profile = global_achievements.format_achievement_profile(player.id)

    assert '🏆 雪豹成就' in profile
    assert '游戏：1 局；胜场：1' in profile
    assert '初入豹群' in profile
