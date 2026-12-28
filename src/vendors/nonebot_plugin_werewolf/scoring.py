"""雪豹杀单局表现评分。"""

from dataclasses import dataclass, field

from .enum import Kind, Role, role_emojis


HIGH_VALUE_ROLES = frozenset({
    Role.SEER,
    Role.WITCH,
    Role.RIDER,
    Role.HUNTER,
    Role.GUARD,
})


@dataclass(slots=True)
class PlayerScore:
    player: object
    score: int
    positive_tags: list[str] = field(default_factory=list)
    negative_tags: list[str] = field(default_factory=list)

    def summary(self) -> str:
        tags = [*self.positive_tags, *self.negative_tags]
        if not tags:
            tags = ['无有效操作']
        return '、'.join(tags[:2])


def _target_state(record, target, players_by_id):
    target_id = target.get('id')
    player = players_by_id.get(target_id)
    if player is None:
        return None
    return {
        'id': player.id,
        'name': player.name,
        'camp': player.kind.value,
        'role': player.role.value,
        'dead': bool(player.dead),
        'death_cause': player.death_cause,
    }


def _vote_eliminated(record, target, vote_results):
    return next(
        (
            result for result in reversed(vote_results)
            if (
                result.get('round_id') == record.get('round_id')
                and result.get('target_id') == target.get('id')
                and result.get('eliminated') is True
            )
        ),
        None,
    )


def _append_tag(tags, text):
    if text and text not in tags:
        tags.append(text)


def score_game(manager, winners) -> list[PlayerScore]:
    """根据程序确认的实际动作结算单局评分。"""
    if manager is None:
        return []
    players_by_id = {
        player.id: player
        for player in manager.all_players
    }
    winner_ids = {player.id for player in winners}
    records_by_player = {}
    for record in getattr(manager, 'action_records', []):
        records_by_player.setdefault(record.get('player_id'), []).append(record)

    results = []
    for player in manager.all_players:
        points = 0
        discipline_penalty = 0
        positive_tags = []
        negative_tags = []
        for record in records_by_player.get(player.id, []):
            action_type = record.get('action_type')
            success = bool(record.get('success'))
            if action_type in {
                'skip_at_before_election',
                'skip_at_election',
                'skip_at_morning',
                'skip_at_dawn',
                'skip_at_day',
                'skip_at_night',
                'skip_at_dusk',
                'raise_hand',
                'chat',
                '发言',
            }:
                continue
            if not success:
                discipline_penalty = min(3, discipline_penalty + 1)
                continue

            targets = record.get('targets') or []
            target_states = [
                state for target in targets
                if (state := _target_state(record, target, players_by_id)) is not None
            ]
            if not target_states:
                if action_type == 'reveal':
                    points += 3
                    _append_tag(positive_tags, '翻牌留场')
                elif action_type == 'buy':
                    points += 3
                    _append_tag(positive_tags, '成功自救')
                continue

            for target, target_state in zip(targets, target_states):
                same_camp = target_state['camp'] == player.kind.value
                role = player.role
                if action_type == 'vote_at_day':
                    eliminated = _vote_eliminated(
                        record,
                        target,
                        getattr(manager, 'vote_results', []),
                    )
                    if eliminated is None:
                        continue
                    if same_camp:
                        points -= 8
                        _append_tag(negative_tags, '误放逐同阵营')
                    else:
                        points += 8
                        _append_tag(positive_tags, '参与放逐敌对阵营')
                elif action_type == 'kill':
                    if target_state['death_cause'] != 'wolf':
                        continue
                    if same_camp:
                        points -= 8
                        _append_tag(negative_tags, '刀中同阵营')
                    else:
                        points += 8 if player.role in HIGH_VALUE_ROLES else 6
                        _append_tag(positive_tags, '夜间击杀敌对目标')
                elif action_type == 'predict':
                    if same_camp:
                        points += 1
                        _append_tag(positive_tags, '查验好人')
                    else:
                        points += 3
                        _append_tag(positive_tags, '查验狼人')
                elif action_type == 'save':
                    if same_camp and target.get('dead_before') and not target.get('dead_after'):
                        points += 6
                        _append_tag(positive_tags, '救下好人')
                    elif not same_camp and target.get('dead_before') and not target.get('dead_after'):
                        points -= 4
                        _append_tag(negative_tags, '救下敌对目标')
                elif action_type == 'poison':
                    if target_state['death_cause'] != 'poison':
                        continue
                    if same_camp:
                        points -= 8
                        _append_tag(negative_tags, '毒中同阵营')
                    else:
                        points += 8
                        _append_tag(positive_tags, '毒中敌对目标')
                elif action_type in {'shoot', 'shoot_at_night', 'shoot_at_day'}:
                    if target_state['death_cause'] != 'shot':
                        continue
                    if same_camp:
                        points -= 8
                        _append_tag(negative_tags, '肘击同阵营')
                    else:
                        points += 8
                        _append_tag(positive_tags, '肘击敌对目标')
                elif action_type == 'battle':
                    if target_state['death_cause'] != 'duel':
                        continue
                    if same_camp:
                        points -= 10
                        _append_tag(negative_tags, '决斗同阵营')
                    else:
                        points += 10
                        _append_tag(positive_tags, '决斗狼人成功')
                elif action_type == 'protect':
                    if target.get('dead_before') and not target.get('dead_after'):
                        if same_camp:
                            points += 8
                            _append_tag(positive_tags, '守护成功')
                        else:
                            points -= 4
                            _append_tag(negative_tags, '守护敌对目标')
                elif action_type == 'explode':
                    if target_state['death_cause'] != 'explode':
                        continue
                    if same_camp:
                        points -= 10
                        _append_tag(negative_tags, '自爆带走同阵营')
                    else:
                        points += 10
                        _append_tag(positive_tags, '自爆带走敌对目标')

        win_bonus = 5 if player.id in winner_ids else 0
        final_score = max(
            0,
            min(100, round(50 + points + win_bonus - discipline_penalty)),
        )
        results.append(PlayerScore(
            player=player,
            score=final_score,
            positive_tags=positive_tags,
            negative_tags=negative_tags,
        ))

    results.sort(key=lambda item: (-item.score, item.player.seat))
    return results


def format_scoreboard(results: list[PlayerScore]) -> str:
    medals = ('🥇', '🥈', '🥉')
    lines = ['📊 本局评分']
    for index, item in enumerate(results):
        marker = medals[index] if index < len(medals) else f'{index + 1}.'
        player = item.player
        lines.append(
            f'{marker}{player.display_name}'
            f'（{role_emojis[player.role]} {player.role.value}）'
            f' {item.score}分 · {item.summary()}'
        )
    return '\n'.join(lines)


__all__ = [
    'PlayerScore',
    'format_scoreboard',
    'score_game',
]
