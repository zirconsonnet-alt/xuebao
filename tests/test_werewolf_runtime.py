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
    for mode in runtime.Mode:
        for count in runtime.game.GameMode.supported_counts(mode):
            configuration = runtime.game.GameMode(mode, count)
            configuration.medium_role = runtime.Role.GUARD if configuration.template.medium_count else None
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
        assert runtime.registry.get_players(123) == list(info.values())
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
    assert runtime.Role.WEREWOLF.value not in serialized_a
    assert '大家都能听到的发言' in serialized_a and '大家都能听到的发言' in serialized_b
    assert set(payload_a) == {'name', 'role', 'phase', 'available_commands', 'messages'}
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


@pytest.mark.parametrize('bad_response', ['not-json', '{"commands":["/群管理 踢人"]}', '{"commands":"我投2"}'])
def test_invalid_ai_output_cannot_execute_other_commands(runtime, monkeypatch, bad_response):
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER, runtime.Role.WEREWOLF],
                          complete=AsyncMock(return_value=bad_response))
    a, target = pm.all_players
    async def run():
        await pm.set_players_able_to_act([a], runtime.Phase.DAY)
        await ai.act_pending(pm, runtime.Phase.DAY)
    asyncio.run(run())
    assert not a.handled and not target.dead and target.vote_count == 0
    assert ai.failure_pending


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
    p = runtime.player.Villager(-1, 'AI候补1', 'AI候补1', tx)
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
    monkeypatch.setattr(tx, 'get_file_by_name', AsyncMock(side_effect=FileNotFoundError('missing')))
    tx.send = AsyncMock()
    pm = runtime.PlayerManager(123, runtime.registry, tx)
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 5), tx, pm)
    asyncio.run(machine.begin_night())
    tx.send.assert_awaited_once()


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


def test_state_machine_cleanup_destroys_matchers_after_exception(runtime):
    pm = runtime.PlayerManager(123, runtime.registry, runtime.tx)
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.STANDARD, 5), runtime.tx, pm)
    matcher = machine.action_matcher(block=False)
    assert matcher in machine.active_matchers
    machine.clean_up()
    assert not machine.active_matchers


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
    from nonebot.adapters.onebot.v11 import PrivateMessageEvent
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER, runtime.Role.WEREWOLF], (0,))
    human = pm.all_players[1]
    pm.phase = runtime.Phase.NIGHT
    human.set_handled(False)
    checker = next(iter(runtime.game.command_checker(pm).checkers)).call
    assert asyncio.run(checker(SimpleNamespace(user_id=human.id, group_id=123)))
    event = PrivateMessageEvent.model_construct(user_id=human.id)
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


def test_ai_request_timeout_leaves_action_for_existing_skip(runtime, monkeypatch):
    async def slow(_):
        await asyncio.Event().wait()
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.VILLAGER, runtime.Role.WEREWOLF], complete=slow)
    monkeypatch.setattr(ai, 'DECISION_TIMEOUT', 0.01)
    async def run():
        await pm.set_players_able_to_act([pm.all_players[0]], runtime.Phase.DAY)
        await ai.act_pending(pm, runtime.Phase.DAY)
    asyncio.run(run())
    assert ai.failure_pending and not pm.all_players[0].handled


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
    (8, 2, 2, 1, 1), (9, 3, 2, 1, 1),
])
def test_standard_templates_and_every_role_choice(runtime, count, wolves, villagers, medium, weak):
    from collections import Counter
    from src.vendors.nonebot_plugin_werewolf.strategy import MEDIUM_ROLES, WEAK_ROLES
    for middle in MEDIUM_ROLES if medium else (None,):
        for low in WEAK_ROLES if weak else (None,):
            config = runtime.game.GameMode(runtime.Mode.STANDARD, count, middle, low)
            roles = Counter(config.generate_role_list())
            assert sum(roles.values()) == count
            assert roles[runtime.Role.WEREWOLF] == wolves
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


@pytest.mark.parametrize('mode,count', [('STANDARD', 4), ('STANDARD', 10), ('SUPER_RIDER', 5), ('SUPER_HUNTER', 4)])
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
    ('STANDARD', 9, ['1', '9', '3', '2', '2'], 'HUNTER', 'EXPLORER'),
    ('SUPER_RIDER', 6, ['2', '6', '2'], None, None),
    ('SUPER_HUNTER', 9, ['3', '9', '2'], None, None),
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


@pytest.mark.parametrize('choices', [['1', False], ['1', '7', False], ['1', '8', '1', False]])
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


def test_all_modes_use_city_elimination_not_side_or_parity(runtime, monkeypatch):
    pm, _ = make_players(runtime, monkeypatch, [runtime.Role.WEREWOLF, runtime.Role.VILLAGER, runtime.Role.SEER])
    config = runtime.game.GameMode(runtime.Mode.STANDARD, 5)
    pm.all_players[2].set_dead(True)
    assert config.check_victory(pm) == (False, None)
    pm.all_players[1].set_dead(True)
    assert config.check_victory(pm) == (True, runtime.player.Kind.WEREWOLF)
    pm.all_players[0].set_dead(True)
    assert config.check_victory(pm) == (True, 'None')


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
    assert complete.call_args.kwargs['max_tokens'] == 250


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
