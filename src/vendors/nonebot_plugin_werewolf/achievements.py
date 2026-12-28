"""狼人杀成就判定；定义与存储由全局成就系统提供。"""

from src.support.achievements import (
    ACHIEVEMENTS,
    ACHIEVEMENTS_BY_ID,
    Achievement,
    AchievementStore,
    AchievementUnlock,
    achievement_by_title,
    format_achievement_profile,
    format_new_achievements,
    has_achievement,
    has_achievement_title,
    record_game_result,
)

from .enum import Kind, Mode, Role


HIGH_ROLES = frozenset({
    Role.SEER,
    Role.WITCH,
    Role.HUNTER,
    Role.RIDER,
    Role.GUARD,
})
WOLF_ROLES = frozenset({Role.WEREWOLF, Role.WHITE_WOLF})


def _target_map(manager):
    return {player.id: player for player in manager.all_players}


def _record_targets(record, target_map):
    targets = []
    for target in record.get('targets') or []:
        player = target_map.get(target.get('id'))
        if player is not None:
            targets.append((target, player))
    return targets


def _successful_actions(records, action_type):
    return [
        record for record in records
        if record.get('success') and record.get('action_type') == action_type
    ]


def _event_achievement_ids(player, manager, winner_ids):
    records = [
        record for record in manager.action_records
        if record.get('player_id') == player.id
    ]
    target_map = _target_map(manager)
    matched = set()
    is_winner = player.id in winner_ids

    kill_targets = []
    for record in _successful_actions(records, 'kill'):
        for _, target in _record_targets(record, target_map):
            if target.death_cause == 'wolf':
                kill_targets.append(target)
    if len([
        target for target in kill_targets
        if target.role in HIGH_ROLES
    ]) >= 2:
        matched.add('wolf_night_hunter')
    if any(target.role in HIGH_ROLES for target in kill_targets):
        matched.add('wolf_precise_silence')

    alive_wolves = [
        item for item in manager.all_players
        if item.kind == Kind.WEREWOLF and not item.dead
    ]
    if (
        player.role in WOLF_ROLES
        and is_winner
        and player.death_cause != 'vote'
    ):
        matched.add('wolf_perfect_hidden')
    if (
        player.role in WOLF_ROLES
        and is_winner
        and not player.dead
        and len(alive_wolves) == 1
    ):
        matched.add('wolf_last_wolf')

    for record in _successful_actions(records, 'explode'):
        for _, target in _record_targets(record, target_map):
            if is_winner and target.role in HIGH_ROLES and target.kind != player.kind:
                matched.add('white_wolf_king_bomb')

    predicted_wolves = []
    for record in _successful_actions(records, 'predict'):
        for _, target in _record_targets(record, target_map):
            if target.kind == Kind.WEREWOLF:
                predicted_wolves.append(target)
                if target.death_cause == 'vote' and player.kind == Kind.VILLAGER and is_winner:
                    matched.add('seer_lock_wolf')
    if len(predicted_wolves) >= 2:
        matched.add('seer_double_wolf')

    saved_same = False
    poisoned_enemy = False
    for record in _successful_actions(records, 'save'):
        for target_record, target in _record_targets(record, target_map):
            if target_record.get('dead_before') and not target_record.get('dead_after'):
                if target.kind == player.kind:
                    saved_same = True
                if target.id == player.id:
                    matched.add('witch_self_save')
                if target.kind != player.kind:
                    matched.add('save_enemy')
    for record in _successful_actions(records, 'poison'):
        for _, target in _record_targets(record, target_map):
            if target.kind != player.kind and target.death_cause == 'poison':
                poisoned_enemy = True
            elif target.kind == player.kind:
                matched.add('milk_poison')
    if saved_same and poisoned_enemy:
        matched.add('witch_double_hit')

    for record in _successful_actions(records, 'shoot_at_night') + _successful_actions(records, 'shoot_at_day'):
        for _, target in _record_targets(record, target_map):
            if target.kind != player.kind and target.death_cause == 'shot':
                matched.add('hunter_shot_wolf')
            elif target.kind == player.kind:
                matched.add('friendly_fire')

    for record in _successful_actions(records, 'battle'):
        for _, target in _record_targets(record, target_map):
            if target.kind != player.kind and target.death_cause == 'duel':
                matched.add('rider_duel_wolf')

    successful_guards = 0
    for record in _successful_actions(records, 'protect'):
        for target_record, _ in _record_targets(record, target_map):
            if target_record.get('dead_before') and not target_record.get('dead_after'):
                successful_guards += 1
    if successful_guards >= 2:
        matched.add('guard_twice')

    for result in manager.vote_results:
        voters = set(result.get('voters') or [])
        if player.name not in voters or not result.get('eliminated'):
            continue
        target = target_map.get(result.get('target_id'))
        if target is None:
            continue
        if target.kind != player.kind:
            if player.kind == Kind.VILLAGER and is_winner:
                matched.add('werewolf_key_vote')
        else:
            matched.add('friendly_exile')

    if is_winner and player.kind == Kind.VILLAGER:
        if _successful_actions(records, 'reveal'):
            matched.add('nerd_reveal_win')
        if _successful_actions(records, 'buy'):
            matched.add('explorer_self_save_win')
    return matched


def settle_achievements(
    manager,
    winners,
    *,
    mode='standard',
    game_id='',
):
    if str(mode) != str(Mode.STANDARD.value):
        return []
    human_players = [
        player for player in manager.all_players
        if not player.is_ai and int(player.id) > 0
    ]
    winner_ids = {player.id for player in winners}
    unlocks = []
    for player in human_players:
        unlocks.extend(record_game_result(
            player.id,
            'werewolf',
            won=player.id in winner_ids,
            game_id=game_id,
            group_id=getattr(manager, "group_id", None),
            specific_achievement_ids=_event_achievement_ids(
                player,
                manager,
                winner_ids,
            ),
        ))
    return unlocks


__all__ = [
    'ACHIEVEMENTS',
    'ACHIEVEMENTS_BY_ID',
    'Achievement',
    'AchievementStore',
    'AchievementUnlock',
    'achievement_by_title',
    'format_achievement_profile',
    'format_new_achievements',
    'has_achievement',
    'has_achievement_title',
    'settle_achievements',
]
