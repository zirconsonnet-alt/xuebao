import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import nonebot
import pytest
import pytest_asyncio
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.support.db import GroupDatabase
from src.vendors.nonebot_plugin_sp import ai_host
from src.vendors.nonebot_plugin_sp.intents import is_question, is_start_request, requested_mode
from src.vendors.nonebot_plugin_sp.question_bank import Puzzle

ASSESS_QUESTION_LIMIT = ai_host.assess_question_limit


def event(text, *, user=7, mid=1):
    return GroupMessageEvent(time=0, self_id=99, post_type='message', message_type='group', sub_type='normal',
                             user_id=user, group_id=123, message_id=mid, message=Message(text), raw_message=text,
                             font=0, sender={'user_id': user, 'nickname': '群友', 'role': 'member'})


@pytest_asyncio.fixture
async def system(tmp_path, monkeypatch):
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.vendors.nonebot_plugin_sp import solo
    from src.services import sp
    original_wait = sp.wait_mode_choice
    monkeypatch.setattr(sp, '_mode_choices', {})
    async def wait_choice(origin):
        return await asyncio.Future()
    monkeypatch.setattr(sp, 'wait_mode_choice', wait_choice)
    monkeypatch.setattr(solo, 'STATE_DIR', tmp_path / 'games')
    monkeypatch.setattr(solo.TurtleSoupGameManager(), 'active_games', {})
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    db.insert_ledger(user_id=7, currency='points', delta=10, reason='seed', idempotency_key='seed')
    question = Puzzle(id='bell', title='门铃', surface='门铃响却没人。', bottom='门铃短路。', hints=('想想电路。',))
    monkeypatch.setattr(solo, 'load_puzzles', lambda: [question])
    async def prepare(puzzle):
        return puzzle
    async def assess(puzzle):
        return 3
    async def answer(*args):
        return {'answer': '是', 'solved': False}
    monkeypatch.setattr(ai_host, 'prepare_chinese', prepare)
    monkeypatch.setattr(ai_host, 'assess_question_limit', assess)
    monkeypatch.setattr(ai_host, 'answer_question', answer)
    from src.support import ai
    monkeypatch.setattr(ai, 'get_llm_models_to_try', lambda: ['deepseek-flash'])
    monkeypatch.setattr(ai, 'has_llm_upstream_for_model', lambda model: True)
    async def classify(game, text):
        return 'question'
    monkeypatch.setattr(ai_host, 'classify_message', classify)
    class Matcher:
        def append_handler(self, handler):
            pass
        def destroy(self):
            pass
    monkeypatch.setattr(solo, 'on_message', lambda **kwargs: Matcher())
    yield SimpleNamespace(solo=solo, db=db, puzzle=question, wait_mode_choice=original_wait)
    tasks = list(sp._mode_choices.values())
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    db.conn.close()


def active_game(system, mode='host', limit=3):
    game = system.solo.SoloTurtleSoupGame(123, 7, '99', mode=mode, points_db=system.db, request_id=1)
    game.puzzle = system.puzzle
    game._started = True
    game.max_questions = game.remaining_questions = limit
    sent = []
    async def send(message):
        sent.append(str(message))
        return {'message_id': 100 + len(sent)}
    game.send = send
    system.solo.TurtleSoupGameManager().active_games[123] = game
    return game, sent


@pytest.mark.parametrize('text, valid', [
    ('是故障吗？', True), ('是故障吗?', True), ('句子？？？', True), ('。。。？', True),
    ('？', False), ('??？', False), ('？ ？', False), (' ？？ \n', False), ('是故障吗', True), ('', False),
])
def test_question_mark_contract(text, valid):
    assert is_question(text) is valid


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['故障了', '我猜门铃坏了', '？', '???', '？ ？'])
async def test_non_questions_cannot_consume_budget_even_if_classifier_says_question(system, text):
    game, sent = active_game(system)
    assert not await game.route_message(event(text), {})
    await game.handle_question(event(text))
    assert not game.records and not sent and game.remaining_questions == 3


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['谁？', '门铃故障了?', '。。。？'])
async def test_every_valid_question_bypasses_semantic_question_judgement(system, monkeypatch, text):
    game, sent = active_game(system)
    async def forbidden(*args):
        pytest.fail('有效问号提问不应再被模型否决')
    monkeypatch.setattr(ai_host, 'classify_message', forbidden)
    state = {}
    assert await game.route_message(event(text), state)
    await game.handle_message(event(text), state)
    assert game.remaining_questions == 2 and len(game.records) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('mode, text, action', [
    ('host', '雪豹给我点提示？', 'hint'), ('companion', '主持人，给我点提示？', 'hint'),
    ('companion', '雪豹，你怎么看？', ''), ('companion', '主持人，门铃故障了？', 'question'),
    ('host', '雪豹公布汤底？', 'end'),
])
async def test_explicit_role_and_game_actions_take_priority_over_question_mark(system, mode, text, action):
    game, sent = active_game(system, mode)
    assert await game.resolve_action(event(text)) == action


