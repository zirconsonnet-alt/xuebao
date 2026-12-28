import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import nonebot
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


@pytest.fixture
def runtime():
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.vendors.nonebot_plugin_werewolf import game, player, strategy
    from src.vendors.nonebot_plugin_werewolf.enum import Mode, Phase, Role
    from src.vendors.nonebot_plugin_werewolf.player_manager import PlayerManager
    from src.vendors.nonebot_plugin_werewolf.player_registry import PlayerRegistry
    from src.vendors.nonebot_plugin_werewolf.ai_players import AIPlayers
    from src.vendors.nonebot_plugin_werewolf.transmitter import Transmitter
    registry = PlayerRegistry()
    previous = registry.games_info
    registry.games_info = {}
    tx = SimpleNamespace(group_id=123, send=AsyncMock(), set_name=AsyncMock(), ban=AsyncMock(),
                         get_file_by_name=AsyncMock(side_effect=FileNotFoundError('missing')),
                         send_card=AsyncMock(), play_music=AsyncMock(), public_observer=None)
    yield SimpleNamespace(game=game, player=player, strategy=strategy, Mode=Mode, Phase=Phase,
                          Role=Role, PlayerManager=PlayerManager, registry=registry, tx=tx,
                          AIPlayers=AIPlayers, Transmitter=Transmitter)
    registry.games_info = previous


def test_all_mode_configurations_have_exactly_one_role_per_player(runtime):
    from src.vendors.nonebot_plugin_werewolf.strategy import MEDIUM_ROLES

    for mode in runtime.Mode:
        for count in runtime.game.GameMode.supported_counts(mode):
            configuration = runtime.game.GameMode(mode, count)
            configuration.medium_roles = list(MEDIUM_ROLES[:configuration.template.medium_count])
            configuration.medium_role = (
                configuration.medium_roles[0] if len(configuration.medium_roles) == 1 else None
            )
            configuration.weak_role = runtime.Role.NERD if configuration.template.weak_count else None
            roles = configuration.generate_role_list()
            assert len(roles) == count, (mode, count, roles)


def test_join_rejects_a_message_from_another_group(runtime, monkeypatch):
    bot = SimpleNamespace(self_id='99', get_friend_list=AsyncMock(return_value=[{'user_id': 7, 'remark': '', 'nickname': 'p'}]))
    monkeypatch.setattr(nonebot, 'get_bot', lambda: bot)
    joined = {}
    handler = runtime.game.Game(runtime.tx).join_handler(joined, 123, {'is_joining': True}, runtime.Mode.STANDARD)
    asyncio.run(handler(SimpleNamespace(user_id=7, group_id=999), SimpleNamespace(header={'name': '隔壁群玩家'})))
    assert joined == {}
    bot.get_friend_list.assert_not_called()


def test_action_rejects_a_message_from_another_group(runtime):
    p = SimpleNamespace(id=7)
    pm = SimpleNamespace(group_id=123, players_able_to_act=[p], chat_room=[p])
    rule = runtime.game.command_checker(pm)
    checker = next(iter(rule.checkers)).call
    assert not asyncio.run(checker(SimpleNamespace(user_id=7, group_id=999)))


def test_day_vote_accepts_private_message_and_rejects_group_message(runtime):
    from nonebot.adapters.onebot.v11 import (
        GroupMessageEvent,
        Message,
        PrivateMessageEvent,
    )

    player = SimpleNamespace(id=7)
    pm = SimpleNamespace(
        group_id=123,
        phase=runtime.Phase.DAY,
        players_able_to_act=[player],
        chat_room=[],
    )
    checker = next(iter(runtime.game.command_checker(pm).checkers)).call
    group_event = GroupMessageEvent(
        time=0,
        self_id=99,
        post_type='message',
        message_type='group',
        sub_type='normal',
        user_id=7,
        group_id=123,
        message_id=1,
        message=Message('我投2'),
        raw_message='我投2',
        font=0,
        sender={'user_id': 7, 'nickname': '玩家1'},
    )
    private_event = PrivateMessageEvent(
        time=0,
        self_id=99,
        post_type='message',
        message_type='private',
        sub_type='friend',
        user_id=7,
        message_id=2,
        message=Message('我投2'),
        raw_message='我投2',
        font=0,
        sender={'user_id': 7, 'nickname': '玩家1'},
    )
    assert not asyncio.run(checker(group_event))
    assert asyncio.run(checker(private_event))


def test_revealed_nerd_private_vote_gets_game_rejection(runtime, monkeypatch):
    from nonebot.adapters.onebot.v11 import Message, PrivateMessageEvent

    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.NERD, runtime.Role.HUNTER, runtime.Role.WEREWOLF],
        ai_indexes=(),
    )
    nerd, target, _ = pm.all_players
    nerd.set_revealed(True)
    nerd.send = AsyncMock()
    pm.phase = runtime.Phase.DAY
    event = PrivateMessageEvent(
        time=0,
        self_id=99,
        post_type='message',
        message_type='private',
        sub_type='friend',
        user_id=nerd.id,
        message_id=3,
        message=Message('我投2'),
        raw_message='我投2',
        font=0,
        sender={'user_id': nerd.id, 'nickname': nerd.name},
    )
    checker = next(iter(runtime.game.command_checker(pm).checkers)).call
    assert asyncio.run(checker(event))
    assert not asyncio.run(nerd.vote_at_day(target))
    nerd.send.assert_awaited_once_with('❌ 当前你不能参与白天投票。')
    assert target.vote_count == 0


def test_election_votes_are_private_and_ballot_is_grouped(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0, 1, 2),
    )
    candidate, voter, abstainer = pm.all_players
    candidate._is_police = True
    asyncio.run(voter.vote_at_election(candidate))
    asyncio.run(abstainer.skip_at_election())
    asyncio.run(pm.end_vote_at_election())

    message = str(runtime.tx.send.call_args.args[0])
    assert f'🎯【1票】{candidate.display_name}' in message
    assert f'👥 投票人：{voter.display_name}' in message
    assert '🚫【弃权】' in message
    assert f'👑 {candidate.display_name}成为警长' in message
    assert candidate._is_chief


def make_players(runtime, monkeypatch, roles, ai_indexes=(0,), complete=None):
    from src.vendors.nonebot_plugin_werewolf import player_manager
    monkeypatch.setattr(player_manager, 'PlayerDatabase', lambda: SimpleNamespace(get_player_name=lambda pid: f'原名{pid}'))
    controller = runtime.AIPlayers(complete or AsyncMock(return_value='{"commands":["跳过"]}'))
    runtime.registry.add_group(123)
    manager = runtime.PlayerManager(123, runtime.registry, runtime.tx, ai_players=controller)
    info = {f'玩家{i + 1}': -(i + 1) if i in ai_indexes else i + 1 for i in range(len(roles))}
    manager.set_player_list(info, roles.copy())
    runtime.tx.send.side_effect = controller.observe_public
    return manager, controller


@pytest.mark.parametrize('mode_name', ['STANDARD', 'SUPER_RIDER', 'SUPER_HUNTER'])
@pytest.mark.parametrize('human_count', [1, 2, 3, 4])
def test_ai_only_fills_missing_minimum_slots(runtime, monkeypatch, mode_name, human_count):
    from src.vendors.nonebot_plugin_werewolf import player_manager
    db = SimpleNamespace(update_db=AsyncMock(), get_player_name=lambda pid: f'原名{pid}')
    monkeypatch.setattr(runtime.game, 'PlayerDatabase', lambda *args: db)
    monkeypatch.setattr(player_manager, 'PlayerDatabase', lambda: db)
    runtime.registry.add_group(123)
    game = runtime.game.Game(runtime.tx, ai_complete=AsyncMock())
    info = {f'真人{i}': i + 1 for i in range(human_count)}
    try:
        asyncio.run(game.initialize_game(getattr(runtime.Mode, mode_name), 123, info))
        assert len(game.player_manager.all_players) == min(runtime.game.GameMode.supported_counts(getattr(runtime.Mode, mode_name)))
        assert len(game.ai_players.players) == len(game.player_manager.all_players) - human_count
        assert set(runtime.registry.get_players(123)) == set(info.values())
        assert all(pid > 0 for pid in db.update_db.call_args.args[0].values())
        assert len(info) == human_count
    finally:
        game.clean_up()
    assert not game.matchers
    assert runtime.tx.public_observer is None


def test_disabled_ai_keeps_human_only_game_and_rejects_too_few(runtime, monkeypatch):
    db = SimpleNamespace(update_db=AsyncMock())
    monkeypatch.setattr(runtime.game, 'PlayerDatabase', lambda *args: db)
    game = runtime.game.Game(runtime.tx)
    with pytest.raises(ValueError, match='报名人数不足'):
        asyncio.run(game.initialize_game(runtime.Mode.STANDARD, 123, {'真人': 7}))
    assert game.ai_players is None
    db.update_db.assert_not_called()


def test_ai_private_context_does_not_contain_other_roles_or_messages(runtime, monkeypatch):
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER, runtime.Role.WEREWOLF, runtime.Role.SEER], (0, 2))
    a, human, b = pm.all_players
    monkeypatch.setattr(nonebot, 'get_bot', lambda: SimpleNamespace(send_msg=AsyncMock()))
    async def run():
        await a.send('仅第一个AI知道的消息')
        await b.send('仅第二个AI知道的消息')
        await human.send('真人的狼队秘密')
    asyncio.run(run())
    ai.observe_public('大家都能听到的发言')
    payload_a = json.loads(ai.request(a, runtime.Phase.DAY)[1]['content'])
    payload_b = json.loads(ai.request(b, runtime.Phase.DAY)[1]['content'])
    serialized_a = json.dumps(payload_a, ensure_ascii=False)
    serialized_b = json.dumps(payload_b, ensure_ascii=False)
    assert '仅第一个AI知道的消息' in serialized_a and '仅第一个AI知道的消息' not in serialized_b
    assert '仅第二个AI知道的消息' in serialized_b and '仅第二个AI知道的消息' not in serialized_a
    assert '真人的狼队秘密' not in serialized_a + serialized_b
    assert payload_a['public_role_facts'] == []
    assert payload_b['public_role_facts'] == []
    assert '大家都能听到的发言' in serialized_a and '大家都能听到的发言' in serialized_b
    assert set(payload_a) == {
        'name', 'seat', 'role', 'phase', 'available_commands',
        'alive_players', 'team_context', 'sheriff', 'sheriff_rule',
        'public_role_facts', 'public_action_facts', 'public_claims', 'role_composition',
        'role_catalog', 'round_summaries', 'role_context',
        'turn_state', 'current_round_context_complete', 'messages', 'actions',
        'failure_reason',
    }
    # 未公开的角色和死亡状态变化不能改变该AI的模型输入。
    before = ai.request(a, runtime.Phase.DAY)
    human._role = runtime.Role.WITCH
    human.set_dead(True)
    assert ai.request(a, runtime.Phase.DAY) == before


def test_ai_speaks_and_votes_through_real_player_commands(runtime, monkeypatch):
    complete = AsyncMock(side_effect=[
        '{"speech":"我怀疑2号", "commands":["完毕"]}',
        '{"commands":["我投2"]}',
    ])
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER, runtime.Role.WEREWOLF], complete=complete)
    a, target = pm.all_players
    async def run():
        await pm.set_players_able_to_act([a], runtime.Phase.MORNING)
        await ai.act_pending(pm, runtime.Phase.MORNING)
        assert a.handled
        await pm.set_players_able_to_act([a], runtime.Phase.DAY)
        await ai.act_pending(pm, runtime.Phase.DAY)
    asyncio.run(run())
    assert target.vote_count == 1 and a.handled
    assert any('我怀疑2号' in str(call.args[0]) for call in runtime.tx.send.call_args_list)


def test_ai_speech_finishes_immediately_even_if_following_command_is_invalid(runtime, monkeypatch):
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.WITCH, runtime.Role.WEREWOLF],
        complete=AsyncMock(return_value='{"speech":"我怀疑2号", "commands":["发言完毕"]}'))
    actor = pm.all_players[0]
    async def run():
        await pm.set_players_able_to_act([actor], runtime.Phase.MORNING)
        await ai.act_pending(pm, runtime.Phase.MORNING)
    asyncio.run(run())
    assert actor.handled
    public = '\n'.join(str(call.args[0]) for call in runtime.tx.send.call_args_list)
    assert '我怀疑2号' in public and '发言完毕！' in public
    assert ai.complete.await_count == 1


@pytest.mark.parametrize('role_name,command', [
    ('WEREWOLF', '杀害2'), ('SEER', '预言2'), ('WITCH', '毒害2'), ('GUARD', '守护2'),
])
def test_ai_uses_role_skill_without_public_private_leak(runtime, monkeypatch, role_name, command):
    pm, ai = make_players(runtime, monkeypatch, [getattr(runtime.Role, role_name), runtime.Role.VILLAGER],
                          complete=AsyncMock(return_value=json.dumps({'speech': '夜间不能公开这句话', 'commands': [command]})))
    a, target = pm.all_players
    async def run():
        await pm.set_players_able_to_act([a], runtime.Phase.NIGHT)
        await ai.act_pending(pm, runtime.Phase.NIGHT)
    asyncio.run(run())
    assert a.handled
    public = '\n'.join(str(call.args[0]) for call in runtime.tx.send.call_args_list)
    assert '夜间不能公开这句话' not in public
    if role_name in ('WEREWOLF', 'WITCH'):
        assert target.dead
    if role_name == 'SEER':
        assert any('🔮' in item['text'] for item in ai.messages[a.id])
        assert '🔮' not in public


def test_ai_decision_accepts_code_fenced_json_response(runtime, monkeypatch):
    complete = AsyncMock(return_value='```json\n{"commands":["毒害2"]}\n```')
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WITCH, runtime.Role.VILLAGER],
        ai_indexes=(0,),
        complete=complete,
    )
    witch, target = pm.all_players

    async def run():
        await pm.set_players_able_to_act([witch], runtime.Phase.NIGHT)
        await ai.act_pending(pm, runtime.Phase.NIGHT)

    asyncio.run(run())
    assert target.dead
    assert complete.await_count == 1


def test_ai_decision_accepts_single_command_string(runtime, monkeypatch):
    complete = AsyncMock(return_value='{"commands":"我投2"}')
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
        complete=complete,
    )
    actor, target = pm.all_players

    async def run():
        await pm.set_players_able_to_act([actor], runtime.Phase.DAY)
        await ai.act_pending(pm, runtime.Phase.DAY)

    asyncio.run(run())
    assert target.vote_count == 1
    assert actor.handled
    assert complete.await_count == 1


def test_ai_witch_accepts_plain_text_night_command(runtime, monkeypatch):
    complete = AsyncMock(return_value='治疗2')
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WITCH, runtime.Role.VILLAGER],
        ai_indexes=(0,),
        complete=complete,
    )
    witch, target = pm.all_players
    target.set_dead(True, 'wolf')

    async def run():
        await pm.set_players_able_to_act([witch], runtime.Phase.NIGHT)
        await ai.act_pending(pm, runtime.Phase.NIGHT)

    asyncio.run(run())
    assert not target.dead
    assert witch.handled
    assert complete.await_count == 1


def test_ai_decision_normalizes_common_command_shapes(runtime):
    speech, commands = runtime.AIPlayers._normalize_decision({
        'speech': '',
        'commands': [
            {'command': '治疗2'},
            {'action': '跳过'},
        ],
    })
    assert speech == ''
    assert commands == ['治疗2', '跳过']
    speech, commands = runtime.AIPlayers._normalize_decision({
        'decision': '我投2号\n我投3号',
    })
    assert speech == ''
    assert commands == ['我投2号', '我投3号']


def test_ai_wolf_chat_only_reaches_teammates(runtime, monkeypatch):
    complete = AsyncMock(return_value='{"commands":["chat 先讨论目标", "杀害3"]}')
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER],
                          (0, 1, 2), complete)
    async def run():
        await pm.set_players_able_to_act(pm.player_dict[runtime.Role.WEREWOLF], runtime.Phase.NIGHT)
        await ai.act_pending(pm, runtime.Phase.NIGHT)
    asyncio.run(run())
    assert '先讨论目标' in str(ai.messages[-2])
    assert '先讨论目标' not in str(ai.messages[-3])
    assert not any('先讨论目标' in str(call.args[0]) for call in runtime.tx.send.call_args_list)
    assert pm.all_players[2].dead
    assert complete.await_count == 2


@pytest.mark.parametrize('bad_response', ['not-json', '{"commands":["/群管理 踢人"]}'])
def test_invalid_ai_output_cannot_execute_other_commands(runtime, monkeypatch, bad_response):
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
                          complete=AsyncMock(return_value=bad_response))
    a, target = pm.all_players
    async def run():
        await pm.set_players_able_to_act([a], runtime.Phase.DAY)
        await ai.act_pending(pm, runtime.Phase.DAY)
    asyncio.run(run())
    assert a.handled and not target.dead and target.vote_count == 0
    assert ai.complete.await_count == 3
    assert ai.failure_pending


