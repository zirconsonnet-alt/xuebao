from types import SimpleNamespace

from src.vendors.nonebot_plugin_werewolf.enum import Kind, Phase, Role
from src.vendors.nonebot_plugin_werewolf.game_context import GameContext


def make_manager(roles):
    players = [
        SimpleNamespace(
            id=index + 1,
            seat=index + 1,
            name=f'玩家{index + 1}',
            role=role,
            dead=False,
            kind=(
                Kind.WEREWOLF
                if role in {Role.WEREWOLF, Role.WHITE_WOLF}
                else Kind.VILLAGER
            ),
        )
        for index, role in enumerate(roles)
    ]
    return SimpleNamespace(all_players=players)


def make_context(manager):
    context = GameContext()
    for player in manager.all_players:
        context.register(player, '角色规则')
    return context


def test_current_round_events_are_complete_beyond_history_budget():
    manager = make_manager([Role.VILLAGER] * 11)
    context = make_context(manager)
    context.observe_public(
        '------🙀🙀🙀第1天🙀🙀🙀------\n旧轮次',
        phase=Phase.MORNING,
        manager=manager,
    )
    context.observe_public(
        f'{manager.all_players[1].name}：' + '旧消息' * 500,
        phase=Phase.MORNING,
        manager=manager,
    )
    context.observe_public(
        '------🙀🙀🙀第2天🙀🙀🙀------\n新一轮',
        phase=Phase.MORNING,
        manager=manager,
    )
    for index, player in enumerate(manager.all_players[1:], 1):
        context.observe_public(
            f'{player.name}：第{index}段，' + '本轮发言' * 60,
            phase=Phase.MORNING,
            manager=manager,
        )

    snapshot = context.snapshot(
        manager.all_players[0].id,
        manager,
        Phase.DAY,
    )
    assert snapshot['current_round_context_complete'] is True
    assert all(
        item['round_id'] != 2
        for item in snapshot['round_summaries']
    )
    serialized = str(snapshot['messages'])
    assert all(
        f'第{index}段' in serialized
        for index in range(1, len(manager.all_players))
    )
    assert '旧消息' not in serialized


def test_claims_and_public_role_proofs_are_derived_once():
    manager = make_manager([
        Role.VILLAGER,
        Role.SEER,
        Role.HUNTER,
        Role.WEREWOLF,
    ])
    context = make_context(manager)
    seer = manager.all_players[1]
    hunter = manager.all_players[2]
    wolf = manager.all_players[3]
    context.observe_public(
        '------🙀🙀🙀第1天🙀🙀🙀------\n新一轮',
        phase=Phase.MORNING,
        manager=manager,
    )
    context.observe_public(
        f'{seer.name}：我是训豹师，我昨天查同样上警的{hunter.name}，他是雪豹阵营好人。',
        phase=Phase.MORNING,
        manager=manager,
    )
    context.observe_public(
        f'💪 {hunter.name}（{Role.HUNTER.value}）肘击了{wolf.name}！',
        phase=Phase.DUSK,
        manager=manager,
    )

    snapshot = context.snapshot(
        manager.all_players[0].id,
        manager,
        Phase.NIGHT,
    )
    assert snapshot['public_claims'][0]['result'] == 'good'
    assert snapshot['public_claims'][0]['target'] == {
        'seat': hunter.seat,
        'name': hunter.name,
    }
    assert snapshot['public_role_facts'] == [{
        'seat': hunter.seat,
        'name': hunter.name,
        'role': Role.HUNTER.value,
        'alive': True,
    }]
    assert snapshot['public_action_facts'][0]['action'] == 'hunter_shot'
    summary_claim = snapshot['round_summaries'][0]['public']['claims'][0]
    assert summary_claim['target'] == {
        'seat': hunter.seat,
        'name': hunter.name,
    }


def test_history_eviction_keeps_private_result_messages():
    manager = make_manager([Role.SEER])
    context = make_context(manager)
    context.MAX_HISTORY = 3
    player = manager.all_players[0]
    context.observe_private(player.id, '🔮 玩家2 是 猎豹人阵营')
    for index in range(6):
        context.observe_private(player.id, f'普通私密消息{index}')

    snapshot = context.snapshot(player.id, manager, Phase.NIGHT)
    assert any(
        '🔮 玩家2 是 猎豹人阵营' in item['text']
        for item in snapshot['messages']
    )