@pytest.mark.asyncio
async def test_budget_is_shared_and_last_answer_is_sent_before_reveal(system):
    game, sent = active_game(system, limit=2)
    await game.handle_message(event('有人吗？', user=8))
    assert game.remaining_questions == 1
    await game.handle_message(event('故障吗？', user=9, mid=2))
    assert game.remaining_questions == 0 and not game.game_is_running
    assert '剩余0次' in sent[-2]
    assert '提问次数已用尽' in sent[-1] and system.puzzle.bottom in sent[-1]
    restored = system.solo.SoloTurtleSoupGame.restore(game.state_path)
    assert restored.remaining_questions == 0 and restored._revealed


@pytest.mark.asyncio
async def test_failed_judgement_and_hints_do_not_consume_questions(system, monkeypatch):
    game, sent = active_game(system)
    async def fail(*args):
        raise RuntimeError('failed')
    monkeypatch.setattr(ai_host, 'answer_question', fail)
    await game.handle_message(event('有人吗？'))
    await game.handle_message(event('/提示'))
    assert game.remaining_questions == 3 and game.records == [{'hint': '想想电路。'}]


@pytest.mark.asyncio
async def test_dynamic_budget_uses_actual_puzzle_instead_of_fixed_difficulty_mapping(system, monkeypatch):
    calls = []
    async def request(instruction, payload):
        calls.append(payload)
        return {'max_questions': 7 if payload['id'] == 'bell' else 19}
    monkeypatch.setattr(ai_host, 'request_json', request)
    assert await ASSESS_QUESTION_LIMIT(system.puzzle) == 7
    harder = Puzzle(id='complex', title='复杂题', surface='复杂汤面', bottom='多层因果链')
    assert await ASSESS_QUESTION_LIMIT(harder) == 19
    assert calls[0]['bottom'] == system.puzzle.bottom and calls[1]['bottom'] == harder.bottom


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['host', 'companion'])
async def test_start_charges_once_after_preparation_and_restart_keeps_mode_budget(system, monkeypatch, mode):
    game = system.solo.SoloTurtleSoupGame(123, 7, '99', mode=mode, points_db=system.db, request_id=10)
    sent = []
    async def send(message):
        sent.append(str(message))
        if len(sent) == 1:
            assert system.db.get_balance(user_id=7, currency='points') == 5
            game.game_is_running = False
            game._ended.set()
        return {'message_id': len(sent)}
    monkeypatch.setattr(game, 'send', send)
    await game.start_game()
    assert game.max_questions == 3 and '3次' in sent[0]
    assert ('雪豹亲自主持' if mode == 'host' else '雪豹陪大家猜，不知道汤底') in sent[0]
    assert '问号' in sent[0]
    restored = system.solo.SoloTurtleSoupGame.restore(game.state_path)
    assert restored.mode == mode and restored.max_questions == restored.remaining_questions == 3
    restored.game_is_running = True
    restored.last_player_activity = 0
    monkeypatch.setattr(restored, 'send', send)
    await restored.start_game()
    assert system.db.get_balance(user_id=7, currency='points') == 5


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['prepare', 'assess', 'send'])
async def test_failed_opening_never_leaves_a_charge(system, monkeypatch, failure):
    game = system.solo.SoloTurtleSoupGame(123, 7, '99', points_db=system.db, request_id=11)
    sent = []
    async def fail(*args):
        raise RuntimeError('internal failure')
    if failure == 'prepare':
        monkeypatch.setattr(ai_host, 'prepare_chinese', fail)
    if failure == 'assess':
        monkeypatch.setattr(ai_host, 'assess_question_limit', fail)
    async def send(message):
        sent.append(str(message))
        if failure == 'send' and len(sent) == 1:
            raise RuntimeError('send failure')
        return {'message_id': len(sent)}
    monkeypatch.setattr(game, 'send', send)
    await game.start_game()
    assert system.db.get_balance(user_id=7, currency='points') == 10
    assert not game._started and system.puzzle.bottom not in ''.join(sent)


@pytest.mark.parametrize('text, mode', [('雪豹给我开个海龟汤，你来主持', 'host'),
                                      ('雪豹陪我一起玩海龟汤', 'companion'),
                                      ('雪豹不要你主持，陪我玩海龟汤', 'companion'),
                                      ('雪豹给我开个海龟汤', '')])
