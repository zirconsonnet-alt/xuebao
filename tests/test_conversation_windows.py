import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.support.db import GroupDatabase
from src.services._ai import conversation_state as conversation_state_module
from src.services._ai import conversation_runtime
from src.services._ai.conversation_state import (
    ConversationState,
    INTERJECT_CANDIDATE_GRACE,
    INTERJECT_WAIT,
)
from src.services._ai.model_requests import ModelRun, ModelBudgetExceeded, model_run, create_completion
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin


def event(mid, text='今天聊聊音乐', user=7, **kwargs):
    values = dict(self_id=99, group_id=123, user_id=user, message_id=mid, reply=None,
                  sender=SimpleNamespace(nickname='群友', card='', role='member'), get_message=lambda: Message(text))
    values.update(kwargs)
    return SimpleNamespace(**values)


@pytest.fixture
def runtime(tmp_path):
    conversation_state_module.reset_ordinary_rate_limits()
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    now = [1_800_000_000.0]
    state = ConversationState(db, 99, clock=lambda: now[0])
    yield state, now, db
    db.conn.close()


def test_ordinary_reply_limits_apply_user_group_and_account_windows(runtime):
    state, now, _ = runtime
    for _ in range(3):
        assert state.can_start_ordinary_reply(1, 123)
        state.record_ordinary_delivery(1, 123)
    assert not state.can_start_ordinary_reply(1, 123)

    conversation_state_module.reset_ordinary_rate_limits()
    for user_id in range(1, 7):
        state.record_ordinary_delivery(user_id, 123)
    assert not state.can_start_ordinary_reply(7, 123)
    assert state.can_start_ordinary_reply(7, 456)

    conversation_state_module.reset_ordinary_rate_limits()
    for group_id in range(200, 212):
        state.record_ordinary_delivery(group_id, group_id)
    assert not state.can_start_ordinary_reply(1, 999)
    now[0] += 10
    assert state.can_start_ordinary_reply(1, 999)


def test_default_recent_context_uses_twenty_messages_and_3000_token_budget(runtime):
    state, now, _ = runtime
    for message_id in range(1, 31):
        now[0] += 1
        state.observe(event(message_id, '普通聊天内容' * 80, user=message_id % 3))
    now[0] += 1
    current = state.observe(event(99, '雪豹你好'))
    snapshot = state.snapshot(current)
    assert len(snapshot) <= 20
    assert sum(state.estimate_tokens(item) for item in snapshot) <= 3000
    assert snapshot[-1]['message_id'] == 99


@pytest.mark.parametrize(
    'text',
    [
        '雪豹',
        '雪豹，你能回应我吗？',
        '雪豹这牢大不削能玩吗？',
    ],
)
def test_direct_name_prefix_bypasses_ambiguous_mention_judgement(runtime, text):
    state, _, _ = runtime
    assistant = SimpleNamespace(
        character=SimpleNamespace(name='雪豹'),
        nickname=None,
    )
    current = event(99, text, original_message=Message(text))
    assert conversation_runtime._explicit(current, assistant, state)


def test_name_inside_topic_is_not_treated_as_direct_address(runtime):
    state, _, _ = runtime
    assistant = SimpleNamespace(
        character=SimpleNamespace(name='雪豹'),
        nickname=None,
    )
    text = '今天看见雪豹了吗'
    current = event(99, text, original_message=Message(text))
    assert not conversation_runtime._explicit(current, assistant, state)
    assert conversation_runtime._mentions_name(current, assistant)


def test_system_prompt_explains_project_game_role_aliases(monkeypatch):
    from src.services._ai import dialog_runtime
    from src.support.core import tool_registry

    runtime = object.__new__(AIAssistantDialogRuntimeMixin)
    runtime.msg_list = []
    runtime._config = {}
    runtime._save_config = lambda: None
    runtime._update_speech_generator = lambda: None
    monkeypatch.setattr(tool_registry, 'get_tools_prompt', lambda **kwargs: 'tools')
    character = SimpleNamespace(
        name='雪豹',
        generate_configuration=lambda transition_note: 'base',
    )

    runtime.set_character(character)

    system_prompt = runtime.msg_list[0]['content']
    assert '“牢大”指猎人' in system_prompt
    assert '“乌云盖雪”指女巫' in system_prompt
    assert '不表示当前对局状态' in system_prompt