def test_current_claims_and_completed_round_claims_do_not_duplicate():
    manager = make_manager([Role.SEER, Role.VILLAGER, Role.VILLAGER])
    context = make_context(manager)
    seer, first, second = manager.all_players
    context.observe_public(
        '------🙀🙀🙀第1天🙀🙀🙀------\n新一轮',
        phase=Phase.MORNING,
        manager=manager,
    )
    context.observe_public(
        f'{seer.name}：我是训豹师，首夜验了{first.name}是雪豹阵营好人。',
        phase=Phase.MORNING,
        manager=manager,
    )
    context.observe_public(
        '------🙀🙀🙀第2天🙀🙀🙀------\n新一轮',
        phase=Phase.MORNING,
        manager=manager,
    )
    context.observe_public(
        f'{seer.name}：昨晚验了{second.name}是猎豹人阵营。',
        phase=Phase.MORNING,
        manager=manager,
    )

    snapshot = context.snapshot(seer.id, manager, Phase.DAY)
    assert [item['round_id'] for item in snapshot['public_claims']] == [2]
    assert [item['round_id'] for item in snapshot['round_summaries']] == [1]


def test_role_guide_is_injected_once():
    manager = make_manager([Role.VILLAGER])
    context = make_context(manager)
    context.observe_public(
        '------🙀🙀🙀第1天🙀🙀🙀------\n新一轮',
        phase=Phase.MORNING,
        manager=manager,
    )

    snapshot = context.snapshot(
        manager.all_players[0].id,
        manager,
        Phase.MORNING,
    )
    guide_messages = [
        item for item in snapshot['messages']
        if item.get('text') == '角色规则'
    ]
    assert guide_messages == [{
        'channel': 'rules',
        'text': '角色规则',
    }]


def test_private_history_is_isolated_per_player():
    manager = make_manager([Role.VILLAGER, Role.WEREWOLF])
    context = make_context(manager)
    first, second = manager.all_players
    context.observe_private(first.id, '只给玩家1的消息')
    context.observe_private(second.id, '只给玩家2的消息')
    context.observe_public('公开消息', manager=manager)

    first_snapshot = context.snapshot(first.id, manager, Phase.DAY)
    second_snapshot = context.snapshot(second.id, manager, Phase.DAY)
    assert '只给玩家1的消息' in str(first_snapshot['messages'])
    assert '只给玩家2的消息' not in str(first_snapshot['messages'])
    assert '只给玩家2的消息' in str(second_snapshot['messages'])
    assert '只给玩家1的消息' not in str(second_snapshot['messages'])
    assert '公开消息' in str(first_snapshot['messages'])
    assert '公开消息' in str(second_snapshot['messages'])


def test_search_history_applies_phase_keyword_and_cursor_to_messages_and_actions():
    manager = make_manager([Role.VILLAGER])
    context = make_context(manager)
    player = manager.all_players[0]
    context.observe_public(
        'NIGHT TARGET public',
        phase=Phase.NIGHT,
        manager=manager,
    )
    context.observe_private(
        player.id,
        'NIGHT TARGET private',
        phase=Phase.NIGHT,
    )
    context.observe_public(
        'DAY TARGET first',
        phase=Phase.DAY,
        manager=manager,
    )
    context.record_action(
        player.id,
        Phase.NIGHT,
        'NIGHT TARGET action',
        'executed',
    )
    context.record_action(
        player.id,
        Phase.DAY,
        'DAY TARGET action',
        'executed',
    )
    context.observe_public(
        'DAY TARGET future',
        phase=Phase.DAY,
        manager=manager,
    )
    before_messages = [dict(item) for item in context.messages[player.id]]
    before_actions = [dict(item) for item in context.actions[player.id]]

    night = context.search_history(
        player.id,
        query='target',
        phase=Phase.NIGHT,
    )
    assert [item['channel'] for item in night] == [
        'public',
        'private',
        'own_action',
    ]
    assert night[0]['text'] == 'NIGHT TARGET public'
    assert night[1]['text'] == 'NIGHT TARGET private'
    assert '"phase": "夜晚"' in night[-1]['text']
    assert '"command": "NIGHT TARGET action"' in night[-1]['text']
    assert context.search_history(
        player.id,
        query='target',
        phase=Phase.NIGHT.value,
    ) == night

    before_second_event = context.search_history(
        player.id,
        query='target',
        phase=Phase.NIGHT,
        before_event_id=2,
    )
    assert [item['text'] for item in before_second_event] == [
        'NIGHT TARGET public',
    ]

    day = context.search_history(
        player.id,
        query='target',
        phase=Phase.DAY,
        before_event_id=4,
    )
    assert [item['channel'] for item in day] == ['public', 'own_action']
    assert day[0]['text'] == 'DAY TARGET first'
    assert '"command": "DAY TARGET action"' in day[1]['text']
    assert 'DAY TARGET future' not in str(day)
    limited = context.search_history(
        player.id,
        query='target',
        phase=Phase.DAY,
        before_event_id=4,
        limit=1,
    )
    assert limited == [day[1]]

    night[0]['text'] = '已修改的查询副本'
    assert context.messages[player.id] == before_messages
    assert context.actions[player.id] == before_actions