def test_intermediate_ai_parse_failure_is_cleared_after_successful_action(runtime, monkeypatch):
    complete = AsyncMock(side_effect=['not-json', '{"commands":["我投2"]}'])
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
        complete=complete,
    )
    actor, target = pm.all_players

    async def run():
        await pm.set_players_able_to_act([actor], runtime.Phase.DAY)
        await ai.act_pending(pm, runtime.Phase.DAY)

    asyncio.run(run())
    assert target.vote_count == 1
    assert actor.handled
    assert not ai.failure_pending
    assert complete.await_count == 2


def test_ai_failure_uses_timeout_skip_and_defers_night_notice(runtime, monkeypatch):
    complete = AsyncMock(side_effect=RuntimeError('不应公开的API详细错误'))
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.WEREWOLF, runtime.Role.VILLAGER], complete=complete)
    a = pm.all_players[0]
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 5), runtime.tx, pm)
    async def timeout(_):
        await machine.ai_task
        return True
    monkeypatch.setattr(machine, 'wait_for_player_action', timeout)
    async def run():
        await pm.set_players_able_to_act([a], runtime.Phase.NIGHT)
        await machine.wait_and_notify(1, 1, timeout_callback=lambda: machine.skip_rest_players(runtime.Phase.NIGHT))
        assert a.handled
        assert ai.failure_pending
        assert not runtime.tx.send.called
        await ai.report_failures(runtime.tx)
    asyncio.run(run())
    assert machine.ai_task is None
    assert '按超时规则跳过' in str(runtime.tx.send.call_args)
    assert '不应公开的API详细错误' not in str(runtime.tx.send.call_args)


def test_insufficient_balance_blocks_remaining_ai_calls_and_notifies_once(runtime, monkeypatch):
    class InsufficientBalanceError(Exception):
        status_code = 402

    complete = AsyncMock(side_effect=InsufficientBalanceError('Insufficient Balance'))
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(0, 1, 2),
        complete=complete,
    )

    async def run():
        await pm.set_players_able_to_act(pm.player_list, runtime.Phase.MORNING)
        await ai.act_pending(pm, runtime.Phase.MORNING)
        await ai.report_failures(runtime.tx)
        ai.failure_pending = True
        await ai.report_failures(runtime.tx)

    asyncio.run(run())
    assert complete.await_count == 1
    assert all(player.handled for player in pm.all_players)
    notices = [
        str(call.args[0]) for call in runtime.tx.send.call_args_list
        if 'AI 额度不足' in str(call.args[0])
    ]
    assert len(notices) == 1


def test_terminal_provider_error_aborts_phase_instead_of_skipping_forever(runtime, monkeypatch):
    class QuotaExceededError(Exception):
        status_code = 402

    complete = AsyncMock(side_effect=QuotaExceededError('Insufficient Balance'))
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(0, 1, 2),
        complete=complete,
    )
    machine = runtime.game.StateMachine(
        runtime.game.GameMode(runtime.Mode.STANDARD, 5),
        runtime.tx,
        pm,
    )

    async def finished_without_timeout(_wait_time):
        await machine.ai_task
        return False

    monkeypatch.setattr(machine, 'wait_for_player_action', finished_without_timeout)

    async def run():
        await pm.set_players_able_to_act(pm.player_list, runtime.Phase.MORNING)
        with pytest.raises(runtime.game.WerewolfAIModelUnavailable) as error:
            await machine.wait_and_notify(1, 1)
        return error.value

    error = asyncio.run(run())
    assert 'AI 额度不足' in str(error)
    assert complete.await_count == 1
    assert machine.ai_task is None


def test_terminal_provider_error_reads_nested_status_and_quota_text(runtime):
    class NestedQuotaError(Exception):
        response = SimpleNamespace(status_code=429)

    assert runtime.AIPlayers._terminal_provider_error(
        NestedQuotaError('insufficient_quota')
    ) == 'AI 额度不足'


def test_ai_result_is_discarded_after_teammate_finishes_turn(runtime, monkeypatch):
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.WEREWOLF, runtime.Role.VILLAGER])
    a, target = pm.all_players
    async def complete(_):
        a.set_handled(True)
        return '{"commands":["杀害2"]}'
    ai.complete = complete
    async def run():
        await pm.set_players_able_to_act([a], runtime.Phase.NIGHT)
        await ai.act_pending(pm, runtime.Phase.NIGHT)
    asyncio.run(run())
    assert not target.dead


def test_virtual_players_never_call_qq_account_operations(runtime, monkeypatch):
    def unexpected():
        pytest.fail('虚拟玩家不应访问QQ账号接口')
    monkeypatch.setattr(nonebot, 'get_bot', unexpected)
    from src.vendors.nonebot_plugin_werewolf import transmitter
    monkeypatch.setattr(transmitter, 'get_bot', unexpected)
    tx = runtime.Transmitter(123)
    p = runtime.player.Villager(-1, '马勒', '马勒', tx)
    ai = runtime.AIPlayers(AsyncMock())
    ai.register(p)
    async def run():
        await p.send('身份通知')
        await tx.ban(p.id, 300)
        await tx.set_name(p.id, p.name)
    asyncio.run(run())
    assert ai.messages[-1][-1]['text'] == '身份通知'
    assert '[CQ:at' not in str(p.mention)


def test_optional_media_failure_does_not_abort_night(runtime, monkeypatch):
    tx = runtime.Transmitter(123)
    monkeypatch.setattr(nonebot, 'get_bot', lambda: SimpleNamespace(
        get_group_root_files=AsyncMock(side_effect=FileNotFoundError('missing')),
    ))
    tx.send = AsyncMock()
    pm = runtime.PlayerManager(123, runtime.registry, tx)
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 5), tx, pm)
    asyncio.run(machine.begin_night())
    tx.send.assert_awaited_once()


def test_music_card_reuses_one_file_listing_and_parallel_url_lookups(runtime, monkeypatch):
    bot = SimpleNamespace(
        get_group_root_files=AsyncMock(return_value={'files': [
            {'file_name': 'morning.wav', 'file_id': 'music-id'},
            {'file_name': 'background.webp', 'file_id': 'image-id'},
        ]}),
        get_group_file_url=AsyncMock(side_effect=[
            {'url': 'https://example.test/music.wav'},
            {'url': 'https://example.test/background.webp'},
        ]),
    )
    monkeypatch.setattr(nonebot, 'get_bot', lambda: bot)
    transmitter = runtime.Transmitter(123)
    transmitter.send = AsyncMock()
    asyncio.run(transmitter.play_music('第1天', 'morning.wav'))
    asyncio.run(transmitter.play_music('第2天', 'morning.wav'))
    bot.get_group_root_files.assert_awaited_once()
    assert bot.get_group_file_url.await_count == 2
    assert transmitter.send.await_count == 2


def test_hunter_can_skip_at_dusk(runtime, monkeypatch):
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.HUNTER, runtime.Role.VILLAGER])
    hunter = pm.all_players[0]
    hunter.set_dead(True)
    async def run():
        await pm.set_players_able_to_act([hunter], runtime.Phase.DUSK)
        machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 5), runtime.tx, pm)
        await machine.skip_rest_players(runtime.Phase.DUSK)
    asyncio.run(run())
    assert hunter.handled and hunter.have_shot


def test_hunter_context_exposes_public_composition_and_rejects_hidden_config_claim(runtime, monkeypatch):
    roles = (
        [runtime.Role.HUNTER]
        + [runtime.Role.WEREWOLF] * 4
        + [runtime.Role.HUNTER] * 4
    )
    pm, ai = make_players(runtime, monkeypatch, roles, ai_indexes=(0,))
    hunter = pm.all_players[0]
    hunter.set_dead(True, 'vote')

    payload = json.loads(ai.request(hunter, runtime.Phase.DUSK, manager=pm)[1]['content'])
    composition = {item['role']: item['count'] for item in payload['role_composition']}
    assert composition == {
        runtime.Role.HUNTER.value: 5,
        runtime.Role.WEREWOLF.value: 4,
    }
    assert payload['role_context']['can_shoot_now'] is True
    assert '多人声明猎人本身不能证明其中谁是狼' in payload['role_context']['shot_target_rule']
    system = ai.request(hunter, runtime.Phase.DUSK, manager=pm)[0]['content']
    assert '开局即公开的固定职业配置' in system


def test_hunter_shot_updates_list_and_uses_shot_death_prompt(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.HUNTER, runtime.Role.HUNTER, runtime.Role.WEREWOLF],
        ai_indexes=(),
    )
    shooter, victim, _ = pm.all_players
    shooter.set_dead(True, 'vote')
    asyncio.run(shooter.shoot_at_day(victim))

    player_list = pm.alive_players()
    hunter_label = (
        f'{runtime.player.role_emojis[runtime.Role.HUNTER]} '
        f'{runtime.Role.HUNTER.value}'
    )
    assert f'{runtime.player.CIRCLED_SEAT_NUMBERS[shooter.seat - 1]}{shooter.name}（{hunter_label}） ❌' in player_list
    assert f'{runtime.player.CIRCLED_SEAT_NUMBERS[victim.seat - 1]}{victim.name} ❌' in player_list

    victim.set_handled(False)
    asyncio.run(pm.set_players_able_to_act([victim], runtime.Phase.DUSK))
    notices = '\n'.join(str(call.args[0]) for call in runtime.tx.send.call_args_list)
    assert '您已被猎人肘击出局' in notices
    assert '您已被放逐' not in notices


def test_player_list_marks_only_publicly_revealed_special_roles(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [
            runtime.Role.NERD,
            runtime.Role.HUNTER,
            runtime.Role.RIDER,
            runtime.Role.WHITE_WOLF,
            runtime.Role.WEREWOLF,
        ],
        ai_indexes=(),
    )
    nerd, hunter, rider, white_wolf, ordinary_wolf = pm.all_players
    assert f'{nerd.name}（{runtime.Role.NERD.value}）' not in pm.alive_players()

    nerd.set_revealed(True)
    hunter.set_shot(True)
    rider.have_dueled = True
    white_wolf.set_have_exploded(True)
    white_wolf.set_dead(True)

    player_list = pm.alive_players()
    labels = {
        role: f'{runtime.player.role_emojis[role]} {role.value}'
        for role in (
            runtime.Role.NERD,
            runtime.Role.HUNTER,
            runtime.Role.RIDER,
            runtime.Role.WHITE_WOLF,
        )
    }
    assert f'{runtime.player.CIRCLED_SEAT_NUMBERS[nerd.seat - 1]}{nerd.name}（{labels[runtime.Role.NERD]}） ✅' in player_list
    assert f'{runtime.player.CIRCLED_SEAT_NUMBERS[hunter.seat - 1]}{hunter.name}（{labels[runtime.Role.HUNTER]}） ✅' in player_list
    assert f'{runtime.player.CIRCLED_SEAT_NUMBERS[rider.seat - 1]}{rider.name}（{labels[runtime.Role.RIDER]}） ✅' in player_list
    assert f'{runtime.player.CIRCLED_SEAT_NUMBERS[white_wolf.seat - 1]}{white_wolf.name}（{labels[runtime.Role.WHITE_WOLF]}） ❌' in player_list
    assert f'{ordinary_wolf.name}（{runtime.Role.WEREWOLF.value}）' not in player_list


def test_state_machine_cleanup_destroys_matchers_after_exception(runtime):
    pm = runtime.PlayerManager(123, runtime.registry, runtime.tx)
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 5), runtime.tx, pm)
    matcher = machine.action_matcher(block=False)
    assert matcher in machine.active_matchers
    machine.clean_up()
    assert not machine.active_matchers


def test_game_alconna_cleanup_unregisters_dynamic_command(runtime):
    from arclet.alconna import Alconna, command_manager
    from nonebot_plugin_alconna import on_alconna

    game = runtime.game.Game(runtime.tx)
    matcher = game.track_matcher(on_alconna(Alconna('雪豹杀动态清理测试')))
    before = command_manager.current_count
    game.release_matcher(matcher)
    assert command_manager.current_count == before - 1
    assert matcher not in game.matchers


def test_repeated_join_handlers_do_not_leak_alconna_commands(runtime):
    from arclet.alconna import command_manager

    game = runtime.game.Game(runtime.tx)
    baseline = command_manager.current_count
    for _ in range(3):
        join, join_close = asyncio.run(game.setup_join_handlers(
            123,
            {},
            {'is_joining': True},
            runtime.Mode.STANDARD,
        ))
        game.release_matcher(join)
        game.release_matcher(join_close)
    assert command_manager.current_count == baseline
    assert not game.matchers


def test_startup_cleanup_runs_even_when_registration_fails(runtime, monkeypatch):
    import src.services.werewolf as service
    tx = SimpleNamespace(send=AsyncMock(), transform_in=AsyncMock(), transform_out=AsyncMock())
    game = SimpleNamespace(join_game=AsyncMock(side_effect=RuntimeError('registration failed')),
                           clean_up=lambda: cleaned.append(True))
    cleaned = []
    monkeypatch.setattr(service, 'Transmitter', lambda group_id: tx)
    monkeypatch.setattr(service, 'Game', lambda *args, **kwargs: game)
    wait = AsyncMock(side_effect=['1', '5', '1'])
    monkeypatch.setattr(service, 'wait_for', wait)
    handler = service._WerewolfCommandHandler(SimpleNamespace(send=AsyncMock()), SimpleNamespace(group_id=123, user_id=7), '')
    asyncio.run(handler._start_game())
    assert cleaned == [True]
    assert 123 not in runtime.registry.games_info
    tx.transform_out.assert_awaited_once()
    assert all(call.kwargs['group_id'] == 123 and call.kwargs['user_id'] == 7 for call in wait.call_args_list)


def test_model_adapter_reuses_config_without_shared_chat_history(runtime, monkeypatch):
    import src.services.werewolf as service
    from src.services._ai import assistant, model_requests
    response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"commands":["跳过"]}'))])
    client = SimpleNamespace(with_options=lambda **kwargs: 'isolated-client')
    server = SimpleNamespace(model='existing-model', temperature=0.3, msg_list=[{'content': '不应读取的普通聊天秘密'}],
                             _get_client_for_model=lambda model: client)
    monkeypatch.setattr(assistant, 'get_ai_assistant_manager', lambda: SimpleNamespace(get_group_server=lambda group_id: server))
    complete = AsyncMock(return_value=response)
    monkeypatch.setattr(model_requests, 'create_completion', complete)
    messages = [{'role': 'user', 'content': '仅本人的游戏消息'}]
    asyncio.run(service._ai_completion(123)(messages))
    params = complete.call_args.kwargs
    assert params['model'] == 'existing-model' and params['temperature'] == 0.3
    assert params['messages'] is messages
    assert 'tools' not in params and '不应读取的普通聊天秘密' not in str(params)


def test_setup_timeout_keeps_ai_disabled(runtime, monkeypatch):
    import src.services.werewolf as service
    tx = SimpleNamespace(send=AsyncMock(), transform_in=AsyncMock(), transform_out=AsyncMock())
    game = SimpleNamespace(join_game=AsyncMock(), state_machine=SimpleNamespace(start_game=AsyncMock()), clean_up=lambda: None)
    created = []
    def create(*args, **kwargs):
        created.append(kwargs)
        return game
    monkeypatch.setattr(service, 'Transmitter', lambda group_id: tx)
    monkeypatch.setattr(service, 'Game', create)
    monkeypatch.setattr(service, 'wait_for', AsyncMock(side_effect=['1', '5', False]))
    handler = service._WerewolfCommandHandler(SimpleNamespace(send=AsyncMock()), SimpleNamespace(group_id=123, user_id=7), '')
    asyncio.run(handler._start_game())
    assert created[0]['ai_complete'] is None
    assert created[0]['configuration'].num_players == 5
    game.state_machine.start_game.assert_awaited_once()


def test_choice_waiter_ignores_other_groups_users_and_invalid_choices(runtime, monkeypatch):
    from nonebot.adapters.onebot.v11 import Message
    from src.vendors.nonebot_plugin_werewolf import tool
    async def run_events(handler, **kwargs):
        for gid, uid, text in [(999, 7, '1'), (123, 8, '1'), (123, 7, '无关聊天')]:
            result = await handler(SimpleNamespace(group_id=gid, user_id=uid, get_message=lambda: Message(text)))
            assert result is None
        return await handler(SimpleNamespace(group_id=123, user_id=7, get_message=lambda: Message('1')))
    def fake_waiter(**kwargs):
        return lambda handler: SimpleNamespace(wait=lambda **options: run_events(handler, **options))
    monkeypatch.setattr(tool, 'waiter', fake_waiter)
    assert asyncio.run(tool.wait_for(10, group_id=123, user_id=7, choices={'1', '2'})) == '1'