def test_ordinary_segment_waits_until_previous_send_is_1_5_seconds_old(runtime, monkeypatch):
    state, now, _ = runtime
    state.record_ordinary_delivery(7, 123)
    now[0] += 0.5
    sleeps = []

    async def sleep(delay):
        sleeps.append(delay)

    monkeypatch.setattr(conversation_state_module.asyncio, 'sleep', sleep)
    asyncio.run(state.wait_ordinary_send_gap(123))
    assert sleeps == [pytest.approx(1.0)]


def test_ordinary_collection_hard_cap_is_not_extended_by_new_input(tmp_path, monkeypatch):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    now = [0.0]
    state = ConversationState(db, 99, clock=lambda: now[0], group_id=123)
    monkeypatch.setattr(conversation_state_module, "COLLECTION_IDLE_SECONDS", 1.0)
    monkeypatch.setattr(conversation_state_module, "COLLECTION_MAX_SECONDS", 2.0)
    count = [0]

    async def fake_wait_for(awaitable, timeout):
        awaitable.close()
        count[0] += 1
        assert count[0] <= 25, "持续补充不应无限延长收集窗口"
        now[0] = round(now[0] + 0.1, 6)
        record = state.observe(event(100 + count[0], f"补充{count[0]}"))
        state.collection_batches[7]["ids"].append(record["message_id"])
        return True

    async def run():
        first = state.observe(event(1, "雪豹，开始补充"))
        return await state.collect_ordinary(first)

    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                conversation_state_module,
                "asyncio",
                SimpleNamespace(wait_for=fake_wait_for, Event=asyncio.Event),
            )
            result = asyncio.run(run())
        assert result["follower"] is False
        assert result["ordinary_turn_token"] is not None
        assert count[0] == 20
        assert len(result["record"]["source_message_ids"]) == 21
        state.finish_ordinary_processing(7, result["ordinary_turn_token"])
    finally:
        db.conn.close()


def test_platform_rate_limit_uses_bounded_account_backoff_and_success_resets(runtime):
    state, now, _ = runtime
    assert state.note_ordinary_rate_limit() == 30
    assert not state.can_start_ordinary_reply(7, 123)
    now[0] += 30
    assert state.can_start_ordinary_reply(7, 123)
    assert state.note_ordinary_rate_limit() == 60
    state.record_ordinary_delivery(7, 123)
    assert state.note_ordinary_rate_limit() == 30


@pytest.mark.parametrize(
    "message, seconds",
    [
        ("429 retry after 75", 75),
        ("Retry-After: 90", 90),
        ("平台提示请等待 45 秒后再试", 45),
        ("please wait 20 seconds", 20),
    ],
)
def test_platform_explicit_retry_after_is_obeyed(runtime, message, seconds):
    state, now, _ = runtime
    assert state.note_ordinary_rate_limit(message) == seconds
    assert not state.can_start_ordinary_reply(7, 123)
    now[0] += seconds - 1
    assert not state.can_start_ordinary_reply(7, 123)
    now[0] += 1
    assert state.can_start_ordinary_reply(7, 123)
    assert state.note_ordinary_rate_limit() == 30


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


def test_interjection_requires_wait_and_cooldown_not_message_volume(runtime):
    state, now, _ = runtime
    record = state.observe(event(1))
    now[0] += 119
    assert not state.reserve_interjection(record)
    now[0] += 1
    assert state.reserve_interjection(record)
    assert state.free['attempts'] == 1 and 'messages' not in state.free
    state.observe(event(2))
    now[0] += 120
    assert not state.reserve_interjection()


def test_duplicates_commands_bots_and_fragments_do_not_create_candidates(runtime):
    state, now, _ = runtime
    for i in range(10):
        now[0] += 0.1
        state.observe(event(i + 1, user=7))
    assert 'messages' not in state.free and not state.interject_candidates
    assert state.observe(event(1)) is None
    assert state.observe(event(11, user=99)) is None
    state.observe(event(12, '/设置'), effective=False)
    assert 'messages' not in state.free and not state.interject_candidates


def test_daily_cap_resets_without_carrying_old_opportunities(runtime):
    state, now, _ = runtime
    start = 1
    for attempt in range(12):
        add_messages(state, now, start); start += 30
        now[0] += 1681
        state.observe(event(start + 999))
        now[0] += 120
        assert state.reserve_interjection()
    add_messages(state, now, start)
    now[0] += 1801
    assert not state.reserve_interjection()
    now[0] += 86400
    state.observe(event(9999))
    now[0] += 120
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


