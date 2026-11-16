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
    requests, quotes, snapshots = [], [], []
    fail = [False]
    def create(**params):
        requests.append(params)
        if fail[0]: raise RuntimeError('upstream failed')
        if params.get('response_format'):
            payload = json.loads(params['messages'][-1]['content'])
            text = json.dumps({'target_id': payload['candidates'][-1]['message_id'], 'reply': '围绕这句话接话。'}, ensure_ascii=False)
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
    yield SimpleNamespace(db=db, state=state, now=now, assistant=assistant, service=service, requests=requests, quotes=quotes, snapshots=snapshots, fail=fail)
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


def test_explicit_summon_then_window_followup_uses_one_request_and_a_quote(system):
    async def run():
        await runtime.handle_group_message(system.service, event(1))
        await runtime.handle_group_message(system.service, event(2, '那为什么呢'))
        await runtime.handle_group_message(system.service, event(3, '今天吃了面'))
    asyncio.run(run())
    assert len(system.requests) == 2
    assert system.quotes == [(2, '围绕这句话接话。')]
    assert 'tools' not in system.requests[-1]
    assert system.state.window['remaining'] == 3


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
    assert len(system.requests) == 2
    assert system.quotes == [(2, '围绕这句话接话。')]


def test_turtle_soup_explicit_request_can_start_without_prior_summon(system):
    asyncio.run(runtime.handle_group_message(system.service, event(1, '我要玩海龟汤')))
    assert system.snapshots == [[1]] and not system.quotes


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