def test_public_observer_cannot_receive_another_groups_messages(runtime, monkeypatch):
    from nonebot.adapters.onebot.v11 import Message
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER])
    game = runtime.game.Game(runtime.tx)
    game.player_manager, game.ai_players = pm, ai
    handler = game.public_message_handler()
    async def run():
        await handler(SimpleNamespace(group_id=999, user_id=7, get_message=lambda: Message('隔壁群秘密')))
        await handler(SimpleNamespace(group_id=123, user_id=7, get_message=lambda: Message('同群公开发言')))
    asyncio.run(run())
    assert '隔壁群秘密' not in str(ai.messages)
    assert '同群公开发言' in str(ai.messages)


def test_timeout_cancels_pending_ai_before_skip(runtime, monkeypatch):
    entered = asyncio.Event()
    cancelled = []
    async def complete(_):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER, runtime.Role.WEREWOLF], complete=complete)
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 5), runtime.tx, pm)
    async def timeout(_):
        await entered.wait()
        return True
    monkeypatch.setattr(machine, 'wait_for_player_action', timeout)
    async def skip():
        assert cancelled == [True]
        await machine.skip_rest_players(runtime.Phase.DAY)
    async def run():
        await pm.set_players_able_to_act([pm.all_players[0]], runtime.Phase.DAY)
        await machine.wait_and_notify(1, 1, timeout_callback=skip)
    asyncio.run(run())
    assert machine.ai_task is None and pm.all_players[0].handled
    assert pm.all_players[1].vote_count == 0


def test_registration_matchers_are_cleaned_when_wait_fails(runtime, monkeypatch):
    game = runtime.game.Game(runtime.tx)
    monkeypatch.setattr(game, 'wait_and_notify', AsyncMock(side_effect=RuntimeError('wait failed')))
    with pytest.raises(RuntimeError, match='wait failed'):
        asyncio.run(game.join_game(runtime.Mode.STANDARD, 123))
    assert not game.matchers


def test_commands_keep_same_group_and_private_support(runtime, monkeypatch):
    from nonebot.adapters.onebot.v11 import Message, PrivateMessageEvent
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER, runtime.Role.WEREWOLF], (0,))
    human = pm.all_players[1]
    pm.phase = runtime.Phase.NIGHT
    human.set_handled(False)
    checker = next(iter(runtime.game.command_checker(pm).checkers)).call
    assert asyncio.run(checker(SimpleNamespace(user_id=human.id, group_id=123)))
    event = PrivateMessageEvent(
        time=0,
        self_id=99,
        post_type='message',
        message_type='private',
        sub_type='friend',
        user_id=human.id,
        message_id=1,
        message=Message('查看'),
        raw_message='查看',
        font=0,
        sender={'user_id': human.id, 'nickname': '玩家'},
    )
    assert asyncio.run(checker(event))
    pm.phase = runtime.Phase.DAY
    assert asyncio.run(checker(event))


@pytest.mark.parametrize('text,dead,handled,chat_reply', [
    ('肘击3', True, True, []), ('肘击99', False, False, []),
    ('跳过', False, True, []), ('你好', False, False, ['你好']),
])
def test_private_night_skill_is_not_replied_to_again_by_normal_chat(runtime, monkeypatch, text, dead, handled, chat_reply):
    from nonebot import on_message
    from nonebot.adapters.onebot.v11 import Bot, PrivateMessageEvent, Message
    import nonebot.message as dispatch
    from src.vendors.nonebot_plugin_werewolf.handler import FormalHandler
    pm, _ = make_players(runtime, monkeypatch,
        [runtime.Role.HUNTER, runtime.Role.VILLAGER, runtime.Role.WEREWOLF], ai_indexes=(1, 2))
    hunter, _, target = pm.all_players
    hunter.set_dead(True)
    hunter.set_handled(False)
    pm.phase = runtime.Phase.NIGHT
    chat = []
    async def api(_bot, name, **data): return {'message_id': 99}
    bot = Bot(SimpleNamespace(config=nonebot.get_driver().config, _call_api=api,
                              get_name=lambda: 'OneBot V11'), '99')
    monkeypatch.setattr(nonebot, 'get_bot', lambda *args: bot)
    action = on_message(rule=runtime.game.command_checker(pm), priority=1, block=False)
    action.append_handler(FormalHandler.handler(pm, runtime.Phase.NIGHT))
    normal = on_message(priority=20, block=True)
    @normal.handle()
    async def reply(event: PrivateMessageEvent):
        chat.append(event.get_plaintext())
    monkeypatch.setattr(dispatch, 'matchers', {1: [action], 20: [normal]})
    for name in ('_event_preprocessors', '_event_postprocessors', '_run_preprocessors', '_run_postprocessors'):
        monkeypatch.setattr(dispatch, name, set())
    incoming = PrivateMessageEvent(time=0,self_id=99,post_type='message',message_type='private',
        sub_type='friend',user_id=hunter.id,message_id=12,message=Message(text),
        raw_message=text,font=0,sender={'user_id':hunter.id,'nickname':'玩家'})
    try:
        asyncio.run(dispatch.handle_event(bot, incoming))
        assert target.dead is dead and hunter.handled is handled
        assert chat == chat_reply
    finally:
        action.destroy()
        normal.destroy()


def test_same_human_cannot_enter_two_games_during_async_initialization(runtime, monkeypatch):
    from src.vendors.nonebot_plugin_werewolf import player_manager
    async def update(*args):
        runtime.registry.add_group(999)
        runtime.registry.add_players(999, [7])
    db = SimpleNamespace(update_db=update)
    monkeypatch.setattr(runtime.game, 'PlayerDatabase', lambda *args: db)
    monkeypatch.setattr(player_manager, 'PlayerDatabase', lambda: pytest.fail('不应创建重复玩家'))
    game = runtime.game.Game(runtime.tx, ai_complete=AsyncMock())
    with pytest.raises(ValueError, match='其他群'):
        asyncio.run(game.initialize_game(runtime.Mode.STANDARD, 123, {'真人': 7}))


def test_ai_request_timeout_immediately_uses_existing_skip(runtime, monkeypatch):
    async def slow(_):
        await asyncio.Event().wait()
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER, runtime.Role.WEREWOLF], complete=slow)
    monkeypatch.setattr(ai, 'DECISION_TIMEOUT', 0.01)
    async def run():
        await pm.set_players_able_to_act([pm.all_players[0]], runtime.Phase.DAY)
        await ai.act_pending(pm, runtime.Phase.DAY)
    asyncio.run(run())
    assert ai.failure_pending and pm.all_players[0].handled


def test_ai_model_calls_are_bounded_by_shared_concurrency(runtime):
    active = 0
    peak = 0
    lock = asyncio.Lock()

    async def complete(messages):
        nonlocal active, peak
        async with lock:
            active += 1
            peak = max(peak, active)
        await asyncio.sleep(0.01)
        async with lock:
            active -= 1
        return '{}'

    ai = runtime.AIPlayers(complete)

    async def run():
        await asyncio.gather(*(ai._complete_limited([]) for _ in range(8)))

    asyncio.run(run())
    assert peak == ai.COMPLETION_CONCURRENCY


def test_ai_rate_limit_uses_bounded_backoff(runtime):
    class RateLimitError(Exception):
        pass

    ai = runtime.AIPlayers(AsyncMock())
    assert ai._retry_delay(RateLimitError('too many requests'), 0) == 1.0
    assert ai._retry_delay(RateLimitError('too many requests'), 1) == 3.0
    assert ai._retry_delay(ValueError('bad json'), 0) == ai.RETRY_DELAY


@pytest.mark.parametrize('mode_name,human_role,second_role', [
    ('STANDARD', 'SEER', 'VILLAGER'),
    ('SUPER_RIDER', 'RIDER', 'RIDER'),
    ('SUPER_HUNTER', 'HUNTER', 'HUNTER'),
])
def test_complete_game_with_one_human_and_ai_candidates(runtime, monkeypatch, mode_name, human_role, second_role):
    from src.vendors.nonebot_plugin_werewolf import player_manager
    db = runtime.player.PlayerDatabase(':memory:')
    real_update = db.update_db
    db.update_db = AsyncMock(side_effect=real_update)
    monkeypatch.setattr(runtime.game, 'PlayerDatabase', lambda *args: db)
    monkeypatch.setattr(player_manager, 'PlayerDatabase', lambda: db)
    bot = SimpleNamespace(self_id='99', get_group_member_info=AsyncMock(return_value={'card': '真人原名', 'nickname': '真人'}),
                          send_msg=AsyncMock())
    monkeypatch.setattr(nonebot, 'get_bot', lambda: bot)
    monkeypatch.setattr(runtime.game.random, 'shuffle', lambda seq: None)
    def roles(mode):
        mode.role_list = [getattr(runtime.Role, human_role), getattr(runtime.Role, second_role), runtime.Role.WEREWOLF]
        mode.role_list.extend([getattr(runtime.Role, second_role)] * (mode.num_players - 3))
        if mode_name != 'STANDARD':
            mode.role_list[-1] = runtime.Role.WEREWOLF
        return mode.role_list.copy()
    monkeypatch.setattr(runtime.game.GameMode, 'generate_role_list', roles)
    def observe(message):
        if runtime.tx.public_observer:
            runtime.tx.public_observer(message)
    runtime.tx.send.side_effect = observe
    async def complete(messages):
        info = json.loads(messages[1]['content'])
        phase, role = info['phase'], info['role']
        if phase == runtime.Phase.NIGHT.value:
            if role == runtime.Role.WEREWOLF.value:
                victims = [p for p in game.player_manager.player_list
                           if not p.dead and p.role != runtime.Role.WEREWOLF and p.is_ai]
                target = victims[0] if victims else game.player_manager.all_players[0]
                return json.dumps({'commands': [f'杀害{game.player_manager.all_players.index(target) + 1}']})
            return '{"commands":["跳过"]}'
        if phase in (runtime.Phase.MORNING.value, runtime.Phase.DAWN.value):
            return '{"speech":"这是我的发言", "commands":["完毕"]}'
        return '{"commands":["弃权"]}'
    game = runtime.game.Game(runtime.tx, ai_complete=complete)
    runtime.registry.add_group(123)
    async def join_now(info, joining):
        info['真人'] = 7
        joining['is_joining'] = False
    monkeypatch.setattr(game, 'wait_and_notify', join_now)
    async def act_without_wall_clock(machine, duration):
        if machine.ai_task:
            await machine.ai_task
        for p in list(machine.player_manager.players_able_to_act):
            if not p.is_ai:
                phase = machine.player_manager.phase
                target = next((q for q in machine.player_manager.player_list
                               if not q.dead and q.role == runtime.Role.WEREWOLF), None)
                command = f'我投{machine.player_manager.all_players.index(target) + 1}' if phase == runtime.Phase.DAY and target else 'SKIP'
                await p.handle_command(command, phase, {
                    'get_target_player': machine.player_manager.get_target_player,
                    'get_target_players': machine.player_manager.get_target_players,
                    'get_chat_room': lambda: machine.player_manager.chat_room,
                })
        return bool(machine.player_manager.players_able_to_act)
    monkeypatch.setattr(runtime.game.StateMachine, 'wait_for_player_action', act_without_wall_clock)
    async def run():
        await game.join_game(getattr(runtime.Mode, mode_name), 123)
        game.player_manager.all_players[0].send = AsyncMock()
        await asyncio.wait_for(game.state_machine.start_game(), timeout=10)
    try:
        asyncio.run(run())
        assert game.state_machine.state == 'End'
        assert db.get_player(7)[2:5] == (1, 1, 0)
        assert len(db.all_players()) == 1
        assert bot.get_group_member_info.await_count == 1
        assert any('这是我的发言' in str(call.args[0]) for call in runtime.tx.send.call_args_list)
        assert not game.state_machine.active_matchers
    finally:
        game.clean_up()
        db.conn.close()


@pytest.mark.parametrize('count,wolves,villagers,medium,weak', [
    (5, 1, 3, 0, 0), (6, 2, 2, 0, 0), (7, 2, 2, 1, 0),
    (8, 2, 2, 1, 1), (9, 3, 2, 1, 1), (10, 3, 2, 2, 1),
    (11, 2, 3, 2, 1),
])
def test_standard_templates_and_every_role_choice(runtime, count, wolves, villagers, medium, weak):
    from collections import Counter
    from itertools import combinations
    from src.vendors.nonebot_plugin_werewolf.strategy import MEDIUM_ROLES, WEAK_ROLES
    medium_choices = list(combinations(MEDIUM_ROLES, medium)) if medium else [()]
    for middle in medium_choices:
        for low in WEAK_ROLES if weak else (None,):
            config = runtime.game.GameMode(
                runtime.Mode.STANDARD,
                count,
                weak_role=low,
                medium_roles=list(middle),
            )
            roles = Counter(config.generate_role_list())
            assert sum(roles.values()) == count
            assert roles[runtime.Role.WEREWOLF] == wolves
            assert roles[runtime.Role.WHITE_WOLF] == (1 if count == 11 else 0)
            assert roles[runtime.Role.VILLAGER] == villagers
            assert roles[runtime.Role.SEER] == 1
            assert roles[runtime.Role.WITCH] == (count >= 6)
            assert sum(roles[r] for r in MEDIUM_ROLES) == medium
            assert sum(roles[r] for r in WEAK_ROLES) == weak


@pytest.mark.parametrize('count,wolves', [(6, 2), (7, 2), (8, 3), (9, 3)])
def test_super_rider_dedicated_ratio(runtime, count, wolves):
    roles = runtime.game.GameMode(runtime.Mode.SUPER_RIDER, count).generate_role_list()
    assert roles.count(runtime.Role.WEREWOLF) == wolves
    assert roles.count(runtime.Role.RIDER) == count - wolves


@pytest.mark.parametrize('count,wolves,white_wolves,hunters,seers,witches', [
    (5, 2, 0, 3, 0, 0),
    (6, 2, 0, 4, 0, 0),
    (7, 3, 0, 4, 0, 0),
    (8, 3, 0, 5, 0, 0),
    (9, 4, 0, 5, 0, 0),
    (10, 3, 1, 5, 1, 0),
    (11, 3, 1, 5, 1, 1),
])
def test_super_hunter_dedicated_ratios(
        runtime,
        count,
        wolves,
        white_wolves,
        hunters,
        seers,
        witches,
):
    from collections import Counter

    assert count in runtime.game.GameMode.supported_counts(runtime.Mode.SUPER_HUNTER)
    roles = Counter(
        runtime.game.GameMode(runtime.Mode.SUPER_HUNTER, count).generate_role_list()
    )
    assert roles[runtime.Role.WEREWOLF] == wolves
    assert roles[runtime.Role.WHITE_WOLF] == white_wolves
    assert roles[runtime.Role.HUNTER] == hunters
    assert roles[runtime.Role.SEER] == seers
    assert roles[runtime.Role.WITCH] == witches
    assert roles[runtime.Role.VILLAGER] == 0
    assert sum(roles.values()) == count


@pytest.mark.parametrize('mode,count', [
    ('STANDARD', 4),
    ('STANDARD', 12),
    ('SUPER_RIDER', 5),
    ('SUPER_HUNTER', 4),
    ('SUPER_HUNTER', 12),
])
def test_invalid_template_counts_are_rejected(runtime, mode, count):
    with pytest.raises(ValueError, match='玩家数量'):
        runtime.game.GameMode(getattr(runtime.Mode, mode), count)


def test_missing_or_unavailable_role_selection_is_rejected(runtime):
    with pytest.raises(ValueError, match='中神'):
        runtime.game.GameMode(runtime.Mode.STANDARD, 7).generate_role_list()
    with pytest.raises(ValueError, match='弱神'):
        runtime.game.GameMode(runtime.Mode.STANDARD, 8, runtime.Role.GUARD).generate_role_list()
    with pytest.raises(ValueError, match='没有中神'):
        runtime.game.GameMode(runtime.Mode.STANDARD, 6, runtime.Role.GUARD).generate_role_list()


@pytest.mark.parametrize('mode_name,count,choices,middle,weak', [
    ('STANDARD', 5, ['1', '5', '2'], None, None),
    ('STANDARD', 7, ['1', '7', '2', '2'], 'RIDER', None),
    ('STANDARD', 9, ['1', '9', '6', '2'], 'HUNTER', 'EXPLORER'),
    ('SUPER_RIDER', 6, ['2', '6', '2'], None, None),
    ('SUPER_HUNTER', 9, ['3', '9', '2'], None, None),
    ('SUPER_HUNTER', 10, ['3', '10', '2'], None, None),
    ('SUPER_HUNTER', 11, ['3', '11', '2'], None, None),
])
def test_startup_selects_mode_count_and_only_required_roles_before_registration(
        runtime, monkeypatch, mode_name, count, choices, middle, weak):
    import src.services.werewolf as service
    tx = SimpleNamespace(send=AsyncMock(), transform_in=AsyncMock(), transform_out=AsyncMock())
    game = SimpleNamespace(join_game=AsyncMock(), state_machine=SimpleNamespace(start_game=AsyncMock()), clean_up=lambda: None)
    factory = Mock()
    def create(*args, **kwargs):
        factory(**kwargs)
        return game
    monkeypatch.setattr(service, 'Transmitter', lambda _: tx)
    monkeypatch.setattr(service, 'Game', create)
    wait = AsyncMock(side_effect=choices)
    monkeypatch.setattr(service, 'wait_for', wait)
    handler = service._WerewolfCommandHandler(SimpleNamespace(send=AsyncMock()), SimpleNamespace(group_id=123, user_id=7), '')
    asyncio.run(handler._start_game())
    config = factory.call_args.kwargs['configuration']
    assert config.game_mode == getattr(runtime.Mode, mode_name) and config.num_players == count
    assert config.medium_role == (getattr(runtime.Role, middle) if middle else None)
    assert config.weak_role == (getattr(runtime.Role, weak) if weak else None)
    assert len(config.role_list) == count and wait.await_count == len(choices)
    game.join_game.assert_awaited_once_with(config.game_mode, 123)
    assert all(call.kwargs['user_id'] == 7 and call.kwargs['group_id'] == 123 for call in wait.call_args_list)


