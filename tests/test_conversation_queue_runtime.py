import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai import conversation_runtime as runtime
from src.services._ai.conversation_state import ConversationState
from src.services._ai.model_requests import create_completion
from src.support.db import GroupDatabase


def event(mid, text='雪豹你好', user=7):
    return SimpleNamespace(self_id=99, group_id=123, user_id=user, message_id=mid, reply=None,
                           sender=SimpleNamespace(role='member', nickname='群友'),
                           is_tome=lambda: False, get_message=lambda: Message(text))


@pytest.fixture
def system(tmp_path, monkeypatch):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    now = [1_800_000_000.0]
    state = ConversationState(db, 99, clock=lambda: now[0])
    requests, quotes, snapshots, configs = [], [], [], []
    fail = [False]
    def create(**params):
        requests.append(params)
        if fail[0]: raise RuntimeError('upstream failed')
        if params.get('response_format'):
            payload = json.loads(params['messages'][-1]['content'])
            text = json.dumps({'target_id': payload['candidates'][-1]['message_id'], 'respond': True, 'reply': '围绕这句话接话。'}, ensure_ascii=False)
        else: text = '简短答复。'
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=30, completion_tokens=8), choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    class Assistant:
        black_list = []
        character = SimpleNamespace(name='雪豹')
        nickname = None
        model, temperature = 'deepseek-flash', 0.7
        active, maximum = 0, 0
        def _bind_runtime_bot(self, bot): pass
        def _get_client_for_model(self, model): return client
        async def reply(self, event, config):
            configs.append(config)
            self.active += 1
            self.maximum = max(self.maximum, self.active)
            snapshots.append([record['message_id'] for record in config['_conversation_records']])
            await asyncio.sleep(0.01)
            response = await create_completion(client, model=self.model, messages=[{'role': 'user', 'content': event.get_message().extract_plain_text()}])
            self.active -= 1
            return {'text': response.choices[0].message.content, 'receipt': {'message_id': 100 + len(requests)}, 'delivered': True}
        async def send_quoted_text(self, text, message_id):
            quotes.append((message_id, text))
            return {'message_id': 200 + len(quotes)}
        async def quote_target_available(self, message_id): return True
        async def send_text(self, text): pytest.fail('自主接话出错不得发独立错误提示')
    assistant = Assistant()
    service = SimpleNamespace(enabled=True, participation_mode='natural', group=SimpleNamespace(db=db, group_id=123),
                              voice_enable=False, music_enable=False, tools_enable=True, thinking_enable=False,
                              rate_limit_enable=False, rate_limit_per_hour=30,
                              get_ai_assistant=lambda event: assistant, _get_trigger_character_name=lambda *args: None)
    monkeypatch.setattr(runtime, '_is_other_bot', lambda event: False)
    monkeypatch.setattr(runtime, '_is_command', lambda service, text: text.startswith('/'))
    monkeypatch.setattr(runtime, 'get_conversation_state', lambda *args: state)
    monkeypatch.setattr(runtime, 'DEBOUNCE_SECONDS', 0)
    async def addressed(*_args):
        return True
    monkeypatch.setattr(runtime, '_addressed_to_bot', addressed)
    yield SimpleNamespace(db=db, state=state, now=now, assistant=assistant, service=service, requests=requests, quotes=quotes, snapshots=snapshots, configs=configs, fail=fail)
    db.conn.close()


def test_concurrent_explicit_requests_are_serialised_with_fixed_snapshots(system):
    async def run():
        first = asyncio.create_task(runtime.handle_group_message(system.service, event(1, '雪豹第一个问题')))
        await asyncio.sleep(0)
        second = asyncio.create_task(runtime.handle_group_message(system.service, event(2, '雪豹第二个问题', user=8)))
        await asyncio.gather(first, second)
    asyncio.run(run())
    assert system.assistant.maximum == 1
    assert system.snapshots == [[1], [1, 2]]
    assert len(system.requests) == 2
    assert [item['message_id'] for item in system.state.tasks] == [1, 2]