def test_window_sends_same_participant_topics_to_model_not_local_filter(runtime):
    state, now, _ = runtime
    state.summon(7, 1)
    record = state.observe(event(2, '那为什么呢'))
    assert state.window_candidate(record)
    assert state.window_candidate(state.observe(event(3, '今天吃了面')))
    assert not state.window_candidate(state.observe(event(4, '那为什么呢', user=8)))
    message = MessageSegment.at(8) + Message('你刚才说什么')
    assert not state.window_candidate(state.observe(event(5, get_message=lambda: message)))


def test_reboot_restores_bounded_context_and_budget_without_reopening_window(runtime):
    state, now, db = runtime
    record = state.observe(event(1, '雪豹解释一下'))
    state.summon(7, 1)
    state.complete(record, reply='答复', response_id=100, sent=True)
    state.free.update(attempts=4)
    state.save('interject', state.free)
    restored = ConversationState(db, 99, clock=lambda: now[0])
    assert restored.window is None
    assert restored.recent[0]['message_id'] == 1 and restored.tasks[0]['response_id'] == 100
    assert restored.free['attempts'] == 4 and 'messages' not in restored.free
    assert restored.is_bot_message(100)


def test_task_id_persists_for_new_and_legacy_tasks_across_restart(tmp_path):
    db = GroupDatabase(123, tmp_path)
    now = [1_800_000_000.0]
    try:
        state = ConversationState(db, 99, clock=lambda: now[0], group_id=123)
        record = state.observe(event(1, '画一张雪山'))
        record['goal'] = '画一张雪山'
        state.complete(record, reply='已生成', response_id=101, sent=True)
        expected = state.tasks[-1]['task_id']
        assert expected

        restored = ConversationState(db, 99, clock=lambda: now[0], group_id=123)
        assert restored.tasks[-1]['task_id'] == expected
        assert restored.task_id_for_response(101, user_id=7) == expected
        restored.bind_active_task_id(2, expected)
        restored.complete_media(
            message_id=2,
            user_id=7,
            request='改成两张',
            kind='绘画',
            reply='绘画已完成',
            response_id=202,
        )
        assert restored.tasks[-1]['task_id'] == expected
        assert restored.tasks[-1]['original_requirement'] == '画一张雪山'

        legacy = dict(restored.tasks[-1])
        legacy.pop('task_id', None)
        legacy.pop('original_requirement', None)
        legacy.update(
            message_id=3,
            source_message_ids=[3],
            response_id=203,
            response_ids=[],
            request_text='旧记录继续追问',
        )
        restored.tasks.append(legacy)
        restored.save('tasks', list(restored.tasks))

        migrated = ConversationState(db, 99, clock=lambda: now[0], group_id=123)
        from src.services._ai.model_requests import task_id_for_message

        expected_legacy = task_id_for_message(
            'chat',
            self_id=99,
            group_id=123,
            user_id=7,
            message_id=3,
        )
        assert migrated.task_id_for_message_id(3, user_id=7) == expected_legacy
        assert migrated.tasks[-1]['task_id'] == expected_legacy
        assert ConversationState(
            db,
            99,
            clock=lambda: now[0],
            group_id=123,
        ).tasks[-1]['task_id'] == expected_legacy
    finally:
        db.conn.close()


def test_can_send_no_longer_uses_180_second_age_cutoff(runtime):
    state, now, _ = runtime
    record = state.observe(event(1, '开放话题'))
    now[0] += 181
    assert state.can_send(record['message_id'])


def test_interjection_candidate_persists_absolute_deadline_and_restores(runtime):
    state, now, db = runtime
    record = state.observe(event(1, '开放话题'))
    candidate = state.queue_interjection_candidate(record, task_id='chat:stable')
    assert candidate['due_at'] == now[0] + INTERJECT_WAIT
    assert candidate['expires_at'] == candidate['due_at'] + INTERJECT_CANDIDATE_GRACE
    stored = db.get_service_state_entry('ai', 'conversation', '99:interject_candidates')
    assert stored['7']['message_id'] == 1
    assert stored['7']['status'] == 'waiting'
    assert stored['7']['task_id'] == 'chat:stable'

    now[0] += 45
    restored = ConversationState(db, 99, clock=lambda: now[0])
    assert restored.interjection_recovery_needed
    assert restored.interject_candidates['7']['due_at'] == candidate['due_at']
    valid = restored.restore_interjection_candidates()
    assert len(valid) == 1 and valid[0]['status'] == 'waiting'
    now[0] += INTERJECT_WAIT - 45
    valid = restored.restore_interjection_candidates()
    assert valid[0]['status'] == 'ready'