def test_eleven_player_startup_selects_two_distinct_medium_roles(runtime, monkeypatch):
    import src.services.werewolf as service
    tx = SimpleNamespace(send=AsyncMock(), transform_in=AsyncMock(), transform_out=AsyncMock())
    game = SimpleNamespace(join_game=AsyncMock(), state_machine=SimpleNamespace(start_game=AsyncMock()), clean_up=lambda: None)
    factory = Mock(return_value=game)
    monkeypatch.setattr(service, 'Transmitter', lambda _: tx)
    monkeypatch.setattr(service, 'Game', factory)
    wait = AsyncMock(side_effect=['1', '11', '1', '2'])
    monkeypatch.setattr(service, 'wait_for', wait)
    handler = service._WerewolfCommandHandler(
        SimpleNamespace(send=AsyncMock()),
        SimpleNamespace(group_id=123, user_id=7),
        '',
    )
    asyncio.run(handler._start_game())
    config = factory.call_args.kwargs['configuration']
    assert config.num_players == 11
    assert len(config.medium_roles) == 2
    assert len(set(config.medium_roles)) == 2
    assert config.medium_role is None
    assert config.weak_role == runtime.Role.NERD
    assert config.role_list.count(runtime.Role.VILLAGER) == 3
    assert wait.await_count == 4


@pytest.mark.parametrize('choices', [['1', False], ['1', '7', False], ['1', '8', False]])
def test_incomplete_setup_cancels_without_registration(runtime, monkeypatch, choices):
    import src.services.werewolf as service
    tx = SimpleNamespace(send=AsyncMock(), transform_out=AsyncMock())
    create = AsyncMock()
    monkeypatch.setattr(service, 'Transmitter', lambda _: tx)
    monkeypatch.setattr(service, 'Game', create)
    monkeypatch.setattr(service, 'wait_for', AsyncMock(side_effect=choices))
    handler = service._WerewolfCommandHandler(SimpleNamespace(send=AsyncMock()), SimpleNamespace(group_id=123, user_id=7), '')
    asyncio.run(handler._start_game())
    create.assert_not_called()
    tx.transform_out.assert_not_awaited()
    assert 123 not in runtime.registry.games_info


def test_ai_fills_selected_target_and_preserves_selected_roles(runtime, monkeypatch):
    from src.vendors.nonebot_plugin_werewolf import player_manager
    db = SimpleNamespace(update_db=AsyncMock(), get_player_name=lambda pid: '真人')
    monkeypatch.setattr(runtime.game, 'PlayerDatabase', lambda *args: db)
    monkeypatch.setattr(player_manager, 'PlayerDatabase', lambda: db)
    config = runtime.game.GameMode(runtime.Mode.STANDARD, 9, runtime.Role.RIDER, runtime.Role.EXPLORER)
    game = runtime.game.Game(runtime.tx, ai_complete=AsyncMock(), configuration=config)
    runtime.registry.add_group(123)
    try:
        asyncio.run(game.initialize_game(runtime.Mode.STANDARD, 123, {'真人': 7}))
        roles = [p.role for p in game.player_manager.all_players]
        assert len(roles) == 9 and len(game.ai_players.players) == 8
        assert roles.count(runtime.Role.RIDER) == roles.count(runtime.Role.EXPLORER) == 1
    finally:
        game.clean_up()


def test_registration_closes_at_selected_count_and_rejects_overfill(runtime, monkeypatch):
    config = runtime.game.GameMode(runtime.Mode.STANDARD, 5)
    game = runtime.game.Game(runtime.tx, configuration=config)
    bot = SimpleNamespace(self_id='99', get_friend_list=AsyncMock(return_value=[{'user_id': 7, 'remark': '', 'nickname': 'p'}]))
    monkeypatch.setattr(nonebot, 'get_bot', lambda: bot)
    info = {f'p{i}': i for i in range(1, 5)}
    joining = {'is_joining': True}
    handler = game.join_handler(info, 123, joining, runtime.Mode.STANDARD)
    asyncio.run(handler(SimpleNamespace(user_id=7, group_id=123), SimpleNamespace(header={'name': '第五人'})))
    assert len(info) == 5 and not joining['is_joining']
    asyncio.run(handler(SimpleNamespace(user_id=8, group_id=123), SimpleNamespace(header={'name': '第六人'})))
    assert len(info) == 5


def test_standard_mode_uses_edge_elimination_after_final_state(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.VILLAGER, runtime.Role.SEER, runtime.Role.GUARD],
    )
    config = runtime.game.GameMode(runtime.Mode.STANDARD, 5)
    wolf, villager, seer, guard = pm.all_players
    edge_pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.VILLAGER, runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(),
    )
    assert config.check_victory(edge_pm) == (True, runtime.player.Kind.WEREWOLF)

    seer.set_dead(True)
    assert config.check_victory(pm) == (False, None)
    guard.set_dead(True)
    assert config.check_victory(pm) == (True, runtime.player.Kind.WEREWOLF)
    wolf.set_dead(True)
    assert config.check_victory(pm) == (True, runtime.player.Kind.VILLAGER)
    villager.set_dead(True)
    assert config.check_victory(pm) == (True, 'None')


def test_weak_roles_belong_to_civilian_edge_without_changing_good_camp(runtime, monkeypatch):
    config = runtime.game.GameMode(runtime.Mode.STANDARD, 9)
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [
            runtime.Role.WEREWOLF,
            runtime.Role.VILLAGER,
            runtime.Role.NERD,
            runtime.Role.SEER,
            runtime.Role.GUARD,
        ],
        ai_indexes=(),
    )
    wolf, villager, nerd, seer, guard = pm.all_players
    villager.set_dead(True)
    nerd.set_dead(True)
    assert config.check_victory(pm) == (True, runtime.player.Kind.WEREWOLF)

    pm2, _ = make_players(
        runtime,
        monkeypatch,
        [
            runtime.Role.WEREWOLF,
            runtime.Role.VILLAGER,
            runtime.Role.NERD,
            runtime.Role.SEER,
            runtime.Role.GUARD,
        ],
        ai_indexes=(),
    )
    wolf2, villager2, nerd2, seer2, guard2 = pm2.all_players
    seer2.set_dead(True)
    guard2.set_dead(True)
    assert config.check_victory(pm2) == (True, runtime.player.Kind.WEREWOLF)
    assert not nerd2.dead
    assert nerd2.kind == runtime.player.Kind.VILLAGER


@pytest.mark.parametrize('mode_name', ['SUPER_HUNTER', 'SUPER_RIDER'])
def test_entertainment_modes_keep_existing_total_elimination(runtime, monkeypatch, mode_name):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.WEREWOLF, runtime.Role.HUNTER, runtime.Role.VILLAGER])
    count = 5 if mode_name == 'SUPER_HUNTER' else 6
    config = runtime.game.GameMode(getattr(runtime.Mode, mode_name), count)
    wolf = pm.all_players[0]
    pm.all_players[1].set_dead(True)
    assert config.check_victory(pm) == (False, None)
    wolf.set_dead(True)
    assert config.check_victory(pm) == (True, runtime.player.Kind.VILLAGER)


def test_standard_morning_order_is_published_once_and_sheriff_speaks_last(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.SEER, runtime.Role.WITCH, runtime.Role.WEREWOLF],
        ai_indexes=(),
    )
    chief = pm.all_players[1]
    chief.set_chief(True)
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 8), runtime.tx, pm)
    spoken = []

    async def action(*args, **kwargs):
        actor = pm.players_able_to_act[0]
        spoken.append(actor)
        actor.set_handled(True)

    monkeypatch.setattr(machine, 'wait_and_notify', action)
    asyncio.run(machine.begin_morning())
    order_messages = [
        str(call.args[0]) for call in runtime.tx.send.call_args_list
        if '今日发言顺序' in str(call.args[0])
    ]
    player_list_messages = [
        str(call.args[0]) for call in runtime.tx.send.call_args_list
        if str(call.args[0]).startswith('🐆-------玩家列表-------🥷')
    ]
    assert len(order_messages) == 1
    assert len(player_list_messages) == 1
    assert all(
        '-------玩家列表-------' not in str(call.args[0])
        for call in runtime.tx.send.call_args_list
        if '第1天' in str(call.args[0])
    )
    assert spoken[-1] is chief
    assert set(spoken) == set(pm.all_players)


def test_election_prompts_show_candidates_but_never_player_list(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(),
    )
    candidate, voter = pm.all_players
    for player in pm.all_players:
        player.send = AsyncMock()
    machine = runtime.game.StateMachine(
        runtime.game.GameMode(runtime.Mode.STANDARD, 8),
        runtime.tx,
        pm,
    )
    machine.wait_and_notify = AsyncMock()

    asyncio.run(machine.begin_before_election())
    signup_messages = [
        str(call.args[0])
        for player in pm.all_players
        for call in player.send.await_args_list
    ]
    assert signup_messages
    assert all('是否参加警长竞选' in message for message in signup_messages)
    assert all('-------玩家列表-------' not in message for message in signup_messages)

    candidate._is_police = True
    machine.election_candidates = [candidate]
    machine.wait_and_notify = AsyncMock()
    asyncio.run(machine.begin_election())
    vote_prompts = [
        str(call.args[0])
        for call in voter.send.await_args_list
        if '警长投票开始' in str(call.args[0])
    ]
    assert len(vote_prompts) == 1
    assert candidate.display_name in vote_prompts[0]
    assert '-------玩家列表-------' not in vote_prompts[0]


def test_day_vote_prompt_does_not_embed_player_list(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(),
    )
    for player in pm.all_players:
        player.send = AsyncMock()
    machine = runtime.game.StateMachine(
        runtime.game.GameMode(runtime.Mode.STANDARD, 8),
        runtime.tx,
        pm,
    )
    machine.wait_and_notify = AsyncMock()

    asyncio.run(machine.begin_day())

    vote_prompts = [
        str(call.args[0])
        for player in pm.all_players
        for call in player.send.await_args_list
        if '今日投票已开始' in str(call.args[0])
    ]
    assert len(vote_prompts) == 2
    assert all('-------玩家列表-------' not in message for message in vote_prompts)


@pytest.mark.parametrize('method, title, seconds, remaining', [
    ('begin_before_election', '警长竞选报名', 30, 5),
    ('begin_election', '警长投票', 30, 5),
    ('begin_day', '放逐投票', 60, 10),
])
def test_private_phase_announces_start_and_deadline(runtime, monkeypatch, method, title, seconds, remaining):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER] * 2, ai_indexes=())
    pm.ai_players = None
    candidate, voter = pm.all_players
    for player in pm.all_players:
        player.send = AsyncMock()
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 8), runtime.tx, pm)
    if method == 'begin_election':
        candidate._is_police = True
        machine.election_candidates = [candidate]
    pm.end_vote_at_election = AsyncMock()
    pm.end_vote_at_day = AsyncMock()
    machine.wait_for_player_action = AsyncMock(side_effect=[True, True])
    asyncio.run(getattr(machine, method)())

    prompts = [call.args[0] for call in runtime.tx.send.await_args_list if '私聊' in call.args[0]]
    assert len(prompts) == 2
    assert title in prompts[0] and f'{seconds}秒' in prompts[0] and '禁言' in prompts[0]
    assert f'仅剩{remaining}秒' in prompts[1]
    assert all(p.name not in text for p in pm.all_players for text in prompts)
    assert voter.send.await_count == 2
    assert voter.send.await_args.args[0] == prompts[1]
    assert [call.args[0] for call in machine.wait_for_player_action.await_args_list] == [
        seconds - remaining, remaining,
    ]


@pytest.mark.parametrize('pending_ai', [False, True])
def test_no_group_countdown_after_humans_finish(runtime, monkeypatch, pending_ai):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER] * 2)
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 8), runtime.tx, pm)
    pm.ai_players = None
    pm.phase = runtime.Phase.DAY
    ai, human = pm.all_players
    ai.set_handled(not pending_ai)
    human.set_handled(True)
    ai.send = human.send = AsyncMock()
    machine.wait_for_player_action = AsyncMock(side_effect=[pending_ai, False])
    asyncio.run(machine.wait_and_notify(50, 10, message='投票仅剩10秒'))
    runtime.tx.send.assert_not_awaited()


def test_night_group_notice_does_not_announce_roles(runtime, monkeypatch):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.WEREWOLF, runtime.Role.SEER], ai_indexes=())
    pm.ai_players = None
    for player in pm.all_players:
        player.send = AsyncMock()
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 8), runtime.tx, pm)

    async def finish(**kwargs):
        for player in pm.players_able_to_act:
            player.set_handled(True)

    machine.wait_and_notify = AsyncMock(side_effect=finish)
    asyncio.run(machine.begin_night())
    assert machine.wait_and_notify.await_count == 2
    assert all(p.send.await_count for p in pm.all_players)
    runtime.tx.send.assert_awaited_once()
    intro = runtime.tx.send.await_args.args[0]
    assert '夜幕降临' in intro and '私聊' in intro
    assert not any(word in intro for word in ('狼人', '预言家', '玩家1', '玩家2'))


@pytest.mark.parametrize('interrupt', [False, True])
def test_night_progress_uses_one_clock_and_stops_on_exit(runtime, monkeypatch, interrupt):
    pm = runtime.PlayerManager(123, runtime.registry, runtime.tx)
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 8), runtime.tx, pm)
    clock = SimpleNamespace(now=0)
    clock.time = lambda: clock.now
    delays = []
    sleeping = asyncio.Event()
    stopped = asyncio.Event()

    async def sleep(delay):
        delays.append(delay)
        if len(delays) <= 2:
            clock.now += delay
            return
        sleeping.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    async def actions():
        await asyncio.wait_for(sleeping.wait(), timeout=1)
        if interrupt:
            raise runtime.game.GameInterrupted()

    monkeypatch.setattr(runtime.game, 'asyncio', SimpleNamespace(
        get_running_loop=lambda: clock, sleep=sleep, create_task=asyncio.create_task, gather=asyncio.gather,
    ))
    monkeypatch.setattr(machine, '_run_night_actions', actions)

    async def run():
        if interrupt:
            with pytest.raises(runtime.game.GameInterrupted):
                await machine.begin_night()
        else:
            await machine.begin_night()
        assert stopped.is_set()

    asyncio.run(run())
    assert delays == [60, 60, 60]
    messages = [call.args[0] for call in runtime.tx.send.await_args_list]
    assert len(messages) == 3
    assert messages[1] == messages[2] == '🌙 夜间行动仍在进行，请留意私聊，等待天亮。'


def test_live_nerd_is_not_asked_to_reveal_and_voted_nerd_can_reveal(runtime, monkeypatch):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.NERD], ai_indexes=())
    nerd = pm.all_players[0]
    assert not nerd.can_act(runtime.Phase.DUSK)
    nerd.set_dead(True, 'wolf')
    assert not nerd.can_act(runtime.Phase.DUSK)
    nerd.set_dead(True, 'vote')
    assert nerd.can_act(runtime.Phase.DUSK)

    async def run():
        assert await nerd.reveal()

    asyncio.run(run())
    assert not nerd.dead and nerd.have_revealed


def test_ai_has_three_total_attempts_then_timeout_skip(runtime, monkeypatch):
    complete = AsyncMock(side_effect=[
        'not-json',
        '{"commands":["/群管理 踢人"]}',
        '{"commands":[]}',
    ])
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        complete=complete,
    )
    actor = pm.all_players[0]

    async def run():
        await pm.set_players_able_to_act([actor], runtime.Phase.DAY)
        await ai.act_pending(pm, runtime.Phase.DAY)

    asyncio.run(run())
    assert actor.handled
    assert complete.await_count == 3


def test_ai_external_speech_has_160_character_hard_limit(runtime):
    text = '甲' * 90 + '。' + '乙' * 90 + '。'
    bounded = runtime.AIPlayers._bounded_speech(text)
    assert len(bounded) <= 160
    assert bounded.endswith('。')