def test_explicit_summon_then_window_followup_judges_then_replies_with_tools(system):
    async def run():
        await runtime.handle_group_message(system.service, event(1))
        await runtime.handle_group_message(system.service, event(2, '那为什么呢'))
        await runtime.handle_group_message(system.service, event(3, '今天吃了面'))
    asyncio.run(run())
    assert len(system.requests) == 3
    assert system.snapshots == [[1], [1, 2]]
    assert not system.quotes
    assert system.state.window['remaining'] == 2


def test_quiet_mode_only_replies_to_explicit_summons(system):
    system.service.participation_mode = 'quiet'
    async def run():
        await runtime.handle_group_message(system.service, event(1))
        await runtime.handle_group_message(system.service, event(2, '那为什么呢'))
    asyncio.run(run())
    assert len(system.requests) == 1 and not system.quotes


def test_free_interjection_is_one_slim_request_and_failure_consumes_the_opportunity(system):
    system.fail[0] = True
    system.state.free['last_check'] = system.now[0] - 1801
    system.state.free['messages'] = 29
    async def run():
        await runtime.handle_group_message(system.service, event(1, '这首唐豪瑟序曲很有意思'))
        await runtime.handle_group_message(system.service, event(2, '还想听点其他的', user=8))
    asyncio.run(run())
    assert len(system.requests) == 1 and not system.quotes
    assert system.state.free['attempts'] == 1
    value = system.db.get_service_state_entry('ai', 'model_usage', f'99:{system.state.day()}:interject')
    assert value['requests'] == 1 and value['failures'] == 1
    assert 'tools' not in system.requests[0]
    assert len(system.requests[0]['messages']) == 2


def test_duplicate_events_do_not_reopen_windows_or_consume_models(system):
    async def run():
        await runtime.handle_group_message(system.service, event(1))
        deadline = system.state.window['until']
        system.now[0] += 10
        await runtime.handle_group_message(system.service, event(1))
        assert system.state.window['until'] == deadline
    asyncio.run(run())
    assert len(system.requests) == 1


@pytest.mark.parametrize('text', ['我要玩海龟汤', '来一局海龟汤', '海龟汤开始吧'])
def test_turtle_soup_request_in_conversation_window_can_execute_tools(system, text):
    async def run():
        await runtime.handle_group_message(system.service, event(1))
        await runtime.handle_group_message(system.service, event(2, text))

    asyncio.run(run())
    assert system.snapshots == [[1], [1, 2]]
    assert not system.quotes


@pytest.mark.parametrize('text', ['*点歌 雪豹', '/点歌 雪豹'])
def test_prefixed_commands_do_not_enter_llm_even_if_they_contain_bot_name(system, text):
    asyncio.run(runtime.handle_group_message(system.service, event(1, text)))
    assert not system.requests and not system.snapshots and not system.quotes


def test_name_mention_can_be_silently_skipped(system, monkeypatch):
    async def not_addressed(*_args):
        return False

    monkeypatch.setattr(runtime, '_addressed_to_bot', not_addressed, raising=False)
    asyncio.run(runtime.handle_group_message(system.service, event(1, '我昨天在动物园看到雪豹了')))
    assert not system.requests and not system.snapshots and not system.quotes
    assert system.state.active_window() is None


def test_direct_at_must_bypass_optional_name_judgement(system, monkeypatch):
    from nonebot.adapters.onebot.v11 import MessageSegment

    async def forbidden(*_args):
        pytest.fail('直接 @ 不得经过可选回复判断')

    monkeypatch.setattr(runtime, '_addressed_to_bot', forbidden, raising=False)
    requested = event(1, '你好')
    requested.original_message = Message(MessageSegment.at(99)) + Message('你好')
    asyncio.run(runtime.handle_group_message(system.service, requested))
    assert system.snapshots == [[1]]