def test_only_explicit_mode_choices_are_selected(text, mode):
    assert requested_mode(text) == mode
    assert is_start_request(text)


@pytest.mark.asyncio
async def test_ambiguous_start_asks_instead_of_following_a_guessed_tool_argument(system):
    from src.services.sp import TurtleSoupService
    service = TurtleSoupService.__new__(TurtleSoupService)
    service._config = {'enabled': True}
    sent = []
    async def send(message):
        sent.append(message)
    service.group = SimpleNamespace(db=system.db, send_msg=send)
    result = await service.solo_turtle_soup(event('雪豹给我开个海龟汤'))
    assert result['success'] and '等待用户选择' in result['message']
    assert '亲自主持' in sent[0] and '陪' in sent[0]
    assert not system.solo.TurtleSoupGameManager().active_games
    assert system.db.get_balance(user_id=7, currency='points') == 10


@pytest.mark.asyncio
async def test_companion_can_ask_publicly_but_cannot_use_host_privileges(system, monkeypatch):
    from src.services.sp import TurtleSoupService
    from src.vendors.nonebot_plugin_sp.game import TurtleSoupGame
    game, sent = active_game(system, mode='companion')
    snow_questions = []
    async def send(self, message):
        snow_questions.append(str(message))
        return {'message_id': 91}
    monkeypatch.setattr(TurtleSoupGame, 'send', send)
    service = TurtleSoupService.__new__(TurtleSoupService)
    service._config = {'enabled': True}
    result = await service.play_turtle_soup(event('雪豹给我提示'), action='hint')
    assert not result['success'] and not game.records
    game.last_player_activity = 0
    result = await service.ask_host_core(user_id=7, group_id=123, self_id=99, question='门铃坏了吗？')
    assert result['success'] and game.remaining_questions == 2
    assert game.last_player_activity > 0
    assert game.records[0]['user_id'] == 99 and '主持人' in snow_questions[0]
    context = system.solo.chat_game_state(123, 99)
    assert system.puzzle.bottom not in json.dumps(context, ensure_ascii=False)
    await game.finish_game('游戏结束。')
    context = system.solo.chat_game_state(123, 99)
    assert context['published_bottom'] == system.puzzle.bottom


@pytest.mark.asyncio
async def test_companion_question_and_host_answer_have_distinct_labels_and_real_delivery_receipts(system, monkeypatch):
    from src.support.tool_delivery import capture_delivery
    game, _ = active_game(system, mode='companion')
    monkeypatch.delattr(game, 'send')
    sent = []
    async def send_group_msg(**kwargs):
        sent.append(str(kwargs['message']))
        return {'message_id': 100 + len(sent)}
    monkeypatch.setattr(nonebot, 'get_bot', lambda *args: SimpleNamespace(send_group_msg=send_group_msg))
    with capture_delivery() as delivered:
        result = await game.ask_as_companion('是电路故障吗？')
    assert result['success']
    assert sent[0].startswith('雪豹：主持人，')
    assert sent[1].startswith('🐢 主持人：')
    assert [item['message_id'] for item in delivered] == [101, 102]


@pytest.mark.asyncio
async def test_same_start_request_cannot_open_a_second_free_game_after_finishing(system, monkeypatch):
    first = system.solo.SoloTurtleSoupGame(123, 7, '99', points_db=system.db, request_id=90)
    first._charge_start()
    second = system.solo.SoloTurtleSoupGame(123, 7, '99', points_db=system.db, request_id=90)
    with pytest.raises(system.solo.StartRejected, match='已处理'):
        second._charge_start()
    assert system.db.get_balance(user_id=7, currency='points') == 5


@pytest.mark.asyncio
async def test_failed_start_does_not_overwrite_previous_published_answer(system, monkeypatch):
    previous, _ = active_game(system, mode='companion')
    await previous.finish_game('游戏结束。')
    original = previous.state_path.read_bytes()
    new = system.solo.SoloTurtleSoupGame(123, 7, '99', points_db=system.db, request_id=92)
    async def fail(*args):
        raise ValueError('cannot prepare')
    async def send(message):
        return {'message_id': 200}
    monkeypatch.setattr(ai_host, 'prepare_chinese', fail)
    monkeypatch.setattr(new, 'send', send)
    await new.start_game()
    assert previous.state_path.read_bytes() == original