def test_ai_vote_does_not_send_group_notice(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        complete=AsyncMock(return_value='{"commands":["我投2"]}'),
    )
    actor, target = pm.all_players

    async def run():
        await pm.set_players_able_to_act([actor], runtime.Phase.DAY)
        await ai.act_pending(pm, runtime.Phase.DAY)

    asyncio.run(run())
    notices = [
        str(call.args[0]) for call in runtime.tx.send.call_args_list
        if '🗳️' in str(call.args[0])
    ]
    assert notices == []


def test_day_vote_shows_grouped_ballot_without_zero_targets(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [
            runtime.Role.VILLAGER,
            runtime.Role.VILLAGER,
            runtime.Role.WEREWOLF,
            runtime.Role.VILLAGER,
        ],
        ai_indexes=(0, 1, 2, 3),
    )
    chief, target, wolf, abstainer = pm.all_players
    chief.set_chief(True)
    asyncio.run(chief.vote_at_day(target))
    asyncio.run(wolf.vote_at_day(target))
    asyncio.run(target.vote_at_day(abstainer))
    asyncio.run(abstainer.skip_at_day())
    asyncio.run(pm.end_vote_at_day())

    message = str(runtime.tx.send.call_args.args[0])
    assert f'🎯【2.5票】{target.display_name}' in message
    assert (
        f'👥 投票人：{chief.display_name}（👑 警长）、{wolf.display_name}'
        in message
    )
    assert f'🎯【1票】{abstainer.display_name}' in message
    assert '【弃权】' in message
    assert '【未投票】' not in message
    assert '0票' not in message
    assert target.dead


def test_day_vote_tie_message_lists_only_nonzero_targets(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER] * 4,
        ai_indexes=(0, 1, 2, 3),
    )
    first, second, third, fourth = pm.all_players
    asyncio.run(first.vote_at_day(second))
    asyncio.run(third.vote_at_day(fourth))
    asyncio.run(pm.end_vote_at_day())

    message = str(runtime.tx.send.call_args.args[0])
    assert f'🎯【1票】{second.display_name}' in message
    assert f'🎯【1票】{fourth.display_name}' in message
    assert f'👥 投票人：{first.display_name}' in message
    assert f'👥 投票人：{third.display_name}' in message
    assert '⏳【未投票】' in message
    assert '⚖️ 平票，本轮无人被放逐' in message
    assert not second.dead and not fourth.dead


def test_day_vote_with_no_valid_votes_has_no_target_rows(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER] * 3,
        ai_indexes=(0, 1, 2),
    )
    for player in pm.all_players:
        asyncio.run(player.skip_at_day())
    asyncio.run(pm.end_vote_at_day())

    message = str(runtime.tx.send.call_args.args[0])
    assert '🎯' not in message
    assert '🚫【弃权】' in message
    assert '⏳【未投票】' not in message
    assert '⚖️ 无人获得有效票，本轮无人被放逐' in message


def test_ai_cannot_vote_for_an_eliminated_player(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(0,),
        complete=AsyncMock(return_value='{"commands":["我投2"]}'),
    )
    actor, target = pm.all_players
    target.set_dead(True, 'vote')

    async def run():
        await pm.set_players_able_to_act([actor], runtime.Phase.DAY)
        await ai.act_pending(pm, runtime.Phase.DAY)

    asyncio.run(run())
    assert actor.handled
    assert target.vote_count == 0
    assert ai.failure_pending
    assert ai.complete.await_count == ai.MAX_ATTEMPTS


def test_ai_rider_action_records_successful_duel_outcome(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.RIDER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
        complete=AsyncMock(return_value='{"commands":["决斗2"]}'),
    )
    rider, wolf = pm.all_players

    async def run():
        await pm.set_players_able_to_act([rider], runtime.Phase.MORNING)
        await ai.act_pending(pm, runtime.Phase.MORNING)

    asyncio.run(run())
    assert rider.have_found_wolf and wolf.dead
    assert any(
        action.get('outcome') == '决斗成功，目标为狼人'
        for action in ai.actions[rider.id]
    )


def test_ai_seer_action_records_confirmed_check_result(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.SEER, runtime.Role.VILLAGER],
        ai_indexes=(0,),
        complete=AsyncMock(return_value='{"commands":["预言2"]}'),
    )
    seer, checked = pm.all_players

    async def run():
        await pm.set_players_able_to_act([seer], runtime.Phase.NIGHT)
        await ai.act_pending(pm, runtime.Phase.NIGHT)

    asyncio.run(run())
    action = next(
        item for item in ai.actions[seer.id]
        if item.get('command') == '预言2' and item.get('status') == 'executed'
    )
    assert action['outcome'] == '查验结果=雪豹阵营'
    assert checked.kind == runtime.player.Kind.VILLAGER


def test_post_game_comment_uses_own_action_context(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.RIDER],
        ai_indexes=(0,),
        complete=AsyncMock(return_value='{"comment":"我完成了决斗。"}'),
    )
    player = pm.all_players[0]
    ai.actions[player.id] = [{
        'phase': runtime.Phase.MORNING.value,
        'command': '决斗2',
        'status': 'executed',
        'detail': '目标=狼;目标已出局=True;本人已出局=False',
        'outcome': '决斗成功，目标为狼人',
    }]
    comments = asyncio.run(
        ai.send_post_game_comments(runtime.tx, '雪豹阵营', manager=pm)
    )
    assert comments == [(player, '我完成了决斗。')]
    ai.complete.assert_awaited_once()


def test_post_game_comment_does_not_praise_same_camp_miselimination(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
        complete=AsyncMock(return_value='{"comment":"我误判了同阵营目标。"}'),
    )
    player, target, _ = pm.all_players
    target.set_dead(True, 'vote')
    ai.actions[player.id] = [{
        'phase': runtime.Phase.DAY.value,
        'command': f'我投{target.seat}',
        'status': 'executed',
        'detail': '',
        'outcome': f'目标={target.name};目标已出局=True;本人已出局=False',
    }]
    comments = asyncio.run(
        ai.send_post_game_comments(
            runtime.tx,
            runtime.player.Kind.WEREWOLF.value,
            manager=pm,
        )
    )
    assert comments == [(player, '我误判了同阵营目标。')]
    ai.complete.assert_awaited_once()


def test_post_game_action_fact_does_not_credit_later_death_to_failed_duel(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.RIDER, runtime.Role.SEER],
        ai_indexes=(0,),
    )
    rider, target = pm.all_players
    target.set_dead(True, 'wolf')
    facts = ai._post_game_action_facts(
        rider,
        [{
            'phase': runtime.Phase.MORNING.value,
            'command': '决斗2',
            'status': 'executed',
            'detail': f'目标={target.name};目标已出局=False;本人已出局=True',
            'outcome': '决斗失败，自己出局',
        }],
        [{
            'name': rider.name,
            'camp': rider.kind.value,
            'role': rider.role.value,
            'dead': True,
        }, {
            'name': target.name,
            'camp': target.kind.value,
            'role': target.role.value,
            'dead': True,
        }],
    )
    assert facts[0]['target_out'] is False
    assert facts[0]['assessment'] == '投给或攻击同阵营目标'


def test_post_game_vote_fact_uses_settled_exile_instead_of_submission_state(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
    )
    voter, target = pm.all_players
    target.set_dead(True, 'vote')
    ai.context.record_vote_result(target, [voter], round_id=1)

    facts = ai._post_game_action_facts(
        voter,
        [{
            'phase': runtime.Phase.DAY.value,
            'round_id': 1,
            'command': '我投2',
            'action_type': 'vote_at_day',
            'target_name': target.name,
            'status': 'executed',
            'detail': '',
            'outcome': f'目标={target.name};目标已出局=False;本人已出局=False',
        }],
        [{
            'name': voter.name,
            'seat': voter.seat,
            'camp': voter.kind.value,
            'role': voter.role.value,
            'dead': False,
            'death_cause': None,
        }, {
            'name': target.name,
            'seat': target.seat,
            'camp': target.kind.value,
            'role': target.role.value,
            'dead': True,
            'death_cause': 'vote',
        }],
    )
    assert facts[0]['target_out'] is True
    assert facts[0]['assessment'] == '本轮参与放逐敌对阵营目标'


def test_post_game_vote_fact_does_not_credit_a_later_exile(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
    )
    voter, target = pm.all_players
    target.set_dead(True, 'vote')
    ai.context.record_vote_result(target, [voter], round_id=2)

    facts = ai._post_game_action_facts(
        voter,
        [{
            'phase': runtime.Phase.DAY.value,
            'round_id': 1,
            'command': '我投2',
            'action_type': 'vote_at_day',
            'target_name': target.name,
            'status': 'executed',
            'detail': '',
            'outcome': f'目标={target.name};目标已出局=False;本人已出局=False',
        }],
        [{
            'name': voter.name,
            'seat': voter.seat,
            'camp': voter.kind.value,
            'role': voter.role.value,
            'dead': False,
            'death_cause': None,
        }, {
            'name': target.name,
            'seat': target.seat,
            'camp': target.kind.value,
            'role': target.role.value,
            'dead': True,
            'death_cause': 'vote',
        }],
    )
    assert facts[0]['target_out'] is False
    assert facts[0]['assessment'] == '攻击敌对阵营目标'


def test_post_game_comment_rejects_false_not_eliminated_claim(runtime, monkeypatch):
    complete = AsyncMock(side_effect=[
        '{"comment":"我投中狼人玩家2，但他未出局。"}',
        '{"comment":"我参与了本轮放逐狼人玩家2。"}',
    ])
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
        complete=complete,
    )
    voter, target = pm.all_players
    target.set_dead(True, 'vote')
    ai.context.record_vote_result(target, [voter], round_id=1)
    ai.actions[voter.id] = [{
        'phase': runtime.Phase.DAY.value,
        'round_id': 1,
        'command': '我投2',
        'action_type': 'vote_at_day',
        'target_name': target.name,
        'status': 'executed',
        'detail': '',
        'outcome': f'目标={target.name};目标已出局=False;本人已出局=False',
    }]

    comments = asyncio.run(
        ai.send_post_game_comments(
            runtime.tx,
            runtime.player.Kind.VILLAGER.value,
            manager=pm,
        )
    )
    assert comments == [(voter, '我参与了本轮放逐狼人玩家2。')]
    assert complete.await_count == 2


def test_day_vote_settlement_records_structured_exile_result(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF, runtime.Role.VILLAGER],
        ai_indexes=(0, 1, 2),
    )
    voter, target, other = pm.all_players
    pm.phase = runtime.Phase.DAY
    asyncio.run(voter.vote_at_day(target))
    asyncio.run(other.vote_at_day(target))
    asyncio.run(pm.end_vote_at_day())

    assert ai.context.vote_results[-1] == {
        'round_id': 0,
        'target': target.name,
        'target_seat': 2,
        'voters': [voter.name, other.name],
        'eliminated': True,
    }


def test_player_action_ledger_records_actual_vote_and_exile(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(),
    )
    voter, target = pm.all_players
    voter.is_ai = True
    target.is_ai = True
    pm.phase = runtime.Phase.DAY
    pm.round_number = 3
    funcs = {
        'get_target_player': pm.get_target_player,
        'get_target_players': pm.get_target_players,
        'get_chat_room': lambda: pm.chat_room,
    }

    async def run():
        assert await voter.handle_command('我投2', runtime.Phase.DAY, funcs)
        await pm.end_vote_at_day()

    asyncio.run(run())

    assert pm.action_records[-1] == {
        'round_id': 3,
        'phase': runtime.Phase.DAY.value,
        'player_id': voter.id,
        'player_name': voter.name,
        'role': runtime.Role.VILLAGER.value,
        'camp': runtime.player.Kind.VILLAGER.value,
        'command': '我投2',
        'action_type': 'vote_at_day',
        'success': True,
        'targets': [{
            'id': target.id,
            'name': target.name,
            'seat': target.seat,
            'dead_before': False,
            'dead_after': False,
        }],
    }
    assert pm.vote_results == [{
        'round_id': 3,
        'target': target.name,
        'target_id': target.id,
        'voters': [voter.name],
        'eliminated': True,
    }]


def test_musician_names_and_mixed_seats_are_stable(runtime, monkeypatch):
    from src.vendors.nonebot_plugin_werewolf import player_manager

    db = SimpleNamespace(update_db=AsyncMock(), get_player_name=lambda pid: f'原名{pid}')
    monkeypatch.setattr(runtime.game, 'PlayerDatabase', lambda *args: db)
    monkeypatch.setattr(player_manager, 'PlayerDatabase', lambda: db)
    monkeypatch.setattr(runtime.game.random, 'shuffle', lambda seq: seq.reverse())
    game = runtime.game.Game(runtime.tx, ai_complete=AsyncMock())
    try:
        asyncio.run(game.initialize_game(runtime.Mode.STANDARD, 123, {'真人': 7}))
        players = game.player_manager.all_players
        assert players[0].id < 0
        assert {player.seat for player in players} == {1, 2, 3, 4, 5}
        ai_names = [player.name for player in players if player.is_ai]
        assert len(ai_names) == 4
        assert all(name in runtime.game.AI_PLAYER_NAMES for name in ai_names)
    finally:
        game.clean_up()


def test_display_names_use_seat_and_markers_only_for_mixed_games(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(1,),
    )
    human, ai_player = pm.all_players
    assert human.display_name == f'{runtime.player.CIRCLED_SEAT_NUMBERS[human.seat - 1]}👤{human.name}'
    assert ai_player.display_name == f'{runtime.player.CIRCLED_SEAT_NUMBERS[ai_player.seat - 1]}🤖{ai_player.name}'
    assert str(human.mention).startswith(
        f'{runtime.player.CIRCLED_SEAT_NUMBERS[human.seat - 1]}👤[CQ:at'
    )
    assert pm.get_target_player(ai_player.display_name) is ai_player
    assert pm.get_target_player(f'{runtime.player.CIRCLED_SEAT_NUMBERS[human.seat - 1]}👤{human.name}') is human

    for player in pm.all_players:
        player.display_markers = False
    assert human.display_name == f'{runtime.player.CIRCLED_SEAT_NUMBERS[human.seat - 1]}{human.name}'
    assert ai_player.display_name == f'{runtime.player.CIRCLED_SEAT_NUMBERS[ai_player.seat - 1]}{ai_player.name}'
    assert str(human.mention).startswith(
        f'{runtime.player.CIRCLED_SEAT_NUMBERS[human.seat - 1]}[CQ:at'
    )


def test_eleven_player_game_samples_musician_names_without_duplicates(runtime, monkeypatch):
    from src.vendors.nonebot_plugin_werewolf import player_manager

    db = SimpleNamespace(update_db=AsyncMock(), get_player_name=lambda pid: f'原名{pid}')
    monkeypatch.setattr(runtime.game, 'PlayerDatabase', lambda *args: db)
    monkeypatch.setattr(player_manager, 'PlayerDatabase', lambda: db)
    config = runtime.game.GameMode(
        runtime.Mode.STANDARD,
        11,
        medium_roles=[runtime.Role.GUARD, runtime.Role.RIDER],
        weak_role=runtime.Role.NERD,
    )
    game = runtime.game.Game(runtime.tx, ai_complete=AsyncMock(), configuration=config)
    runtime.registry.add_group(123)
    try:
        asyncio.run(game.initialize_game(runtime.Mode.STANDARD, 123, {'真人': 7}))
        players = game.player_manager.all_players
        ai_names = [player.name for player in players if player.is_ai]
        assert len(ai_names) == 10
        assert len(set(ai_names)) == 10
        assert all(name in runtime.game.AI_PLAYER_NAMES for name in ai_names)
        assert any(player.role == runtime.Role.WHITE_WOLF for player in players)
    finally:
        game.clean_up()


def test_white_wolf_self_destruct_requires_another_living_target(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WHITE_WOLF, runtime.Role.VILLAGER],
        ai_indexes=(),
    )
    white_wolf, target = pm.all_players

    async def run():
        assert not await white_wolf.explode(white_wolf)
        assert not white_wolf.dead
        assert await white_wolf.explode(target)
        assert white_wolf.dead and target.dead

    asyncio.run(run())
    assert any('白狼王' in str(call.args[0]) for call in runtime.tx.send.call_args_list)


def test_musician_target_alias_without_robot_prefix_is_resolved(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(1,),
    )
    musician = pm.all_players[1]
    musician.name = '舒曼'
    assert pm.get_target_player('舒曼') is musician
    assert pm.get_target_player('🤖舒曼') is musician
    assert pm.get_target_player('2号舒曼') is musician
    assert pm.get_target_player('2. 🤖舒曼') is musician