def test_adapter_to_me_from_nickname_is_still_optional(system, monkeypatch):
    async def not_addressed(*_args):
        return False
    monkeypatch.setattr(runtime,'_addressed_to_bot',not_addressed)
    requested=event(1,'今天的新闻里又出现了')
    requested.original_message=Message('雪豹今天的新闻里又出现了')
    requested.is_tome=lambda:True
    asyncio.run(runtime.handle_group_message(system.service,requested))
    assert not system.snapshots and not system.requests


@pytest.mark.parametrize('text', ['生成一张我在南大的图片，雪豹', '帮我看看，雪豹，这句话是什么意思', '雪豹给我抽张牌'])
def test_bot_name_anywhere_in_message_is_an_explicit_summon(system, text):
    asyncio.run(runtime.handle_group_message(system.service, event(1, text)))
    assert system.snapshots == [[1]]
    assert system.state.active_window()['root_id'] == 1


def test_suffix_summon_opens_window_for_screenshot_followup(system):
    async def run():
        await runtime.handle_group_message(system.service, event(1, '生成一张我在南大的图片，雪豹'))
        await runtime.handle_group_message(system.service, event(2, '看来倒装句还是不行'))

    asyncio.run(run())
    assert len(system.requests) == 3
    assert system.snapshots == [[1], [1, 2]]


def test_turtle_soup_explicit_request_can_start_without_prior_summon(system):
    asyncio.run(runtime.handle_group_message(system.service, event(1, '我要玩海龟汤')))
    assert system.snapshots == [[1]] and not system.quotes


def test_window_self_portrait_request_reaches_full_tool_capable_reply(system):
    async def run():
        await runtime.handle_group_message(system.service, event(1))
        await runtime.handle_group_message(system.service, event(2, '你画一张你的自画像'))
    asyncio.run(run())
    assert system.snapshots == [[1], [1, 2]]
    assert system.configs[-1]['_quote_message_id'] == 2


def test_game_chat_drawing_and_natural_reveal_share_authoritative_state(system, monkeypatch, tmp_path):
    from nonebot.adapters.onebot.v11 import GroupMessageEvent
    from nonebot.internal.rule import Rule
    from src.vendors.nonebot_plugin_sp import solo, ai_host
    from src.vendors.nonebot_plugin_sp.question_bank import Puzzle
    monkeypatch.setattr(solo, 'STATE_DIR', tmp_path / 'games')
    manager = solo.TurtleSoupGameManager()
    monkeypatch.setattr(manager, 'active_games', {})
    game = solo.SoloTurtleSoupGame(123, 7, '99')
    game._started = True
    game.max_questions = game.remaining_questions = 20
    game.puzzle = Puzzle(id='cup', title='多出来的杯子', surface='两个人住，却多了一个用过的杯子。',
                         bottom='朋友有钥匙，半夜进来倒水喝。', hints=('想想谁有钥匙。',), sources=('测试题库',))
    manager.active_games[123] = game
    sent, classifier_payloads = [], []
    async def send(message):
        sent.append(str(message))
    game.send = send
    async def host(instruction, payload):
        if '只分类' in instruction:
            classifier_payloads.append(payload)
            message = payload['message']
            action = ('end' if '公布汤底' in message else 'hint' if '提示' in message
                      else 'question' if '杯子' in message else 'chat')
            return {'action': action}
        return {'answer': '是', 'solved': False}
    monkeypatch.setattr(ai_host, 'request_json', host)
    rule = Rule(game.route_message)
    async def dispatch(mid, text, user=7):
        incoming = GroupMessageEvent(time=0, self_id=99, post_type='message', message_type='group',
            sub_type='normal', user_id=user, group_id=123, message_id=mid, message=Message(text),
            raw_message=text, font=0, sender={'user_id': user, 'nickname': '群友', 'role': 'member'})
        state = {}
        if await rule(SimpleNamespace(self_id='99'), incoming, state):
            await game.handle_message(incoming, state)
        else:
            await runtime.handle_group_message(system.service, incoming)
    async def run():
        await dispatch(1, '雪豹你好')
        await dispatch(2, '多出来的杯子是朋友用的？', user=8)
        assert game.records[-1]['answer'] == '是'
        await dispatch(3, '？')
        assert len(game.records) == 1  # 单独问号不能生成“不重要”
        await dispatch(4, '你画一张你的自画像')
        assert system.configs[-1]['_quote_message_id'] == 4
        assert system.configs[-1]['_turtle_soup']['puzzle_id'] == 'cup'
        assert 'published_bottom' not in system.configs[-1]['_turtle_soup']
        assert len(game.records) == 1
        await dispatch(5, '雪豹给我一点提示', user=8)
        assert game.records[-1] == {'hint': '想想谁有钥匙。'}
        await dispatch(6, '雪豹，我猜不出来，你公布汤底', user=8)
        assert game.game_is_running and '只有本局发起者' in sent[-1]
        await dispatch(7, '雪豹，我猜不出来，你公布汤底')
        assert sent[-1].endswith(game.puzzle.bottom) and not game.game_is_running
        manager.end_game(123)
        # 换成另一位群友追问，不能只靠发起者的普通聊天记录回忆答案。
        await dispatch(8, '雪豹，解释一下刚刚的答案', user=8)
        assert system.configs[-1]['_turtle_soup']['published_bottom'] == game.puzzle.bottom
    asyncio.run(run())
    assert all(game.puzzle.bottom not in json.dumps(item, ensure_ascii=False) for item in classifier_payloads)