def test_search_history_keeps_private_permissions_and_hides_future_records():
    manager = make_manager([Role.SEER, Role.WEREWOLF, Role.VILLAGER])
    context = make_context(manager)
    seer, wolf, villager = manager.all_players
    context.observe_private(
        seer.id,
        '🔮 SEER TARGET private',
        phase=Phase.NIGHT,
    )
    context.observe_private(
        wolf.id,
        'WOLF TARGET private',
        kind='wolf_chat',
        phase=Phase.NIGHT,
    )
    context.record_action(
        wolf.id,
        Phase.NIGHT,
        'WOLF TARGET action',
        'executed',
        visibility='wolf_team',
    )
    context.observe_public(
        f'{villager.name}：PUBLIC TARGET now',
        phase=Phase.DAY,
        manager=manager,
    )
    cursor = max(
        item['event_id'] for item in context.messages[seer.id]
    ) + 1
    context.observe_public(
        f'{villager.name}：FUTURE TARGET',
        phase=Phase.NIGHT,
        manager=manager,
    )
    context.record_action(
        seer.id,
        Phase.NIGHT,
        'FUTURE TARGET action',
        'executed',
    )

    seer_results = context.search_history(
        seer.id,
        query='target',
    )
    wolf_results = context.search_history(
        wolf.id,
        query='target',
    )
    villager_results = context.search_history(
        villager.id,
        query='target',
    )
    assert 'SEER TARGET private' in str(seer_results)
    assert 'WOLF TARGET' not in str(seer_results)
    assert 'FUTURE TARGET' in str(seer_results)
    assert 'WOLF TARGET private' in str(wolf_results)
    assert 'WOLF TARGET action' in str(wolf_results)
    assert 'SEER TARGET' not in str(wolf_results)
    assert 'PUBLIC TARGET' in str(villager_results)
    assert 'SEER TARGET' not in str(villager_results)
    assert 'WOLF TARGET' not in str(villager_results)
    assert context.search_history(9999, query='target') == []

    bounded = context.search_history(
        seer.id,
        query='target',
        phase='夜晚',
        before_event_id=cursor,
    )
    assert [item['text'] for item in bounded] == ['🔮 SEER TARGET private']


def test_round_summary_keeps_fixed_self_facts_and_wolf_team_history():
    manager = make_manager([Role.VILLAGER, Role.WEREWOLF, Role.WEREWOLF])
    context = make_context(manager)
    villager, first_wolf, second_wolf = manager.all_players
    context.observe_public(
        '------🙀🙀🙀第1天🙀🙀🙀------\n新一轮',
        phase=Phase.MORNING,
        manager=manager,
    )
    context.observe_public(
        f'{villager.name}：我是雪豹村民，今天先听发言。',
        phase=Phase.MORNING,
        manager=manager,
    )
    context.observe_public(
        f'{first_wolf.name}：我认为{villager.name}发言偏稳。',
        phase=Phase.MORNING,
        manager=manager,
    )
    context.record_action(
        villager.id,
        Phase.DAY,
        f'我投{first_wolf.seat}',
        'executed',
        outcome=f'目标={first_wolf.name};目标已出局=False;本人已出局=False',
    )
    context.observe_private(
        second_wolf.id,
        f'{first_wolf.name}：今晚刀{villager.name}',
        kind='wolf_chat',
        phase=Phase.NIGHT,
    )

    villager_snapshot = context.snapshot(villager.id, manager, Phase.NIGHT)
    summary = villager_snapshot['round_summaries'][0]
    assert summary['self']['speech_excerpts'] == [
        '我是雪豹村民，今天先听发言。',
    ]
    assert summary['self']['claims'][0]['claimed_role'] == Role.VILLAGER.value
    assert summary['self']['claimed_roles'] == [Role.VILLAGER.value]
    assert summary['self']['reported_wolves'] == []
    assert summary['self']['reported_good'] == []
    assert summary['self']['votes'] == [{
        'command': f'我投{first_wolf.seat}',
        'target': first_wolf.name,
        'status': 'executed',
    }]
    assert summary['wolf_team'] is None

    wolf_snapshot = context.snapshot(second_wolf.id, manager, Phase.NIGHT)
    wolf_summary = wolf_snapshot['round_summaries'][0]
    assert wolf_summary['wolf_team']['chat'] == [
        f'{first_wolf.name}：今晚刀{villager.name}',
    ]
    public_wolf_snapshot = context.snapshot(
        second_wolf.id,
        manager,
        Phase.NIGHT,
        public_safe=True,
    )
    assert public_wolf_snapshot['round_summaries'][0]['wolf_team'] is None

    assert set(villager_snapshot['role_catalog']) == {
        Role.VILLAGER.value,
        Role.WEREWOLF.value,
    }
    assert {
        item['role']: item['count']
        for item in villager_snapshot['role_composition']
    } == {
        Role.VILLAGER.value: 1,
        Role.WEREWOLF.value: 2,
    }
    assert Role.EXPLORER.value not in villager_snapshot['role_catalog']
    assert Role.RIDER.value not in villager_snapshot['role_catalog']