def test_werewolf_ai_charge_uses_actual_players_and_refunds_once(runtime, monkeypatch, tmp_path):
    from src.support.db import GroupDatabase

    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF, runtime.Role.SEER],
        ai_indexes=(1, 2),
    )
    db = GroupDatabase(123, data_root=tmp_path)
    db.insert_ledger(user_id=7, currency='points', delta=10, reason='seed', idempotency_key='seed')
    game = runtime.game.Game(runtime.tx)
    game.player_manager = pm
    game.points_db = db
    game.payer_id = 7
    game.game_request_id = 99
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    game.payment_event = SimpleNamespace(user_id=7, self_id=99, group_id=123)
    monkeypatch.setattr("src.support.authorization.payment", AsyncMock(return_value=True))
    monkeypatch.setattr("src.services.registry.service_manager.get_group", lambda *args, **kwargs: SimpleNamespace(db=db))
    try:
        assert asyncio.run(game.charge_ai_assistance()) == 4
        assert db.get_balance(user_id=7, currency='points') == 6
        assert asyncio.run(game.charge_ai_assistance()) == 4
        assert db.get_balance(user_id=7, currency='points') == 6
        assert game.refund_ai_assistance() == 4
        assert game.refund_ai_assistance() == 0
        assert db.get_balance(user_id=7, currency='points') == 10
    finally:
        db.conn.close()


def test_each_rider_can_duel_only_once_across_rounds(runtime, monkeypatch):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.RIDER, runtime.Role.RIDER, runtime.Role.WEREWOLF, runtime.Role.WEREWOLF], (0, 1, 2, 3))
    first, second, wolf1, wolf2 = pm.all_players
    async def run():
        assert await second.battle(wolf1)
        second.reset_states()
        assert not await second.battle(wolf2)
        assert not wolf2.dead
        assert await first.battle(wolf2)
    asyncio.run(run())
    assert first.have_dueled and second.have_dueled


def test_second_rider_success_ends_day_before_vote(runtime, monkeypatch):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.RIDER, runtime.Role.RIDER, runtime.Role.WEREWOLF], (0, 1, 2))
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.SUPER_RIDER, 6), runtime.tx, pm)
    async def action(*args, **kwargs):
        actor = pm.players_able_to_act[0]
        if actor is pm.all_players[1]:
            await actor.battle(pm.all_players[2])
        else:
            actor.set_handled(True)
    monkeypatch.setattr(machine, 'wait_and_notify', action)
    asyncio.run(machine.begin_morning())
    assert machine.special_state and pm.all_players[2].dead


@pytest.mark.parametrize('phase_name', ['NIGHT', 'DUSK'])
def test_hunter_chain_finishes_before_all_dead_draw(runtime, monkeypatch, phase_name):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.HUNTER, runtime.Role.HUNTER, runtime.Role.WEREWOLF], (0, 1, 2))
    first, second, wolf = pm.all_players
    first.set_dead(True, 'wolf')
    phase = getattr(runtime.Phase, phase_name)
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.SUPER_HUNTER, 5), runtime.tx, pm)
    turns = []
    async def shoot(*args, **kwargs):
        actor = pm.players_able_to_act[0]
        turns.append(actor)
        funcs = {'get_target_player': pm.get_target_player, 'get_target_players': pm.get_target_players,
                 'get_chat_room': lambda: pm.chat_room}
        await actor.handle_command('肘击2' if actor is first else '肘击3', phase, funcs)
    monkeypatch.setattr(machine, 'wait_and_notify', shoot)
    asyncio.run(machine.resolve_hunter_shots(phase))
    assert turns == [first, second]
    assert all(p.dead for p in pm.all_players)
    assert machine.check_game_end() and machine.winner == 'None'
    assert not machine.active_matchers


def test_poisoned_hunter_cannot_shoot_and_guard_cannot_revive_poison(runtime, monkeypatch):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.WITCH, runtime.Role.HUNTER, runtime.Role.GUARD], (0, 1, 2))
    witch, hunter, guard = pm.all_players
    async def run():
        assert await witch.poison(hunter)
        assert not hunter.can_act(runtime.Phase.NIGHT)
        assert not hunter.can_act(runtime.Phase.DUSK)
        assert await guard.protect(hunter)
        assert hunter.dead
    asyncio.run(run())


def test_witch_one_potion_per_night_and_only_first_night_self_save(runtime, monkeypatch):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.WITCH, runtime.Role.WEREWOLF])
    witch, wolf = pm.all_players
    async def run():
        witch.night_number = 1
        witch.set_dead(True, 'wolf')
        assert await witch.save(witch)
        assert not await witch.poison(wolf)
        witch.reset_states()
        assert await witch.poison(wolf)
    asyncio.run(run())
    witch.set_have_saved(False)
    witch.used_tonight = False
    witch.night_number = 2
    witch.set_dead(True, 'wolf')
    assert not asyncio.run(witch.save(witch))


def test_ai_wolves_have_one_planning_call_each_without_ping_pong(runtime, monkeypatch):
    complete = AsyncMock(return_value='{"commands":["chat 我建议选择4号", "杀害4", "chat 请队友继续回复"]}')
    pm, ai = make_players(runtime, monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER], (0, 1, 2, 3), complete)
    async def run():
        await pm.set_players_able_to_act(pm.player_dict[runtime.Role.WEREWOLF], runtime.Phase.NIGHT)
        await ai.act_pending(pm, runtime.Phase.NIGHT)
    asyncio.run(run())
    assert complete.await_count == 3 and pm.all_players[3].dead
    assert '请队友继续回复' not in str(ai.messages)
    assert '我建议选择4号' not in str(ai.messages[-4])
    assert not any('我建议选择4号' in str(call.args[0]) for call in runtime.tx.send.call_args_list)
    assert all(p.handled for p in pm.all_players[:3])


def test_mixed_wolves_reply_to_human_with_hard_budget_and_human_controls_kill(runtime, monkeypatch):
    received = asyncio.Queue()
    async def complete(messages):
        await received.put(json.loads(messages[1]['content']))
        return '{"commands":["chat 我建议选择3号", "杀害3"]}'
    pm, ai = make_players(runtime, monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER, runtime.Role.VILLAGER], (0, 2, 3), complete)
    human = pm.all_players[1]
    human.send = AsyncMock()
    monkeypatch.setattr(ai, 'WOLF_DEBOUNCE', 0)
    async def run():
        await pm.set_players_able_to_act(pm.player_dict[runtime.Role.WEREWOLF], runtime.Phase.NIGHT)
        task = asyncio.create_task(ai.act_pending(pm, runtime.Phase.NIGHT))
        await asyncio.wait_for(received.get(), 1)
        await human.chat(pm.chat_room, '为什么不考虑4号？')
        second = await asyncio.wait_for(received.get(), 1)
        assert '为什么不考虑4号' in json.dumps(second, ensure_ascii=False)
        await human.chat(pm.chat_room, '我更怀疑4号，先听听你的看法。')
        await asyncio.wait_for(received.get(), 1)
        await asyncio.wait_for(task, 1)
        assert not human.handled and not any(p.dead for p in pm.all_players)
        for _ in range(20):
            await human.chat(pm.chat_room, '再讨论一句')
        assert received.empty()
        funcs = {'get_target_player': pm.get_target_player, 'get_target_players': pm.get_target_players,
                 'get_chat_room': lambda: pm.chat_room}
        await human.handle_command('杀害4', runtime.Phase.NIGHT, funcs)
        await ai.finish_wolf_turn(pm)
    asyncio.run(run())
    assert pm.all_players[3].dead and not pm.all_players[2].dead
    assert '为什么不考虑4号' not in str(ai.messages[-3]) + str(ai.messages[-4])
    assert not any('我建议选择3号' in str(call.args[0]) for call in runtime.tx.send.call_args_list)


def test_human_kill_discards_inflight_ai_wolf_advice(runtime, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    async def complete(messages):
        started.set()
        await release.wait()
        return '{"commands":["chat 迟到的建议", "杀害3"]}'
    pm, ai = make_players(runtime, monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER, runtime.Role.VILLAGER], (0, 2, 3), complete)
    human = pm.all_players[1]
    human.send = AsyncMock()
    async def run():
        await pm.set_players_able_to_act(pm.player_dict[runtime.Role.WEREWOLF], runtime.Phase.NIGHT)
        task = asyncio.create_task(ai.act_pending(pm, runtime.Phase.NIGHT))
        await asyncio.wait_for(started.wait(), 1)
        funcs = {'get_target_player': pm.get_target_player, 'get_target_players': pm.get_target_players,
                 'get_chat_room': lambda: pm.chat_room}
        await human.handle_command('杀害4', runtime.Phase.NIGHT, funcs)
        release.set()
        await asyncio.wait_for(task, 1)
    asyncio.run(run())
    assert pm.all_players[3].dead and not pm.all_players[2].dead
    assert '迟到的建议' not in str(human.send.call_args_list)


def test_mixed_wolf_timeout_uses_existing_advice_without_extra_model_call(runtime, monkeypatch):
    advised = asyncio.Event()
    async def complete(messages):
        advised.set()
        return '{"commands":["chat 建议3号", "杀害3"]}'
    pm, ai = make_players(runtime, monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER], (0, 2), complete)
    pm.all_players[1].send = AsyncMock()
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 5), runtime.tx, pm)
    async def timeout(_):
        await advised.wait()
        await asyncio.sleep(0)
        return True
    monkeypatch.setattr(machine, 'wait_for_player_action', timeout)
    async def run():
        await pm.set_players_able_to_act(pm.player_dict[runtime.Role.WEREWOLF], runtime.Phase.NIGHT)
        await machine.wait_and_notify(1, 1, timeout_callback=lambda: machine.skip_rest_players(runtime.Phase.NIGHT))
    asyncio.run(run())
    assert pm.all_players[2].dead and pm.all_players[1].handled
    assert machine.ai_task is None


def test_mixed_wolves_handoff_executes_existing_ai_advice(runtime, monkeypatch):
    advised = asyncio.Event()

    async def complete(messages):
        advised.set()
        return '{"commands":["chat 建议3号", "杀害3"]}'

    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER],
        (0,),
        complete,
    )
    human, target = pm.all_players[1], pm.all_players[2]
    human.send = AsyncMock()
    monkeypatch.setattr(ai, 'WOLF_DEBOUNCE', 0)

    async def run():
        await pm.set_players_able_to_act(
            pm.player_dict[runtime.Role.WEREWOLF],
            runtime.Phase.NIGHT,
        )
        task = asyncio.create_task(ai.act_pending(pm, runtime.Phase.NIGHT))
        await asyncio.wait_for(advised.wait(), 1)
        await human.chat(pm.chat_room, '交给你决定')
        await asyncio.wait_for(task, 1)

    asyncio.run(run())
    assert target.dead and human.handled


def test_lone_ai_wolf_does_not_send_fake_team_chat(runtime, monkeypatch):
    complete = AsyncMock(return_value='{"commands":["chat 我建议2号", "杀害2"]}')
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.WEREWOLF, runtime.Role.VILLAGER], (0, 1), complete)
    async def run():
        await pm.set_players_able_to_act([pm.all_players[0]], runtime.Phase.NIGHT)
        await ai.act_pending(pm, runtime.Phase.NIGHT)
    asyncio.run(run())
    assert complete.await_count == 1 and pm.all_players[1].dead
    assert '我建议2号' not in str(ai.messages)


def test_ai_context_and_history_have_hard_size_limits(runtime, monkeypatch):
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.SEER])
    for _ in range(200):
        ai.observe_public('群聊' * 5000)
    ai.observe_private(-1, '查验结果：2号为好人')
    payload = json.loads(ai.request(pm.all_players[0], runtime.Phase.DAY)[1]['content'])
    assert len(ai.messages[-1]) <= ai.MAX_HISTORY
    assert sum(len(m['text']) for m in payload['messages']) <= 6000
    assert '查验结果：2号为好人' in str(payload)


def test_public_safe_context_excludes_wolf_chat_but_keeps_it_for_night(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER],
        ai_indexes=(0, 1),
    )
    wolf = pm.all_players[0]
    ai.observe_private(wolf.id, '我准备自刀', 'wolf_chat')
    ai.observe_private(wolf.id, '🔪 您杀害了玩家3。')
    night_payload = json.loads(ai.request(wolf, runtime.Phase.NIGHT, manager=pm)[1]['content'])
    public_payload = json.loads(ai.request(
        wolf,
        runtime.Phase.MORNING,
        manager=pm,
        public_safe=True,
    )[1]['content'])
    assert '自刀' in json.dumps(night_payload, ensure_ascii=False)
    assert '杀害了玩家3' in json.dumps(night_payload, ensure_ascii=False)
    assert '自刀' not in json.dumps(public_payload, ensure_ascii=False)
    assert '杀害了玩家3' not in json.dumps(public_payload, ensure_ascii=False)


def test_public_context_keeps_election_phase_and_sheriff_transfer_rule(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.RIDER],
        ai_indexes=(0,),
    )
    actor, rider = pm.all_players
    actor.set_chief(True)
    ai.observe_public(f'{rider.name} 弃权', phase=runtime.Phase.ELECTION)
    payload = json.loads(ai.request(actor, runtime.Phase.MORNING, manager=pm)[1]['content'])
    assert payload['sheriff'] == {'seat': actor.seat, 'name': actor.name}
    assert '警长死亡后' in payload['sheriff_rule']
    assert '移交' in payload['sheriff_rule']
    event = next(
        item for item in payload['messages']
        if item['text'] == f'{rider.name} 弃权'
    )
    assert event['phase'] == runtime.Phase.ELECTION.value
    system = ai.request(actor, runtime.Phase.MORNING, manager=pm)[0]['content']
    assert '不能当成白天放逐投票的弃权' in system


def test_rider_role_context_marks_duel_as_current_speech_phase_only(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.RIDER, runtime.Role.VILLAGER],
        ai_indexes=(0,),
    )
    rider = pm.all_players[0]
    payload = json.loads(ai.request(rider, runtime.Phase.MORNING, manager=pm)[1]['content'])
    assert payload['role_context']['can_duel_now'] is True
    assert '自己的白天发言阶段' in payload['role_context']['duel_rule']

    daytime = json.loads(ai.request(rider, runtime.Phase.DAY, manager=pm)[1]['content'])
    assert daytime['role_context']['can_duel_now'] is False


def test_public_speech_is_separate_from_structured_claims(runtime, monkeypatch):
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER], ai_indexes=(0,))
    ai.observe_public('玩家1：我是雪豹村民')
    ai.observe_public('🤖舒曼是真正的骑士！')
    assert ai.messages[pm.all_players[0].id][-2]['kind'] == 'public_claim'
    assert ai.messages[pm.all_players[0].id][-1]['kind'] == 'public_role_proof'
    assert ai.context.public_kind('玩家1：我是雪豹村民') == 'public_speech'
    assert ai.context.public_kind('🤖舒曼是真正的骑士！') == 'public_role_proof'
    assert ai.context.public_kind('💪 🤖贝多芬（牢大(猎人)）肘击了🤖舒曼！') == 'public_role_proof'
    assert ai.context.public_kind('😹 🤖门德尔松 自爆了身份，原来他是 傻豹(白痴)！！！') == 'public_role_proof'


def test_public_seer_claim_is_structured_without_becoming_authoritative(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.SEER, runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
    )
    seer, target, other = pm.all_players
    ai.observe_public(
        f'{seer.name}：我是训豹师，首夜验了{target.seat}号{target.name}，是雪豹阵营好人',
        phase=runtime.Phase.MORNING,
    )
    ai.observe_public(
        f'{seer.name}：我认为{other.name}验了{target.name}，是好人',
        phase=runtime.Phase.MORNING,
    )

    payload = json.loads(ai.request(seer, runtime.Phase.DAY, manager=pm)[1]['content'])
    assert payload['public_role_facts'] == []
    assert payload['public_claims'] == [{
        'claim_id': 1,
        'speaker': seer.name,
        'claimed_role': runtime.Role.SEER.value,
        'target': {
            'seat': target.seat,
            'name': target.name,
        },
        'result': 'good',
        'phase': runtime.Phase.MORNING.value,
        'round_id': 0,
        'text': f'我是训豹师，首夜验了{target.seat}号{target.name}，是雪豹阵营好人',
    }]
    system = ai.request(seer, runtime.Phase.DAY, manager=pm)[0]['content']
    assert '只表示它尚待验证' in system
    assert '不能据此说“金水不成立”' in system
    assert '警长死亡或夜间遇害只证明该玩家出局' in system


def test_human_seer_claim_is_recorded_and_reversal_is_rejected(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.SEER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
    )
    observer, seer, target = pm.all_players
    ai.observe_public(
        f'{seer.name}：我是训豹师预言家，我昨天查同样上警的{target.name}，'
        '他是猎豹人阵营，查杀！',
        phase=runtime.Phase.MORNING,
        manager=pm,
    )

    payload = json.loads(ai.request(observer, runtime.Phase.DAY, manager=pm)[1]['content'])
    assert payload['public_claims'] == [{
        'claim_id': 1,
        'speaker': seer.name,
        'claimed_role': runtime.Role.SEER.value,
        'target': {
            'seat': target.seat,
            'name': target.name,
        },
        'result': 'wolf',
        'phase': runtime.Phase.MORNING.value,
        'round_id': 0,
        'text': f'我是训豹师预言家，我昨天查同样上警的{target.name}，他是猎豹人阵营，查杀！',
    }]
