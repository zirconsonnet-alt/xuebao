import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.support.db import GroupDatabase
from src.services._ai.conversation_state import ConversationState
from src.services._ai.model_requests import ModelRun, ModelBudgetExceeded, model_run, create_completion
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin


def event(mid, text='今天聊聊音乐', user=7, **kwargs):
    values = dict(self_id=99, group_id=123, user_id=user, message_id=mid, reply=None,
                  sender=SimpleNamespace(nickname='群友', card='', role='member'), get_message=lambda: Message(text))
    values.update(kwargs)
    return SimpleNamespace(**values)


@pytest.fixture
def runtime(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    now = [1_800_000_000.0]
    state = ConversationState(db, 99, clock=lambda: now[0])
    yield state, now, db
    db.conn.close()


def add_messages(state, now, start=1, count=30):
    for i in range(count):
        now[0] += 1
        state.observe(event(start + i, user=7 + i % 2))


def test_seven_silent_days_never_create_judgements(runtime):
    state, now, _ = runtime
    now[0] += 7 * 86400
    assert not state.reserve_interjection()
    assert state.free['attempts'] == 0
    state.observe(event(1))
    assert not state.reserve_interjection()


@pytest.mark.parametrize('missing', ['time', 'messages'])
def test_interjection_requires_both_time_and_new_messages(runtime, missing):
    state, now, _ = runtime
    if missing == 'time': add_messages(state, now)
    else: now[0] += 1801
    assert not state.reserve_interjection()
    if missing == 'time': now[0] += 1801
    else: add_messages(state, now)
    assert state.reserve_interjection()
    assert state.free['attempts'] == 1 and state.free['messages'] == 0
    assert not state.reserve_interjection()


def test_duplicates_commands_bots_and_fragments_do_not_inflate_count(runtime):
    state, now, _ = runtime
    for i in range(10):
        now[0] += 0.1
        state.observe(event(i + 1, user=7))
    assert state.free['messages'] == 1
    assert state.observe(event(1)) is None
    assert state.observe(event(11, user=99)) is None
    state.observe(event(12, '/设置'), effective=False)
    assert state.free['messages'] == 1


def test_daily_cap_resets_without_carrying_old_opportunities(runtime):
    state, now, _ = runtime
    start = 1
    for attempt in range(12):
        add_messages(state, now, start); start += 30
        now[0] += 1801
        assert state.reserve_interjection()
    add_messages(state, now, start)
    now[0] += 1801
    assert not state.reserve_interjection()
    now[0] += 86400
    assert state.reserve_interjection()
    assert state.free['attempts'] == 1 and not state.reserve_interjection()


@pytest.mark.parametrize('limit', ['time', 'messages'])
def test_window_closes_on_either_limit_and_replies_do_not_extend_it(runtime, limit):
    state, now, _ = runtime
    record = state.observe(event(1, '雪豹你好'))
    state.summon(7, 1)
    deadline = state.window['until']
    state.complete(record, reply='你好', response_id=100, sent=True)
    assert state.window['until'] == deadline
    if limit == 'time': now[0] += 90
    else:
        now[0] += 9
        add_messages(state, now, start=2, count=20)
    assert state.active_window() is None


def test_local_window_relations_ignore_other_people_and_unrelated_chat(runtime):
    state, now, _ = runtime
    state.summon(7, 1)
    record = state.observe(event(2, '那为什么呢'))
    assert state.window_candidate(record)
    assert not state.window_candidate(state.observe(event(3, '今天吃了面')))
    assert not state.window_candidate(state.observe(event(4, '那为什么呢', user=8)))
    message = MessageSegment.at(8) + Message('你刚才说什么')
    assert not state.window_candidate(state.observe(event(5, get_message=lambda: message)))


def test_reboot_restores_bounded_context_and_budget_without_reopening_window(runtime):
    state, now, db = runtime
    record = state.observe(event(1, '雪豹解释一下'))
    state.summon(7, 1)
    state.complete(record, reply='答复', response_id=100, sent=True)
    state.free.update(attempts=4, messages=8)
    state.save('interject', state.free)
    restored = ConversationState(db, 99, clock=lambda: now[0])
    assert restored.window is None
    assert restored.recent[0]['message_id'] == 1 and restored.tasks[0]['response_id'] == 100
    assert restored.free['attempts'] == 4 and restored.free['messages'] == 8
    assert restored.is_bot_message(100)


def test_snapshots_and_fragments_never_include_later_requests(runtime):
    state, now, _ = runtime
    record = state.observe(event(1, '第一条'))
    snapshot = state.snapshot(record)
    now[0] += 1
    state.observe(event(2, '第二个独立请求'))
    assert state.fragments(record) == '第一条'
    assert [item['message_id'] for item in snapshot] == [1]
    assert [item['message_id'] for item in state.snapshot(record)] == [1]


def test_window_budget_limits_actual_model_requests_and_records_real_usage(runtime):
    state, _, db = runtime
    state.summon(7, 1)
    requests = []
    def create(**params):
        requests.append(params)
        return SimpleNamespace(usage=SimpleNamespace(prompt_tokens=14, completion_tokens=5))
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    run = ModelRun(state, 'window', '那为什么呢', allow_tools=False)
    async def exercise():
        with model_run(run):
            for i in range(4): await create_completion(client, tools=[{}], tool_choice='auto')
            with pytest.raises(ModelBudgetExceeded): await create_completion(client)
    asyncio.run(exercise())
    run.finish(sent=True)
    assert len(requests) == 4 and all('tools' not in item for item in requests)
    value = db.get_service_state_entry('ai', 'model_usage', f'99:{state.day()}:window')
    assert value['requests'] == 4 and value['prompt_tokens'] == 56 and value['completion_tokens'] == 20


def test_context_reset_waits_for_other_turn_but_is_reentrant_inside_its_own_tool_run(runtime):
    state, _, _ = runtime
    class Assistant(AIAssistantDialogRuntimeMixin):
        _conversation_state = state
        msg_list = [{'role': 'system', 'content': '雪豹'}, {'role': 'user', 'content': '尚在处理中'}]
        async def send(self, *args): pass
    assistant = Assistant()
    async def run():
        async with state.lock:
            pending = asyncio.create_task(assistant.clear_conversation())
            await asyncio.sleep(0)
            assert not pending.done() and len(assistant.msg_list) == 2
        await pending
        assert len(assistant.msg_list) == 1
        async with state.lock:
            with model_run(ModelRun(state, 'normal')):
                await asyncio.wait_for(assistant.clear_conversation(), timeout=0.5)
    asyncio.run(run())


@pytest.mark.parametrize('failure', [None, 'missing', 'other_group', 'bot_message', 'send'])
def test_native_qq_quote_is_required_and_failure_never_falls_back_to_plain_text(failure):
    calls = []
    class Bot:
        self_id = 99
        async def get_msg(self, **kwargs):
            if failure == 'missing': raise RuntimeError('deleted')
            return {'message_id': 10, 'group_id': 456 if failure == 'other_group' else 123, 'sender': {'user_id': 99 if failure == 'bot_message' else 7}}
        async def send_group_msg(self, **kwargs):
            calls.append(kwargs)
            if failure == 'send': raise RuntimeError('quote failed')
            return {'message_id': 100}
    class Assistant(AIAssistantDialogRuntimeMixin):
        server_id = 123
        def _get_runtime_bot(self): return Bot()
        def _record_group_text_output(self, *args, **kwargs): pass
    receipt = asyncio.run(Assistant().send_quoted_text('围绕原话的回复', 10))
    assert bool(receipt) is (failure is None)
    if calls:
        assert len(calls) == 1 and calls[0]['message'][0].type == 'reply'
        assert calls[0]['message'][0].data['id'] == '10'
