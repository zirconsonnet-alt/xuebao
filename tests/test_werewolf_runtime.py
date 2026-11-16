import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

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
        upper = 5 if mode == runtime.Mode.SUPER_HUNTER else 9
        for count in range(3, upper + 1):
            roles = runtime.game.GameMode(mode, count).generate_role_list()
            assert len(roles) == count, (mode, count, roles)


def test_join_rejects_a_message_from_another_group(runtime, monkeypatch):
    bot = SimpleNamespace(self_id='99', get_friend_list=AsyncMock(return_value=[{'user_id': 7, 'remark': '', 'nickname': 'p'}]))
    monkeypatch.setattr(nonebot, 'get_bot', lambda: bot)
    joined = {}
    handler = runtime.game.Game(runtime.tx).join_handler(joined, 123, {'is_joining': True}, runtime.Mode.CLASSIC)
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


@pytest.mark.parametrize('mode_name', ['CLASSIC', 'HUNTER', 'GUARD', 'RIDER', 'SUPER_HUNTER'])
@pytest.mark.parametrize('human_count', [0, 1, 2, 3, 4])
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
        assert len(game.player_manager.all_players) == max(3, human_count)
        assert len(game.ai_players.players) == max(0, 3 - human_count)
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
    with pytest.raises(ValueError, match='玩家数量'):
        asyncio.run(game.initialize_game(runtime.Mode.CLASSIC, 123, {'真人': 7}))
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
    assert complete.await_count == 1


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
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.CLASSIC, 3), runtime.tx, pm)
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
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.CLASSIC, 3), tx, pm)
    asyncio.run(machine.begin_night())
    tx.send.assert_awaited_once()


def test_hunter_can_skip_at_dusk(runtime, monkeypatch):
    pm, ai = make_players(runtime, monkeypatch, [runtime.Role.HUNTER, runtime.Role.VILLAGER])
    hunter = pm.all_players[0]
    hunter.set_dead(True)
    async def run():
        await pm.set_players_able_to_act([hunter], runtime.Phase.DUSK)
        machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.HUNTER, 3), runtime.tx, pm)
        await machine.skip_rest_players(runtime.Phase.DUSK)
    asyncio.run(run())
    assert hunter.handled and hunter.have_shot


def test_state_machine_cleanup_destroys_matchers_after_exception(runtime):
    pm = runtime.PlayerManager(123, runtime.registry, runtime.tx)
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.CLASSIC, 3), runtime.tx, pm)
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
    wait = AsyncMock(side_effect=['1', '1'])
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
    monkeypatch.setattr(service, 'wait_for', AsyncMock(side_effect=['1', False]))
    handler = service._WerewolfCommandHandler(SimpleNamespace(send=AsyncMock()), SimpleNamespace(group_id=123, user_id=7), '')
    asyncio.run(handler._start_game())
    assert created == [{'ai_complete': None}]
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
    machine = runtime.game.StateMachine(runtime.game.GameMode(runtime.Mode.CLASSIC, 3), runtime.tx, pm)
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
        asyncio.run(game.join_game(runtime.Mode.CLASSIC, 123))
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
        asyncio.run(game.initialize_game(runtime.Mode.CLASSIC, 123, {'真人': 7}))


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
    ('CLASSIC', 'WITCH', 'VILLAGER'), ('HUNTER', 'HUNTER', 'VILLAGER'),
    ('GUARD', 'GUARD', 'VILLAGER'), ('RIDER', 'RIDER', 'VILLAGER'),
    ('SUPER_HUNTER', 'HUNTER', 'HUNTER'),
])
def test_complete_game_with_one_human_and_two_ai(runtime, monkeypatch, mode_name, human_role, second_role):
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
            return json.dumps({'commands': ['杀害2' if role == runtime.Role.WEREWOLF.value else '跳过']})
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
                command = '我投3' if phase == runtime.Phase.DAY else 'SKIP'
                await p.handle_command(command, phase, {
                    'get_target_player': machine.player_manager.get_target_player,
                    'get_target_players': machine.player_manager.get_target_players,
                    'get_chat_room': lambda: machine.player_manager.chat_room,
                })
        return bool(machine.player_manager.players_able_to_act)
    monkeypatch.setattr(runtime.game.StateMachine, 'wait_for_player_action', act_without_wall_clock)
    async def run():
        await game.join_game(getattr(runtime.Mode, mode_name), 123)
        await asyncio.wait_for(game.state_machine.start_game(), timeout=5)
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