def test_public_role_proof_parses_real_events_without_promoting_speech_claims(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [
            runtime.Role.WEREWOLF,
            runtime.Role.RIDER,
            runtime.Role.HUNTER,
            runtime.Role.NERD,
            runtime.Role.WHITE_WOLF,
            runtime.Role.VILLAGER,
        ],
        ai_indexes=(0,),
    )
    wolf, rider, hunter, nerd, white_wolf, _ = pm.all_players
    ai.observe_public(f'⚔️ {rider.name}（{runtime.Role.RIDER.value}）是真正的骑士！')
    ai.observe_public(
        f'⚔️ {rider.name}（{runtime.Role.RIDER.value}）决斗{wolf.name}成功，是真正的骑士！'
    )
    ai.observe_public(f'💪 {hunter.name}（{runtime.Role.HUNTER.value}）肘击了{wolf.name}！')
    ai.observe_public(f'🤓 {nerd.name} 自爆了身份，原来他是 {runtime.Role.NERD.value}！！！')
    ai.observe_public(f'🥷👑 {white_wolf.name}（{runtime.Role.WHITE_WOLF.value}）自爆并带走了{rider.name}。')
    ai.observe_public(f'{white_wolf.name}：我是真正的骑士')

    payload = json.loads(ai.request(wolf, runtime.Phase.NIGHT, manager=pm)[1]['content'])
    facts = {item['name']: item for item in payload['public_role_facts']}
    assert facts[rider.name]['role'] == runtime.Role.RIDER.value
    assert facts[hunter.name]['role'] == runtime.Role.HUNTER.value
    assert facts[nerd.name]['role'] == runtime.Role.NERD.value
    assert facts[white_wolf.name]['role'] == runtime.Role.WHITE_WOLF.value
    assert next(
        item for item in payload['public_action_facts']
        if item['action'] == 'rider_duel_success'
    ) == {
        'action': 'rider_duel_success',
        'actor': rider.name,
        'target': wolf.name,
        'result': '目标是狼人，目标出局，骑士存活',
    }
    assert ai.context.public_kind(f'{white_wolf.name}：我是真正的骑士') == 'public_speech'


def test_witch_context_states_first_night_self_save_and_one_potion_rule(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WITCH, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
    )
    witch = pm.all_players[0]
    witch.night_number = 1
    witch.set_dead(True, 'wolf')

    payload = json.loads(ai.request(witch, runtime.Phase.NIGHT, manager=pm)[1]['content'])
    assert payload['role_context']['self_save_allowed_tonight'] is True
    assert payload['role_context']['can_use_save'] is True
    assert payload['role_context']['can_use_poison'] is True
    assert '仅首夜可自救' in payload['role_context']['self_save_rule']
    assert '每晚只能使用一种' in payload['role_context']['potion_rule']


def test_white_wolf_context_includes_public_priority_targets_and_self_destruct_window(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WHITE_WOLF, runtime.Role.RIDER, runtime.Role.VILLAGER],
        ai_indexes=(0,),
    )
    white_wolf, rider, _ = pm.all_players
    ai.observe_public(f'😻 {rider.name}（{runtime.Role.RIDER.value}）是真正的骑士！')

    payload = json.loads(ai.request(white_wolf, runtime.Phase.MORNING, manager=pm)[1]['content'])
    assert payload['role_context']['can_self_destruct'] is True
    assert payload['role_context']['public_priority_targets'] == [{
        'seat': rider.seat,
        'name': rider.name,
        'role': runtime.Role.RIDER.value,
        'alive': True,
    }]
    assert '预言家、女巫出局不等于神职全灭' in payload['role_context']['decision_rule']


def test_ai_wolf_context_contains_team_and_live_vote_counts(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER],
        ai_indexes=(0,),
    )
    wolf = pm.all_players[0]
    payload = json.loads(ai.request(wolf, runtime.Phase.DAY, manager=pm)[1]['content'])
    assert payload['team_context'] == {
        'camp': runtime.player.Kind.WEREWOLF.value,
        'alive_wolves': 2,
        'alive_good': 1,
        'teammates': [{'seat': 2, 'name': '玩家2'}],
        'public_civilian_targets': [],
        'public_god_targets': [],
        'instruction': (
            '狼人存活数已经占优，投票和击杀都应优先结束对局，避免把票投给狼队友；'
            '若 priority_targets 中有存活目标，刀口应优先考虑这些公开确认的关键神职。'
        ),
        'public_speech_rule': (
            '未公开认狼前，公开发言不得承认自己是狼、要求别人投自己或主动送票；'
            '应伪装成好人或保持未确认身份。只有程序已经公开证明你的狼人身份时才可承认。'
        ),
    }


def test_ai_wolf_context_prioritizes_only_publicly_confirmed_gods(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.RIDER, runtime.Role.VILLAGER],
        ai_indexes=(0,),
    )
    wolf, rider, _ = pm.all_players
    payload = json.loads(ai.request(wolf, runtime.Phase.NIGHT, manager=pm)[1]['content'])
    assert 'priority_targets' not in payload['team_context']

    ai.observe_public(f'😻 {rider.name}（{runtime.Role.RIDER.value}）是真正的骑士！')
    payload = json.loads(ai.request(wolf, runtime.Phase.NIGHT, manager=pm)[1]['content'])
    assert payload['team_context']['priority_targets'] == [{
        'seat': rider.seat,
        'name': rider.name,
        'role': runtime.Role.RIDER.value,
        'alive': True,
    }]


def test_wolf_team_context_keeps_structured_night_actions_for_public_speech(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER],
        ai_indexes=(0, 1),
    )
    first_wolf, second_wolf, _ = pm.all_players
    ai.record_action(
        first_wolf.id,
        runtime.Phase.NIGHT,
        '杀害2',
        'executed',
        outcome='目标=玩家2;目标已出局=True',
        visibility='wolf_team',
    )
    payload = json.loads(
        ai.request(second_wolf, runtime.Phase.MORNING, manager=pm, public_safe=True)[1]['content']
    )
    assert payload['team_context']['team_actions'] == [{
        'actor': first_wolf.name,
        'phase': runtime.Phase.NIGHT.value,
        'command': '杀害2',
        'status': 'executed',
        'outcome': '目标=玩家2;目标已出局=True',
    }]
    assert '不能把它当作公开证据' in ai.request(
        second_wolf, runtime.Phase.MORNING, manager=pm, public_safe=True
    )[0]['content']


def test_wolf_public_speech_cannot_expose_self_or_teammates(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WHITE_WOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER],
        ai_indexes=(0, 1),
    )
    white_wolf, teammate, _ = pm.all_players
    with pytest.raises(ValueError, match='不得承认'):
        ai.policy.validate_wolf_public_speech(
            white_wolf,
            runtime.Phase.MORNING,
            f'我是白狼王，{teammate.name}是我狼队友，我要自爆。',
        )
    ai.policy.validate_wolf_public_speech(
        white_wolf,
        runtime.Phase.MORNING,
        '我认为海顿的预言家线还需要继续听发言。',
    )


def test_wolf_team_uses_public_god_target_over_equal_villager_proposal(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.RIDER, runtime.Role.VILLAGER],
        ai_indexes=(0, 1),
    )
    first_wolf, second_wolf, rider, villager = pm.all_players
    ai.observe_public(f'😻 {rider.name}（{runtime.Role.RIDER.value}）是真正的骑士！')

    async def run():
        await pm.set_players_able_to_act(pm.player_dict[runtime.Role.WEREWOLF], runtime.Phase.NIGHT)
        wolves = list(pm.chat_room)
        ai.wolf_round = {
            'manager': pm,
            'night': pm.night_number,
            'wolves': wolves,
            'humans': set(),
            'proposals': {first_wolf.id: villager, second_wolf.id: rider},
            'event': asyncio.Event(),
            'handoff': False,
        }
        await ai.finish_wolf_turn(pm)

    asyncio.run(run())
    assert rider.dead and not villager.dead


def test_ai_request_includes_authoritative_speech_turn_state(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(0,),
    )
    first, second, third = pm.all_players
    pm.set_speech_order([first, second, third])
    pm.mark_speech_spoken(first)

    async def prepare():
        await pm.set_players_able_to_act([second], runtime.Phase.MORNING)

    asyncio.run(prepare())
    payload = json.loads(ai.request(first, runtime.Phase.MORNING, manager=pm)[1]['content'])
    assert payload['turn_state']['spoken'] == [first.seat]
    assert payload['turn_state']['current'] == [second.seat]
    assert payload['turn_state']['not_spoken'] == [second.seat, third.seat]


def test_ai_request_compacts_non_self_role_definitions(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
    )
    villager, _ = pm.all_players

    payload = json.loads(
        ai.request(villager, runtime.Phase.DAY, manager=pm)[1]['content']
    )

    assert 'phases' in payload['role_catalog'][runtime.Role.VILLAGER.value]
    assert 'phases' not in payload['role_catalog'][runtime.Role.WEREWOLF.value]
    assert payload['role_catalog'][runtime.Role.WEREWOLF.value]['abilities']


def test_vote_context_keeps_all_current_day_speeches_beyond_history_budget(runtime, monkeypatch):
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER] * 11,
        ai_indexes=(0,),
    )
    observer = pm.all_players[0]
    ai.observe_public(
        f'------🙀🙀🙀第1天🙀🙀🙀------\n{pm.alive_players()}',
        phase=runtime.Phase.MORNING,
        manager=pm,
    )
    for index, speaker in enumerate(pm.all_players[1:], 1):
        ai.observe_public(
            f'{speaker.name}：第{index}段发言，' + ('发言内容' * 90),
            phase=runtime.Phase.MORNING,
            manager=pm,
        )

    payload = json.loads(ai.request(observer, runtime.Phase.DAY, manager=pm)[1]['content'])
    assert payload['current_round_context_complete'] is True
    serialized = json.dumps(payload['messages'], ensure_ascii=False)
    assert all(
        f'第{index}段发言' in serialized
        for index in range(1, len(pm.all_players))
    )


def test_dead_ai_sheriff_transfers_badge_to_a_living_candidate(runtime, monkeypatch):
    complete = AsyncMock(return_value='{"target":"2"}')
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(0,),
        complete=complete,
    )
    sheriff, successor = pm.all_players
    sheriff.set_chief(True)
    sheriff.set_dead(True, 'vote')
    machine = runtime.game.StateMachine(
        runtime.game.GameMode(runtime.Mode.STANDARD, 8),
        runtime.tx,
        pm,
    )

    asyncio.run(machine.resolve_sheriff_transfer())
    assert not sheriff._is_chief
    assert successor._is_chief
    assert complete.await_count == 1
    assert any('将警徽移交给' in str(call.args[0]) for call in runtime.tx.send.call_args_list)


def test_dead_sheriff_without_legal_successor_destroys_badge(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER],
        ai_indexes=(),
    )
    sheriff = pm.all_players[0]
    sheriff.set_chief(True)
    sheriff.set_dead(True, 'wolf')
    machine = runtime.game.StateMachine(
        runtime.game.GameMode(runtime.Mode.STANDARD, 8),
        runtime.tx,
        pm,
    )

    asyncio.run(machine.resolve_sheriff_transfer())
    assert not sheriff._is_chief
    assert any('警徽已销毁' in str(call.args[0]) for call in runtime.tx.send.call_args_list)


def test_human_dead_sheriff_receives_private_transfer_instructions(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(),
    )
    sheriff, successor = pm.all_players
    sheriff.set_chief(True)
    sheriff.set_dead(True, 'wolf')
    sheriff.send = AsyncMock()
    monkeypatch.setattr(runtime.game, 'wait_for', AsyncMock(return_value='移交给2号'))
    machine = runtime.game.StateMachine(
        runtime.game.GameMode(runtime.Mode.STANDARD, 8),
        runtime.tx,
        pm,
    )

    asyncio.run(machine.resolve_sheriff_transfer())
    assert successor._is_chief and not sheriff._is_chief
    sheriff.send.assert_awaited_once()
    assert '发放警徽' not in sheriff.send.await_args.args[0]
    assert '移交 玩家序号' in sheriff.send.await_args.args[0]
    assert any('请警长' in str(call.args[0]) for call in runtime.tx.send.call_args_list)


def test_wolf_chat_room_cannot_include_other_night_roles(runtime, monkeypatch):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.SEER], (0, 1, 2))
    async def run():
        await pm.set_players_able_to_act(pm.player_dict[runtime.Role.WEREWOLF], runtime.Phase.NIGHT)
        assert len(pm.chat_room) == 2
        for wolf in pm.chat_room:
            wolf.set_handled(True)
        await pm.set_players_able_to_act([pm.all_players[2]], runtime.Phase.NIGHT)
        assert pm.chat_room == []
    asyncio.run(run())


def test_mixed_wolf_budget_is_team_wide_and_human_can_name_another_ai(runtime, monkeypatch):
    calls = asyncio.Queue()
    async def complete(messages):
        payload = json.loads(messages[1]['content'])
        await calls.put(payload)
        return '{"commands":["chat 建议5号", "杀害5"]}'
    pm, ai = make_players(runtime, monkeypatch,
        [runtime.Role.WEREWOLF] * 4 + [runtime.Role.VILLAGER], (0, 1, 2, 4), complete)
    human = pm.all_players[3]
    human.send = AsyncMock()
    monkeypatch.setattr(ai, 'WOLF_DEBOUNCE', 0)
    async def run():
        await pm.set_players_able_to_act(pm.player_dict[runtime.Role.WEREWOLF], runtime.Phase.NIGHT)
        task = asyncio.create_task(ai.act_pending(pm, runtime.Phase.NIGHT))
        opening = await asyncio.wait_for(calls.get(), 1)
        assert opening['name'] == '玩家1'
        await human.chat(pm.chat_room, '玩家2，你怎么看？')
        reply = await asyncio.wait_for(calls.get(), 1)
        assert reply['name'] == '玩家2'
        await human.chat(pm.chat_room, '玩家3，再说一下理由。')
        reply2 = await asyncio.wait_for(calls.get(), 1)
        assert reply2['name'] == '玩家3'
        await asyncio.wait_for(task, 1)
        await ai.act_pending(pm, runtime.Phase.NIGHT)
        assert calls.empty()
        assert not human.handled and not pm.all_players[4].dead
        for payload in (opening, reply, reply2):
            assert sum(len(item['text']) for item in payload['messages']) <= 3600
    asyncio.run(run())


@pytest.mark.parametrize('count', [6, 7, 8, 9])
def test_super_rider_has_good_winning_path_against_fresh_rider_night_kills(runtime, monkeypatch, count):
    config = runtime.game.GameMode(runtime.Mode.SUPER_RIDER, count)
    roles = config.generate_role_list()
    pm, _ = make_players(runtime, monkeypatch, roles, tuple(range(count)))
    async def run():
        while True:
            wolves = [p for p in pm.player_list if p.role == runtime.Role.WEREWOLF and not p.dead]
            if not wolves:
                break
            fresh = [p for p in pm.player_list if p.role == runtime.Role.RIDER and not p.have_dueled and not p.dead]
            victim = fresh[0] if fresh else next(p for p in pm.player_list if p.role == runtime.Role.RIDER)
            await pm.set_players_able_to_act(wolves, runtime.Phase.NIGHT)
            await wolves[0].kill(pm.chat_room, victim)
            await pm.refresh()
            fresh = [p for p in pm.player_list if p.role == runtime.Role.RIDER and not p.have_dueled]
            if fresh:
                assert await fresh[0].battle(wolves[0])
                await pm.refresh()
            else:
                # 剩余骑士都已经通过成功决斗亮明身份，仍可用票数优势放逐最后一狼。
                riders = [p for p in pm.player_list if p.role == runtime.Role.RIDER]
                assert len(riders) > len(wolves)
                assert all(p.have_dueled for p in riders)
                await pm.set_players_able_to_act(pm.player_list, runtime.Phase.DAY)
                for rider in riders:
                    await rider.vote_at_day(wolves[0])
                for wolf in wolves:
                    await wolf.vote_at_day(riders[0])
                await pm.end_vote_at_day()
                await pm.refresh()
        assert config.check_victory(pm) == (True, runtime.player.Kind.VILLAGER)
    asyncio.run(run())


@pytest.mark.parametrize('count', [6, 7, 8, 9])
def test_super_rider_misjudgments_still_allow_wolf_win(runtime, monkeypatch, count):
    config = runtime.game.GameMode(runtime.Mode.SUPER_RIDER, count)
    pm, _ = make_players(runtime, monkeypatch, config.generate_role_list(), tuple(range(count)))
    async def run():
        riders = [p for p in pm.player_list if p.role == runtime.Role.RIDER]
        for rider in riders[:-1]:
            assert await rider.battle(riders[-1])
        await pm.refresh()
        wolves = [p for p in pm.player_list if p.role == runtime.Role.WEREWOLF]
        assert await riders[-1].battle(wolves[0])
        await pm.refresh()
        wolves = [p for p in pm.player_list if p.role == runtime.Role.WEREWOLF]
        await pm.set_players_able_to_act(wolves, runtime.Phase.NIGHT)
        await wolves[0].kill(pm.chat_room, riders[-1])
        assert config.check_victory(pm) == (True, runtime.player.Kind.WEREWOLF)
    asyncio.run(run())