def test_interjection_candidate_supplement_resets_wait(runtime):
    state, now, _ = runtime
    first = state.observe(event(1, '开放话题'))
    first_candidate = state.queue_interjection_candidate(first)
    now[0] += 30
    second = state.observe(event(2, '补充一句', user=7))
    assert '7' not in state.interject_candidates
    second_candidate = state.queue_interjection_candidate(second)
    assert second_candidate['due_at'] == now[0] + INTERJECT_WAIT
    assert second_candidate['due_at'] > first_candidate['due_at']


def test_interjection_candidate_cancelled_by_reply_or_mention_but_not_unrelated(runtime):
    state, now, _ = runtime
    record = state.observe(event(1, '开放话题', user=7))
    state.queue_interjection_candidate(record)
    unrelated = state.observe(event(2, '我也说一句', user=8))
    assert '7' in state.interject_candidates
    state.observe(event(3, '回他', user=9, reply=SimpleNamespace(message_id=2)))
    assert '7' in state.interject_candidates
    mention = Message(MessageSegment.at(7)) + Message('我接这句')
    state.observe(event(4, get_message=lambda: mention, user=8))
    assert '7' not in state.interject_candidates


def test_restart_drops_answered_expired_paused_and_inflight_candidates(runtime):
    state, now, db = runtime
    first = state.observe(event(1, '会被回应', user=7))
    state.queue_interjection_candidate(first)
    state.observe(event(2, '回复', user=8, reply=SimpleNamespace(message_id=1)))
    assert '7' not in state.interject_candidates

    paused = state.observe(event(3, '会被暂停', user=8))
    state.queue_interjection_candidate(paused)
    state.stop_chat(8)
    assert '8' not in state.interject_candidates

    checking = state.observe(event(4, '执行中断', user=9))
    state.queue_interjection_candidate(checking)
    now[0] += INTERJECT_WAIT
    assert state.reserve_interjection(checking)
    assert state.interject_candidates['9']['status'] == 'checking'

    expired = state.observe(event(5, '已经过期', user=10))
    state.queue_interjection_candidate(expired)
    now[0] += INTERJECT_WAIT + INTERJECT_CANDIDATE_GRACE

    restored = ConversationState(db, 99, clock=lambda: now[0])
    assert restored.interject_candidates == {}
    assert not restored.interjection_recovery_needed
    assert not restored.restore_interjection_candidates()


def test_snapshots_and_fragments_never_include_later_requests(runtime):
    state, now, _ = runtime
    record = state.observe(event(1, '第一条'))
    snapshot = state.snapshot(record)
    now[0] += 1
    state.observe(event(2, '第二个独立请求'))
    assert state.fragments(record) == '第一条'
    assert [item['message_id'] for item in snapshot] == [1]
    assert [item['message_id'] for item in state.snapshot(record)] == [1]


def test_completed_reply_marks_actual_quoted_target_as_finished(runtime):
    state, now, _ = runtime
    first = state.observe(event(1, '雪豹，这句要回复'))
    trigger = state.observe(event(2, '另一条触发接话', user=8))
    state.complete(
        trigger,
        reply='回复了第一条',
        response_id=100,
        replied_message_ids=[first['message_id']],
        sent=True,
    )
    assert not state.can_send(first['message_id'])
    assert state.tasks[-1]['replied_message_ids'] == [first['message_id']]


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
            # 单次请求仍受 10 次实际模型请求硬上限约束。
            for i in range(10): await create_completion(client, tools=[{}], tool_choice='auto')
            with pytest.raises(ModelBudgetExceeded): await create_completion(client)
    asyncio.run(exercise())
    run.finish(sent=True)
    assert len(requests) == 10 and all('tools' not in item for item in requests)
    assert state.active_window()['remaining'] == 3
    value = db.get_service_state_entry('ai', 'model_usage', f'99:{state.day()}:window')
    assert value['requests'] == 10 and value['prompt_tokens'] == 140 and value['completion_tokens'] == 50
    # 新的用户轮次才消耗窗口轮次额度，工具/纠参过程不重复扣。
    for _ in range(3):
        next_run = ModelRun(state, 'window', '继续', allow_tools=False)
        with model_run(next_run):
            asyncio.run(create_completion(client, tools=[{}], tool_choice='auto'))
        next_run.finish(sent=True)
    assert state.active_window()['remaining'] == 0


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
