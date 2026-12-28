from types import SimpleNamespace

from src.vendors.nonebot_plugin_werewolf.enum import Kind, Role
from src.vendors.nonebot_plugin_werewolf.scoring import format_scoreboard, score_game


class ScorePlayer:
    def __init__(self, player_id, seat, name, role, kind):
        self.id = player_id
        self.seat = seat
        self.name = name
        self.role = role
        self.kind = kind
        self.dead = False
        self.death_cause = None

    @property
    def display_name(self):
        return f'{self.seat}.{self.name}'


def target(player):
    return {
        'id': player.id,
        'name': player.name,
        'seat': player.seat,
        'dead_before': False,
        'dead_after': True,
    }


def test_score_game_rewards_verified_seer_information_and_exile():
    seer = ScorePlayer(1, 1, '预言家', Role.SEER, Kind.VILLAGER)
    wolf = ScorePlayer(2, 2, '狼人', Role.WEREWOLF, Kind.WEREWOLF)
    manager = SimpleNamespace(
        all_players=[seer, wolf],
        action_records=[
            {
                'round_id': 1,
                'player_id': seer.id,
                'action_type': 'predict',
                'success': True,
                'targets': [target(wolf)],
            },
            {
                'round_id': 2,
                'player_id': seer.id,
                'action_type': 'vote_at_day',
                'success': True,
                'targets': [target(wolf)],
            },
        ],
        vote_results=[{
            'round_id': 2,
            'target_id': wolf.id,
            'eliminated': True,
        }],
    )

    results = score_game(manager, [seer])

    assert results[0].player is seer
    assert results[0].score == 66
    assert results[0].positive_tags == ['查验狼人', '参与放逐敌对阵营']


def test_score_game_penalizes_same_camp_exile_and_invalid_attempts():
    voter = ScorePlayer(1, 1, '好人', Role.VILLAGER, Kind.VILLAGER)
    target_player = ScorePlayer(2, 2, '好人二', Role.VILLAGER, Kind.VILLAGER)
    manager = SimpleNamespace(
        all_players=[voter, target_player],
        action_records=[
            {
                'round_id': 1,
                'player_id': voter.id,
                'action_type': 'vote_at_day',
                'success': True,
                'targets': [target(target_player)],
            },
            {
                'round_id': 1,
                'player_id': voter.id,
                'action_type': 'invalid',
                'success': False,
                'targets': [],
            },
        ],
        vote_results=[{
            'round_id': 1,
            'target_id': target_player.id,
            'eliminated': True,
        }],
    )

    results = score_game(manager, [])

    voter_score = next(item for item in results if item.player is voter)
    assert voter_score.score == 41
    assert voter_score.negative_tags == ['误放逐同阵营']


def test_scoreboard_is_sorted_and_keeps_role_context():
    first = ScorePlayer(1, 1, '甲', Role.SEER, Kind.VILLAGER)
    second = ScorePlayer(2, 2, '乙', Role.WEREWOLF, Kind.WEREWOLF)
    manager = SimpleNamespace(
        all_players=[second, first],
        action_records=[],
        vote_results=[],
    )

    message = format_scoreboard(score_game(manager, [first]))

    assert message.startswith('📊 本局评分')
    assert '1.甲（🔮 训豹师(预言家)）' in message
    assert '2.乙（🥷 猎豹人(狼人)）' in message