@pytest.mark.asyncio
@pytest.mark.parametrize('value', [0, -1, True, '20'])
async def test_invalid_difficulty_budget_cannot_start_unlimited_or_charge(system, monkeypatch, value):
    async def request(*args):
        return {'max_questions': value}
    monkeypatch.setattr(ai_host, 'request_json', request)
    with pytest.raises(ValueError, match='次数评估'):
        await ASSESS_QUESTION_LIMIT(system.puzzle)


@pytest.mark.asyncio
async def test_tool_cannot_rewrite_vague_user_request_into_explicit_host_choice(system, monkeypatch):
    from src.services.sp import TurtleSoupService
    from src.support.core import ServiceBridge, Services, tool_registry
    service = TurtleSoupService.__new__(TurtleSoupService)
    service._config = {'enabled': True}
    sent = []
    async def send(message):
        sent.append(str(message))
    service.group = SimpleNamespace(db=system.db, send_msg=send)
    async def get_service(*args, **kwargs):
        return service
    bridge = ServiceBridge()
    bridge.set_service_manager(SimpleNamespace(get_service=get_service))
    monkeypatch.setattr(tool_registry, 'tools', {})
    bridge._scan_ai_tool_methods(TurtleSoupService, Services.TurtleSoup)
    result = await tool_registry.execute_tool('start_turtle_soup',
        {'mode': 'host', 'message': '雪豹你来主持海龟汤'},
        {'group_id': 123, 'user_id': 7, 'self_id': 99, 'message_id': 1, 'message': '雪豹给我开个海龟汤'})
    assert result['success'] and '等待用户选择' in result['message']
    assert '亲自主持' in sent[0] and not system.solo.TurtleSoupGameManager().active_games


@pytest.mark.asyncio
async def test_host_tool_cannot_invent_question_mark_or_another_question(system, monkeypatch):
    from src.services.sp import TurtleSoupService
    from src.support.core import ServiceBridge, Services, tool_registry
    game, sent = active_game(system)
    service = TurtleSoupService.__new__(TurtleSoupService)
    service._config = {'enabled': True}
    async def get_service(*args, **kwargs):
        return service
    bridge = ServiceBridge()
    bridge.set_service_manager(SimpleNamespace(get_service=get_service))
    monkeypatch.setattr(tool_registry, 'tools', {})
    bridge._scan_ai_tool_methods(TurtleSoupService, Services.TurtleSoup)
    result = await tool_registry.execute_tool('play_turtle_soup',
        {'action': 'question', 'message': '门铃故障了吗？'},
        {'group_id': 123, 'user_id': 7, 'self_id': 99, 'message_id': 1, 'message': '那还猜个啥'})
    assert not result['success']
    assert not game.records and not sent and game.remaining_questions == 3


@pytest.mark.asyncio
async def test_companion_routing_survives_adapter_stripping_the_snow_nickname_or_at(system):
    from nonebot.adapters.onebot.v11 import MessageSegment
    game, _ = active_game(system, mode='companion')
    incoming = event('雪豹，你怎么看？')
    incoming.message = Message('你怎么看？')
    incoming.to_me = True
    assert await game.resolve_action(incoming) == ''
    incoming = event('你怎么看？')
    incoming.original_message = Message(MessageSegment.at(99)) + Message('你怎么看？')
    incoming.to_me = True
    assert await game.resolve_action(incoming) == ''


@pytest.mark.asyncio
async def test_mode_question_accepts_short_reply_without_an_ai_chat_window(system, monkeypatch):
    from src.services import sp
    service = sp.TurtleSoupService.__new__(sp.TurtleSoupService)
    service._config = {'enabled': True}
    sent, calls = [], []
    async def send(message):
        sent.append(str(message))
    service.group = SimpleNamespace(db=system.db, send_msg=send)
    choice = asyncio.Future()
    async def wait(origin):
        return await choice
    monkeypatch.setattr(sp, 'wait_mode_choice', wait)
    monkeypatch.setattr(system.solo.TurtleSoupGameManager(), 'start_solo_game',
                        lambda *args, **kwargs: calls.append((args, kwargs)) or True)
    await service.solo_turtle_soup(event('/海龟汤单人'))
    assert len(sp._mode_choices) == 1 and not calls
    task = next(iter(sp._mode_choices.values()))
    choice.set_result(event('陪我玩', mid=2))
    await task
    assert not calls
    from src.support.authorization import respond
    assert await respond(event("确认", mid=3))
    assert calls[0][1]['mode'] == 'companion' and calls[0][1]['request_id'] == 2


@pytest.mark.asyncio
async def test_mode_waiter_can_register_without_an_active_matcher_context(system, monkeypatch):
    task = asyncio.create_task(system.wait_mode_choice(event('/海龟汤单人')))
    await asyncio.sleep(0)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