def test_window_decision_can_stay_silent_without_executing_tools(system, monkeypatch):
    async def model(*args, **kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"target_id":2,"respond":false}'))])
    async def run():
        await runtime.handle_group_message(system.service, event(1))
        monkeypatch.setattr(runtime, 'create_completion', model)
        await runtime.handle_group_message(system.service, event(2, '你们先聊'))
    asyncio.run(run())
    assert len(system.configs) == 1 and not system.quotes


def test_free_interjection_knows_chat_is_not_the_turtle_soup_host(system, monkeypatch):
    captured = []
    system.state.turtle_soup = {'status': 'running', 'mode': 'companion', 'source': 'turtle_soup_host',
                               'records': [{'source': 'turtle_soup_host', 'question': '门铃故障了？', 'answer': '是'}]}
    system.state.tasks.append({'message_id': 1, 'reply': '不是故障，是有人按门铃。'})
    record = system.state.observe(event(2, '那还猜个啥'))
    async def model(*args, **kwargs):
        captured.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"target_id":2,"reply":""}'))])
    monkeypatch.setattr(runtime, 'create_completion', model)
    asyncio.run(runtime._judge_and_reply(system.assistant, system.state, record, 'interject'))
    instruction = captured[0]['messages'][0]['content']
    payload = json.loads(captured[0]['messages'][1]['content'])
    assert '本局你是陪玩玩家雪豹' in instruction
    assert '推翻' in instruction
    assert payload['recent_answers'][0]['reply_source'] == 'assistant_chat'
    assert payload['game']['records'][0]['source'] == 'turtle_soup_host'


@pytest.mark.parametrize('change', ['expired', 'new_summon', 'free_interrupted'])
def test_autonomous_response_is_dropped_when_the_window_or_topic_changes_while_waiting(system, monkeypatch, change):
    state = system.state
    if change != 'free_interrupted': state.summon(7, 1)
    record = state.observe(event(2, '那为什么呢'))
    async def model(*args, **kwargs):
        if change == 'expired': system.now[0] += 90
        else: state.summon(8, 3)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content='{"target_id":2,"reply":"原本打算发送的接话"}'))])
    monkeypatch.setattr(runtime, 'create_completion', model)
    result = asyncio.run(runtime._judge_and_reply(system.assistant, state, record, 'interject' if change == 'free_interrupted' else 'window'))
    assert not result['delivered'] and not system.quotes