def test_draw_restores_accounts_and_does_not_update_leaderboard(runtime, monkeypatch):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.HUNTER, runtime.Role.WEREWOLF], (0, 1))
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.SUPER_HUNTER, 5), runtime.tx, pm)
    machine.winner = 'None'
    result = AsyncMock()
    monkeypatch.setattr(machine, 'game_result', result)
    asyncio.run(machine.begin_end())
    result.assert_not_awaited()
    assert runtime.tx.ban.await_count == runtime.tx.set_name.await_count == 2
    assert any(
        '😿 无人取得胜利...' in str(call.args[0])
        and '📊 本局评分' in str(call.args[0])
        for call in runtime.tx.send.call_args_list
    )


def test_game_result_awards_only_human_winners_with_stable_match_id(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.VILLAGER],
        ai_indexes=(1,),
    )
    human, ai_player = pm.all_players
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 5), runtime.tx, pm)
    award = Mock(return_value={'awarded': 3})
    update = Mock()
    finalize = Mock()
    monkeypatch.setattr(runtime.game, 'award_game_win', award)
    monkeypatch.setattr(runtime.game, 'PlayerDatabase', lambda *args: SimpleNamespace(
        update_player_stats=update,
        finalize_game=finalize,
    ))
    monkeypatch.setattr(nonebot, 'get_bot', lambda: SimpleNamespace(self_id=99))
    from src.vendors.nonebot_plugin_werewolf.scoring import PlayerScore

    scores = [
        PlayerScore(human, 88, ['参与放逐敌对阵营'], []),
        PlayerScore(ai_player, 72, [], []),
    ]
    asyncio.run(machine.game_result([human, ai_player], [], scores=scores))
    award.assert_called_once()
    assert award.call_args.kwargs['user_id'] == human.id
    assert award.call_args.kwargs['event_id'] == machine.reward_event_id
    assert award.call_args.kwargs['game'] == 'werewolf'
    update.assert_called_once_with(human.id, wins=1, losses=0)
    settlement = str(runtime.tx.send.call_args_list[0].args[0])
    assert '📈游戏结算' in settlement
    assert f'{runtime.player.role_emojis[human.role]} {human.role.value}' in settlement
    assert f'{runtime.player.role_emojis[ai_player.role]} {ai_player.role.value}' in settlement
    assert '📊 本局评分' in settlement
    assert '88分' in settlement


def test_game_end_does_not_send_score_separately_from_settlement(runtime, monkeypatch):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.SEER, runtime.Role.WEREWOLF],
        ai_indexes=(),
    )
    machine = runtime.game.StateMachine(
        runtime.game.GameMode(runtime.Mode.STANDARD, 5),
        runtime.tx,
        pm,
    )
    machine.winner = runtime.player.Kind.VILLAGER
    machine.game_result = AsyncMock()

    asyncio.run(machine.begin_end())

    score_messages = [
        str(call.args[0])
        for call in runtime.tx.send.call_args_list
        if '📊 本局评分' in str(call.args[0])
    ]
    assert score_messages == []


def test_game_settlement_includes_new_achievements(runtime, monkeypatch, tmp_path):
    from src.support import achievements

    monkeypatch.setattr(
        achievements,
        'ACHIEVEMENT_DB_PATH',
        tmp_path / 'achievements.db',
    )
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(1,),
    )
    machine = runtime.game.StateMachine(
        runtime.game.GameMode(runtime.Mode.STANDARD, 5),
        runtime.tx,
        pm,
    )
    machine.winner = runtime.player.Kind.VILLAGER
    monkeypatch.setattr(runtime.game, 'award_game_win', Mock())
    monkeypatch.setattr(runtime.game, 'save_game_settlement', Mock())
    monkeypatch.setattr(runtime.game, 'PlayerDatabase', lambda *args: SimpleNamespace(
        update_player_stats=Mock(),
        finalize_game=Mock(),
    ))
    monkeypatch.setattr(nonebot, 'get_bot', lambda: SimpleNamespace(self_id=99))

    asyncio.run(machine.begin_end())

    settlement = next(
        str(call.args[0])
        for call in runtime.tx.send.call_args_list
        if '📈游戏结算' in str(call.args[0])
    )
    assert '📊 本局评分' in settlement
    assert '🏆 新成就' in settlement
    assert '初入豹群' in settlement


def test_ai_post_game_comments_are_one_plain_group_message(runtime, monkeypatch):
    complete = AsyncMock(side_effect=[
        '{"comment":"这局学到了。"}',
        '{"comment":"下次再战。"}',
    ])
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF],
        ai_indexes=(0, 1),
        complete=complete,
    )
    comments = asyncio.run(ai.send_post_game_comments(runtime.tx, runtime.player.Kind.VILLAGER.value))
    assert len(comments) == 2
    assert any(
        '🤖 AI 赛后感想' in str(call.args[0])
        for call in runtime.tx.send.call_args_list
    )
    assert not hasattr(runtime.tx, 'send_forward_msg')
    assert complete.await_count == 2


def test_model_adapter_limits_wolf_advice_output(runtime, monkeypatch):
    import src.services.werewolf as service
    from src.services._ai import assistant, model_requests
    client = SimpleNamespace(with_options=lambda **kwargs: 'client')
    server = SimpleNamespace(model='model', temperature=0.3, _get_client_for_model=lambda _: client)
    monkeypatch.setattr(assistant, 'get_ai_assistant_manager', lambda: SimpleNamespace(get_group_server=lambda _: server))
    complete = AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{}'))]))
    monkeypatch.setattr(model_requests, 'create_completion', complete)
    messages = [{'role': 'system', 'content': '狼人'}, {'role': 'user', 'content': '{"wolf_turn": {}}'}]
    asyncio.run(service._ai_completion(123)(messages))
    assert complete.call_args.kwargs['max_tokens'] == 180
    messages = [{'role': 'system', 'content': '村民'}, {'role': 'user', 'content': '{"phase":"白天"}'}]
    asyncio.run(service._ai_completion(123)(messages))
    assert complete.call_args.kwargs['max_tokens'] == 300


def test_two_wolf_commits_cannot_kill_twice_during_private_receipts(runtime, monkeypatch):
    pm, _ = make_players(runtime, monkeypatch,
        [runtime.Role.WEREWOLF, runtime.Role.WEREWOLF, runtime.Role.VILLAGER, runtime.Role.VILLAGER], (0, 1, 2, 3))
    first, second, victim1, victim2 = pm.all_players
    entered, release = asyncio.Event(), asyncio.Event()
    async def delayed_receipt(message):
        entered.set()
        await release.wait()
    second.send = delayed_receipt
    async def run():
        await pm.set_players_able_to_act(pm.player_dict[runtime.Role.WEREWOLF], runtime.Phase.NIGHT)
        # 行动通知也会使用私聊，仅对定刀回执设置阻塞。
        first_task = asyncio.create_task(first.kill(pm.chat_room, victim1))
        await asyncio.wait_for(entered.wait(), 1)
        assert not await second.kill(pm.chat_room, victim2)
        release.set()
        assert await first_task
    second.notice = AsyncMock()
    asyncio.run(run())
    assert victim1.dead and not victim2.dead


def test_ai_speech_prompt_accepts_over_80_without_counting_name_prefix(
        runtime, monkeypatch):
    body = '甲' * 119 + '。'
    complete = AsyncMock(return_value=json.dumps({
        'speech': body,
        'commands': ['完毕'],
    }))
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
        complete=complete,
    )
    actor = pm.all_players[0]
    actor.name = '这是一个不应占用发言正文额度的玩家名字'
    system_prompt = ai.request(
        actor,
        runtime.Phase.MORNING,
        manager=pm,
    )[0]['content']
    assert '普通目标不超过80字' in system_prompt
    assert '程序硬上限160字' in system_prompt

    async def run():
        await pm.set_players_able_to_act([actor], runtime.Phase.MORNING)
        await ai.act_pending(pm, runtime.Phase.MORNING)

    asyncio.run(run())
    assert actor.handled
    assert complete.await_count == 1
    speech_messages = [
        str(call.args[0])
        for call in runtime.tx.send.call_args_list
        if body in str(call.args[0])
    ]
    assert len(speech_messages) == 1
    prefix, separator, sent_body = speech_messages[0].partition('：')
    assert separator
    assert actor.name in prefix and '🤖' in prefix
    assert len(prefix) > 20
    assert sent_body == body and len(sent_body) == 120


def test_ai_overlong_speech_keeps_complete_sentences_without_extra_model_call(
        runtime, monkeypatch):
    first = '甲' * 99 + '。'
    second = '乙' * 79 + '！'
    body = first + second
    complete = AsyncMock(return_value=json.dumps({
        'speech': body,
        'commands': ['完毕'],
    }))
    pm, ai = make_players(
        runtime,
        monkeypatch,
        [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
        ai_indexes=(0,),
        complete=complete,
    )
    actor = pm.all_players[0]

    async def run():
        await pm.set_players_able_to_act([actor], runtime.Phase.MORNING)
        await ai.act_pending(pm, runtime.Phase.MORNING)

    asyncio.run(run())
    assert complete.await_count == 1
    speech_messages = [
        str(call.args[0])
        for call in runtime.tx.send.call_args_list
        if first in str(call.args[0])
    ]
    assert len(speech_messages) == 1
    assert speech_messages[0].endswith(f'：{first}')
    assert second not in speech_messages[0]
    assert runtime.AIPlayers._bounded_speech('无' * 200) == '无' * 160
    assert runtime.AIPlayers._bounded_speech('长' * 170 + '。短句。') == '长' * 160


@pytest.mark.parametrize(
    'shoot_last_wolf, expected_winner',
    [
        (True, 'VILLAGER'),
        (False, 'WEREWOLF'),
    ],
)
def test_standard_last_god_hunter_finishes_shot_or_skip_before_victory(
        runtime, monkeypatch, shoot_last_wolf, expected_winner):
    pm, _ = make_players(
        runtime,
        monkeypatch,
        [
            runtime.Role.HUNTER,
            runtime.Role.SEER,
            runtime.Role.VILLAGER,
            runtime.Role.VILLAGER,
            runtime.Role.WEREWOLF,
        ],
        ai_indexes=(),
    )
    hunter, seer, _, _, wolf = pm.all_players
    seer.set_dead(True, 'wolf')
    hunter.set_dead(True, 'vote')
    config = runtime.game.GameMode(runtime.Mode.STANDARD, 5)
    assert config.check_victory(pm) == (
        True,
        runtime.player.Kind.WEREWOLF,
    )
    machine = runtime.game.StateMachine(config, runtime.tx, pm)
    acted = []

    async def action(*args, **kwargs):
        actor = pm.players_able_to_act[0]
        acted.append(actor)
        funcs = {
            'get_target_player': pm.get_target_player,
            'get_target_players': pm.get_target_players,
            'get_chat_room': lambda: pm.chat_room,
        }
        command = (
            f'肘击{pm.all_players.index(wolf) + 1}'
            if shoot_last_wolf
            else '跳过'
        )
        await actor.handle_command(command, runtime.Phase.DUSK, funcs)

    monkeypatch.setattr(machine, 'wait_and_notify', action)
    asyncio.run(machine.begin_dusk())
    assert acted == [hunter]
    assert machine.check_game_end()
    assert machine.winner == getattr(runtime.player.Kind, expected_winner)
    assert wolf.dead is shoot_last_wolf


@pytest.mark.parametrize(
    'with_villagers, expected_winner',
    [
        (
            True,
            'VILLAGER',
        ),
        (
            False,
            'NONE',
        ),
    ],
)
def test_standard_night_finishes_witch_poison_and_last_wolf_before_victory(
        runtime, monkeypatch, with_villagers, expected_winner):
    roles = [
        runtime.Role.WEREWOLF,
        runtime.Role.WITCH,
    ]
    if with_villagers:
        roles.extend([runtime.Role.VILLAGER] * 3)
    pm, _ = make_players(
        runtime,
        monkeypatch,
        roles,
        ai_indexes=tuple(range(len(roles))),
    )
    wolf, witch = pm.all_players[:2]
    config = runtime.game.GameMode(runtime.Mode.STANDARD, 5)
    machine = runtime.game.StateMachine(config, runtime.tx, pm)
    turns = []
    temporary_results = []

    async def action(*args, **kwargs):
        actor = pm.players_able_to_act[0]
        turns.append(actor)
        if actor is witch:
            temporary_results.append(config.check_victory(pm))
        funcs = {
            'get_target_player': pm.get_target_player,
            'get_target_players': pm.get_target_players,
            'get_chat_room': lambda: pm.chat_room,
        }
        command = '杀害2' if actor is wolf else '毒害1'
        await actor.handle_command(command, runtime.Phase.NIGHT, funcs)

    monkeypatch.setattr(machine, 'wait_and_notify', action)
    asyncio.run(machine.begin_night())
    assert turns == [wolf, witch]
    assert temporary_results == [(
        True,
        runtime.player.Kind.WEREWOLF,
    )]
    assert wolf.dead and witch.dead
    assert machine.check_game_end()
    expected = (
        'None'
        if expected_winner == 'NONE'
        else getattr(runtime.player.Kind, expected_winner)
    )
    assert machine.winner == expected


def test_quota_exhaustion_terminates_whole_game_once_with_notice_and_refund(
        runtime, monkeypatch):
    import src.services.werewolf as service
    from src.vendors.nonebot_plugin_werewolf import player_manager

    class QuotaExceededError(Exception):
        status_code = 402

    complete = AsyncMock(side_effect=QuotaExceededError('Insufficient Balance'))
    tx = runtime.tx
    tx.transform_in = AsyncMock()
    tx.transform_out = AsyncMock()
    player_db = SimpleNamespace(
        update_db=AsyncMock(),
        get_player_name=lambda player_id: f'原名{player_id}',
    )
    monkeypatch.setattr(runtime.game, 'PlayerDatabase', lambda *args: player_db)
    monkeypatch.setattr(player_manager, 'PlayerDatabase', lambda: player_db)
    monkeypatch.setattr(runtime.game.random, 'shuffle', lambda values: None)
    points_db = SimpleNamespace(
        refund_points_cost=Mock(return_value=8),
    )
    created = []
    fixed_roles = [
        runtime.Role.VILLAGER,
        runtime.Role.WEREWOLF,
        runtime.Role.VILLAGER,
        runtime.Role.SEER,
        runtime.Role.WITCH,
    ]

    def create_game(*args, **kwargs):
        game = runtime.game.Game(*args, **kwargs)
        game.game_mode.generate_role_list = lambda: fixed_roles.copy()
        created.append(game)
        return game

    async def charge_ai_assistance(game):
        game.ai_assist_charge_key = 'quota-test-charge'
        game.ai_assist_charged = 8
        return 8

    async def join_now(game, game_mode, group_id):
        await game.initialize_game(
            game_mode,
            group_id,
            {'真人': 7},
        )

    async def wait_ai_task(machine, wait_time):
        if machine.ai_task is not None:
            await machine.ai_task
        return False

    monkeypatch.setattr(
        runtime.game.Game,
        'charge_ai_assistance',
        charge_ai_assistance,
    )
    monkeypatch.setattr(runtime.game.Game, 'join_game', join_now)
    monkeypatch.setattr(
        runtime.game.StateMachine,
        'wait_for_player_action',
        wait_ai_task,
    )
    monkeypatch.setattr(service, 'Game', create_game)
    monkeypatch.setattr(service, 'Transmitter', lambda group_id: tx)
    monkeypatch.setattr(
        service,
        'wait_for',
        AsyncMock(side_effect=['1', '5', '1']),
    )
    monkeypatch.setattr(
        service,
        '_ai_completion',
        lambda *args, **kwargs: complete,
    )
    monkeypatch.setattr(service.traceback, 'print_exc', lambda: None)
    handler = service._WerewolfCommandHandler(
        SimpleNamespace(send=AsyncMock()),
        SimpleNamespace(group_id=123, user_id=7),
        '',
        points_db=points_db,
    )

    asyncio.run(handler._start_game())

    assert len(created) == 1
    game = created[0]
    assert complete.await_count == 1
    assert points_db.refund_points_cost.call_count == 1
    assert game.ai_assist_charged == 0
    assert game.refund_ai_assistance() == 0
    assert points_db.refund_points_cost.call_count == 1
    assert game.state_machine.state == 'Night'
    assert game.ai_players.provider_blocked_reason == 'AI 额度不足'
    termination_messages = [
        str(call.args[0])
        for call in tx.send.call_args_list
        if '游戏异常终止' in str(call.args[0])
    ]
    assert len(termination_messages) == 1
    assert termination_messages[0].count('AI 额度不足') == 1
    quota_messages = [
        str(call.args[0])
        for call in tx.send.call_args_list
        if 'AI 额度不足' in str(call.args[0])
    ]
    assert len(quota_messages) == 1
    assert tx.transform_out.await_count == 1
    assert 123 not in runtime.registry.games_info
