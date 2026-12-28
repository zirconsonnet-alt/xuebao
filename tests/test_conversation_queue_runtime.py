import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai import conversation_runtime as runtime
from src.services._ai import conversation_state as state_module
from src.services._ai.conversation_state import ConversationState
from src.services._ai.model_requests import create_completion
from src.support.db import GroupDatabase


def event(mid, text='雪豹你好', user=7):
    return SimpleNamespace(self_id=99, group_id=123, user_id=user, message_id=mid, reply=None,
                           sender=SimpleNamespace(role='member', nickname='群友'),
                           is_tome=lambda: False, get_message=lambda: Message(text))


@pytest.fixture
def system(tmp_path, monkeypatch):
    state_module.reset_ordinary_rate_limits()
    monkeypatch.setattr(state_module, 'COLLECTION_IDLE_SECONDS', 0)
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    now = [1_800_000_000.0]
    state = ConversationState(db, 99, clock=lambda: now[0])
    requests, quotes, snapshots, configs, sent_messages = [], [], [], [], []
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
    async def send_msg(message):
        sent_messages.append(str(message))

    service = SimpleNamespace(enabled=True, participation_mode='natural', group=SimpleNamespace(db=db, group_id=123, send_msg=send_msg),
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
    yield SimpleNamespace(db=db, state=state, now=now, assistant=assistant, service=service, requests=requests, quotes=quotes, snapshots=snapshots, configs=configs, fail=fail, sent_messages=sent_messages)
    db.conn.close()


def test_task_continuation_is_scoped_and_retains_user_goal(system, monkeypatch):
    from src.services._ai import task_context
    for mid, user, title in [(1, 7, '过期请求'), (2, 8, '唐豪瑟'), (3, 7, '唐璜')]:
        system.state.complete({'message_id': mid, 'user_id': user, 'text': '点' + title},
            sent=True, response_id=100 + mid, tool_results=[{'name': 'multincm_get_song_url',
                'result': {'delivered': True, 'data': {'name': '唐璜的回忆', 'artists': '李斯特'}}}])
        if mid == 1:
            system.now[0] += 181
    async def infer(assistant, prompt, data):
        assert len(data['history']) == 1 and data['history'][0]['request'] == '点唐璜'
        assert '李斯特' in data['history'][0]['result']
        return {'task': {'source': 3, 'request': '点莫扎特的唐璜', 'songs': ['Mozart Don Giovanni']}}
    monkeypatch.setattr(task_context, '_ask', infer)
    asyncio.run(runtime.handle_group_message(system.service, event(4, '雪豹我要莫扎特的')))
    assert system.configs[-1]['_resolved_task']['songs'] == ['Mozart Don Giovanni']
    assert system.state.tasks[-1]['goal'] == '点莫扎特的唐璜'
    history = task_context.own_tasks(system.state.tasks, {'user_id': 7, 'time': system.now[0]})
    assert history[-1]['goal'] == '点莫扎特的唐璜'
    assert '延续最近一次时填 4' in task_context.task_prompt(history)
    assert task_context.parse_task({'source': '4', 'request': '卡拉扬指挥的莫扎特唐璜序曲'}, history)['source'] == 4
    assert not task_context.parse_task({'source': 5, 'request': '卡拉扬指挥的莫扎特唐璜序曲'}, history)
    assert not task_context.parse_task({'source': 2, 'request': '点唐豪瑟'}, history)
    assert not task_context.parse_task(None, history)
    assert task_context.parse_task({'source': 4, 'request': '查这部歌剧', 'query': ' 唐璜 首演 '}, history)['query'] == '唐璜 首演'


def test_window_continuation_reuses_task_id_and_new_topic_does_not(system, monkeypatch):
    from src.services._ai.model_requests import task_id_for_event
    from src.services._ai.task_state import get_task_state

    system.state.group_id = 123
    source = system.state.observe(event(1, '画两张分镜'))
    source['goal'] = '画两张分镜'
    system.state.complete(
        source,
        reply='已生成两张分镜',
        response_id=101,
        sent=True,
    )
    original_task_id = system.state.tasks[-1]['task_id']
    assert original_task_id
    system.state.summon(7, 1)

    async def decide(_assistant, _state, record, _flow):
        if record['message_id'] == 2:
            return {
                'respond': True,
                'task': {
                    'source': 1,
                    'request': '把分镜改成两张',
                    'songs': [],
                    'query': '',
                },
            }
        return {'respond': True, 'task': {}}

    monkeypatch.setattr(runtime, '_judge_and_reply', decide)
    asyncio.run(runtime.handle_group_message(
        system.service,
        event(2, '改成两张'),
    ))
    assert system.state.tasks[-1]['message_id'] == 2
    assert system.state.tasks[-1]['task_id'] == original_task_id
    state = get_task_state(original_task_id, group_db=system.db)
    assert state and state['status'] == 'delivered'

    new_event = event(3, '今天天气怎么样')
    asyncio.run(runtime.handle_group_message(system.service, new_event))
    assert system.state.tasks[-1]['message_id'] == 3
    assert system.state.tasks[-1]['task_id'] == task_id_for_event('chat', new_event)
    assert system.state.tasks[-1]['task_id'] != original_task_id


def test_quoted_followup_reuses_original_task_id(system, monkeypatch):
    from src.services._ai import task_context

    system.state.group_id = 123
    source = system.state.observe(event(1, '画一张雪山'))
    source['goal'] = '画一张雪山'
    system.state.complete(
        source,
        reply='雪山已经画好',
        response_id=101,
        sent=True,
    )
    original_task_id = system.state.tasks[-1]['task_id']
    merge_calls = []

    async def merge(_assistant, history, _text):
        merge_calls.append(history)
        return {}

    monkeypatch.setattr(task_context, 'merge_task', merge)
    monkeypatch.setattr(runtime, 'merge_task', merge)
    quoted = event(2, '再来一版')
    quoted.reply = SimpleNamespace(
        message_id=101,
        group_id=123,
        sender=SimpleNamespace(user_id=99),
        message=Message('雪山已经画好'),
    )
    asyncio.run(runtime.handle_group_message(system.service, quoted))

    assert system.state.tasks[-1]['message_id'] == 2
    assert system.state.tasks[-1]['task_id'] == original_task_id
    assert merge_calls
    history = merge_calls[-1]
    assert history[0]['id'] == 1
    assert history[0]['request'] == '画一张雪山'


def test_restart_continuation_after_old_window_reuses_persisted_task_id(
    system,
    monkeypatch,
):
    system.state.group_id = 123
    source = system.state.observe(event(1, '画一张雪山'))
    source['goal'] = '画一张雪山'
    system.state.complete(
        source,
        reply='雪山画好了',
        response_id=101,
        sent=True,
    )
    original_task_id = system.state.tasks[-1]['task_id']
    system.now[0] += 3600
    restored = ConversationState(
        system.db,
        99,
        clock=lambda: system.now[0],
        group_id=123,
    )
    monkeypatch.setattr(runtime, 'get_conversation_state', lambda *args: restored)
    seen_history = []

    async def merge(_assistant, history, _text):
        seen_history.append(history)
        return {
            'source': 1,
            'request': '继续画雪山',
            'songs': [],
            'query': '',
        }

    monkeypatch.setattr(runtime, 'merge_task', merge)
    asyncio.run(runtime.handle_group_message(
        system.service,
        event(2, '雪豹继续刚才的图'),
    ))

    assert seen_history and seen_history[0][0]['id'] == 1
    assert restored.tasks[-1]['task_id'] == original_task_id


def test_retrieval_manifest_surfaces_persisted_awaiting_input(system):
    import time

    expires_at = time.time() + 300
    system.db.upsert_service_state_entry("farm", "draft", "99:123:7", {
        "self_id": "99", "group_id": 123, "user_id": 7, "draft": True,
        "context": "上次请求买种子，还需要确认品种。", "expires_at": expires_at,
        "request_message_id": 1,
    })
    system.db.upsert_service_state_entry("local_interactions", "draft", "99:123:7", {
        "self_id": "99", "group_id": 123, "user_id": 7, "content": "交作业",
        "expires_at": expires_at, "request_message_id": 2,
    })

    asyncio.run(runtime.handle_group_message(system.service, event(4, "雪豹你好")))

    manifest = system.configs[-1]["_retrieval_manifest"]
    assert {item["kind"] for item in manifest["awaiting_input"]} == {
        "farm_draft", "reminder_draft",
    }
    assert manifest["pending_confirmations"] == []


def test_concurrent_explicit_requests_are_serialised_with_fixed_snapshots(system):
    async def run():
        first = asyncio.create_task(runtime.handle_group_message(system.service, event(1, '雪豹第一个问题')))
        await asyncio.sleep(0)
        second = asyncio.create_task(runtime.handle_group_message(system.service, event(2, '雪豹第二个问题', user=8)))
        await asyncio.gather(first, second)
    asyncio.run(run())
    assert system.assistant.maximum == 1
    assert system.snapshots == [[], [1]]
    assert len(system.requests) == 2
    assert [item['message_id'] for item in system.state.tasks] == [1, 2]


def test_first_normal_chat_unlocks_snow_leopard_friend(system):
    asyncio.run(runtime.handle_group_message(system.service, event(1, '雪豹你好')))

    assert any(
        '🏆 新成就' in message and '雪豹之友' in message
        for message in system.sent_messages
    )


def test_proactive_window_reply_after_command_does_not_unlock_chat_achievement(system):
    from src.support import achievements

    async def run():
        # 命令入口只打开上下文窗口，不代表用户主动想和雪豹聊天。
        system.state.summon(7, 1, direct=False)
        await runtime.handle_group_message(system.service, event(2, '今天天气真好'))

    asyncio.run(run())
    assert system.requests
    store = achievements.AchievementStore()
    try:
        assert not store.has_unlock(7, 'snow_leopard_friend')
        assert store.get_progress(7, 'chat_count') == 0
    finally:
        store.close()


def test_window_followup_after_direct_chat_counts_chat_progress(system):
    from src.support import achievements

    async def run():
        await runtime.handle_group_message(system.service, event(1, '雪豹你好'))
        await runtime.handle_group_message(system.service, event(2, '那你说说看'))

    asyncio.run(run())
    store = achievements.AchievementStore()
    try:
        assert store.get_progress(7, 'chat_count') == 2
        assert store.has_unlock(7, 'snow_leopard_friend')
    finally:
        store.close()


def test_game_request_does_not_add_chat_affinity_or_achievement(system):
    from src.support import achievements

    asyncio.run(runtime.handle_group_message(
        system.service,
        event(1, '雪豹，开一局狼人杀', user=7001),
    ))
    assert system.requests
    assert system.db.get_affinity_score(user_id=7001) == 50
    store = achievements.AchievementStore()
    try:
        assert not store.has_unlock(7001, 'snow_leopard_friend')
        assert store.get_progress(7001, 'chat_count') == 0
    finally:
        store.close()


def test_game_record_is_loaded_only_for_game_related_chat(system, monkeypatch):
    from src.services import game_records

    record = [{
        "record_id": "g1",
        "game": "werewolf",
        "created_at": "2026-12-27T12:00:00+08:00",
        "mode": "标准模式",
        "player_count": 9,
        "result": {"winner": "雪豹阵营"},
        "participants": [{"seat": 1, "role": "牢大(猎人)", "winner": True}],
        "key_events": ["猎人带走了最后一狼"],
    }]
    monkeypatch.setattr(
        game_records,
        "peek_recent_game_context",
        lambda **kwargs: list(record) if kwargs.get("group_id") == 123 else [],
    )
    asyncio.run(runtime.handle_group_message(
        system.service,
        event(1, '雪豹，上一把牢大怎么带走的'),
    ))
    assert system.configs[-1]['_recent_game_record'] == record
    from src.services._ai.group_reply import _conversation_background
    background = _conversation_background(system.configs[-1])
    assert background['recent_game_record'] == record

    asyncio.run(runtime.handle_group_message(
        system.service,
        event(2, '雪豹，今天吃什么'),
    ))
    assert system.configs[-1]['_recent_game_record'] == []


def test_window_judgement_does_not_call_model_without_send_capacity(system, monkeypatch):
    state = system.state
    state.group_id = 123
    state.summon(7, 1)
    record = state.observe(event(2, '那为什么呢'))
    for _ in range(3):
        state.record_ordinary_delivery(7, 123)

    def unexpected(*args, **kwargs):
        pytest.fail('没有普通聊天发送额度时不应消耗模型调用')

    monkeypatch.setattr(runtime, 'create_completion', unexpected)
    result = asyncio.run(runtime._judge_and_reply(
        system.assistant,
        state,
        record,
        'window',
    ))
    assert result == {'text': '', 'delivered': False}


def test_ordinary_chat_collects_same_user_supplement_into_one_request(system, monkeypatch):
    monkeypatch.setattr(state_module, 'COLLECTION_IDLE_SECONDS', 0.05)

    async def run():
        first = asyncio.create_task(runtime.handle_group_message(system.service, event(1, '雪豹你好')))
        await asyncio.sleep(0.01)
        await runtime.handle_group_message(system.service, event(2, '再说得具体一点'))
        await first

    asyncio.run(run())
    assert system.snapshots == [[]]
    assert len(system.requests) == 1
    assert system.state.tasks[-1]['source_message_ids'] == [1, 2]


def test_messages_during_processing_merge_into_one_pending_batch(system, monkeypatch):
    state = system.state
    state.group_id = 123
    gate = asyncio.Event()
    started = asyncio.Event()
    received = []
    original_reply = system.assistant.reply

    async def delayed_reply(event, config):
        received.append((
            list(config['_current_conversation_record']['source_message_ids']),
            config['_current_conversation_record']['text'],
        ))
        if len(received) == 1:
            started.set()
            await gate.wait()
        return await original_reply(event, config)

    monkeypatch.setattr(system.assistant, 'reply', delayed_reply)

    async def run():
        first = asyncio.create_task(runtime.handle_group_message(
            system.service,
            event(1, '雪豹第一个问题'),
        ))
        await asyncio.wait_for(started.wait(), timeout=1)
        second = asyncio.create_task(runtime.handle_group_message(
            system.service,
            event(2, '雪豹补充问题'),
        ))
        for _ in range(100):
            if 7 in state.pending_collections:
                break
            await asyncio.sleep(0)
        assert 7 in state.pending_collections
        await runtime.handle_group_message(system.service, event(3, '再补充一'))
        await runtime.handle_group_message(system.service, event(4, '再补充二'))
        gate.set()
        done, pending = await asyncio.wait({first, second}, timeout=3)
        assert not pending, [
            (
                task.done(),
                repr(task.exception()) if task.done() and not task.cancelled() else None,
            )
            for task in (first, second)
        ]
        for task in done:
            task.result()

    asyncio.run(run())
    assert len(system.requests) == 2
    assert [task['source_message_ids'] for task in state.tasks] == [[1], [2, 3, 4]]
    assert [item[0] for item in received] == [[1], [2, 3, 4]]
    assert '再补充一' in received[1][1] and '再补充二' in received[1][1]


def test_ordinary_chat_allows_only_three_started_rounds_per_user_in_ten_seconds(system):
    async def run():
        for message_id in (1, 2, 3, 4):
            await runtime.handle_group_message(system.service, event(message_id, f'雪豹第{message_id}个问题'))

    asyncio.run(run())
    assert len(system.requests) == 3
    assert [task['message_id'] for task in system.state.tasks] == [1, 2, 3]


def test_successfully_answered_source_cannot_be_selected_by_later_interjection(system):
    record = system.state.observe(event(1, '雪豹你好'))
    system.state.complete(record, reply='已回复', response_id=101, sent=True)
    assert not system.state.can_send(1)


async def after_wait(system, message):
    await runtime.handle_group_message(system.service, message)
    timer = system.state.pending_interjections[message.user_id]
    system.now[0] += 120
    timer._run()
    timer.cancel()
    await asyncio.sleep(0.08)


def test_interjection_survives_old_180_second_cutoff_until_deadline(system):
    async def run():
        await runtime.handle_group_message(system.service, event(1, '这首曲子的配器有点意思'))
        timer = system.state.pending_interjections[7]
        system.now[0] += 181
        timer._run()
        await asyncio.sleep(0.08)

    asyncio.run(run())
    assert system.quotes == [(1, '围绕这句话接话。')]
    assert system.state.interject_candidates == {}


def test_pending_interjection_resumes_from_persisted_deadline_without_closure(system):
    async def run():
        await runtime.handle_group_message(system.service, event(1, '这首曲子的配器有点意思'))
        original = system.state.pending_interjections.pop(7)
        original.cancel()
        stored = system.db.get_service_state_entry('ai', 'conversation', '99:interject_candidates')
        assert stored['7']['message_id'] == 1
        assert stored['7']['due_at'] == system.now[0] + 120
        assert stored['7']['expires_at'] == stored['7']['due_at'] + 120
        assert stored['7']['task_id']

        system.now[0] += 60
        restored = ConversationState(system.db, 99, clock=lambda: system.now[0], group_id=123)
        assert restored.interjection_recovery_needed
        assert runtime.resume_pending_interjections(system.service, system.assistant, restored) == 1
        timer = restored.pending_interjections[7]
        system.now[0] += 60
        timer._run()
        await asyncio.sleep(0.08)

        assert system.quotes == [(1, '围绕这句话接话。')]
        assert restored.interject_candidates == {}
        assert runtime.resume_pending_interjections(system.service, system.assistant, restored) == 0

    asyncio.run(run())


def test_startup_restore_schedules_candidates_without_waiting_for_next_message(
    system,
    monkeypatch,
):
    from src.services._ai import assistant as assistant_module

    first = system.state.observe(event(1, '这首曲子的配器有点意思', user=7))
    second = system.state.observe(event(2, '这段节奏也想接一句', user=8))
    first_candidate = system.state.queue_interjection_candidate(first, task_id='chat:first')
    second_candidate = system.state.queue_interjection_candidate(second, task_id='chat:second')
    first_candidate.update(status='ready')
    second_candidate.update(status='checking')
    system.state.save('interject_candidates', {
        '7': first_candidate,
        '8': second_candidate,
    })
    state_module._states.clear()

    real_state = state_module.ConversationState
    monkeypatch.setattr(
        state_module,
        'ConversationState',
        lambda db, self_id, **kwargs: real_state(
            db,
            self_id,
            clock=lambda: system.now[0],
            **kwargs,
        ),
    )
    group = SimpleNamespace(group_id=123, db=system.db)
    manager = SimpleNamespace(
        get_group=lambda group_id, self_id=None: group,
        get_service=lambda *args, **kwargs: asyncio.sleep(0, result=system.service),
    )

    async def get_service(*args, **kwargs):
        return system.service

    manager.get_service = get_service
    assistant_manager = SimpleNamespace(
        get_group_server=lambda group_id, self_id=None: system.assistant,
    )
    monkeypatch.setattr(
        assistant_module,
        'get_ai_assistant_manager',
        lambda: assistant_manager,
    )

    try:
        restored = asyncio.run(
            state_module.restore_persisted_interjections(
                SimpleNamespace(self_id=99),
                manager,
                [123],
            )
        )
        cached = state_module._states[(99, 123)]
        assert restored == 1
        assert set(cached.pending_interjections) == {7}
        assert set(cached.interject_candidates) == {'7'}
        timer = cached.pending_interjections[7]
        timer.cancel()
    finally:
        state_module._states.clear()


def test_media_completion_renews_window_and_later_interjection_keeps_context(system):
    from nonebot.adapters.onebot.v11 import MessageSegment
    state = system.state
    request = '左右分镜，左边死人感，右边活人感'
    source = state.observe(event(1, request))
    state.summon(7, 1)
    state.complete(source, reply='已接收', response_id=8, sent=True)
    system.now[0] += 120
    assert not state.active_window()
    state.complete_media(message_id=1, user_id=7, request=request, kind='绘画',
                         reply='图片已生成并发送。', response_id=9)
    system.now[0] += 17
    asyncio.run(runtime.handle_group_message(system.service, event(2, '太阴了')))
    assert system.configs[-1]['_conversation_tasks'][-1]['request_text'] == request
    assert state.is_bot_message(9)
    assert not state.recent_media(dict(user_id=8, time=system.now[0]))
    assert state.recent_media(dict(user_id=8, time=system.now[0], reply_id=9))
    system.now[0] += 40
    image = Message(MessageSegment.image('https://example.invalid/unread.jpg'))
    asyncio.run(runtime.handle_group_message(system.service, event(3, image)))
    assert state.recent[-1]['image_count'] == 1 and not state.recent[-1]['images']
    state.observe(event(4, '和溢位', user=8))
    system.now[0] += 34
    assert not state.active_window()
    state.free.update(last_check=system.now[0] - 1801)
    asyncio.run(after_wait(system, event(5, '脱离了我的预想了')))
    payload = json.loads(system.requests[-1]['messages'][-1]['content'])
    assert any(r['text'] == request for r in payload['background'])
    assert any(r['message_id'] == 3 and r['image_count'] == 1 for r in payload['background'])
    assert any(t['request'] == request and t['response_id'] == 9 for t in payload['recent_answers'])
    assert 1 not in {r['message_id'] for r in payload['candidates']}
    assert '和溢位' not in str(payload) and not system.quotes
    assert 'unread.jpg' not in str(payload) and 'tools' not in system.requests[-1]
    system.now[0] += 100
    assert not state.recent_media(dict(user_id=7, time=system.now[0]))


@pytest.mark.parametrize("evidence,delivered", [("太阴了", True), ("和溢位", False), ("", False)])
def test_interjection_requires_feedback_from_same_person(system, monkeypatch, evidence, delivered):
    state = system.state
    state.complete_media(message_id=1, user_id=7, request="画分镜", kind="绘画", reply="图片已发送", response_id=101)
    system.now[0] += 20
    state.observe(event(2, '太阴了'))
    state.observe(event(3, '和溢位', user=8))
    system.now[0] += 75
    last = state.observe(event(4, '脱离了我的预想了'))
    async def model(*args, **kwargs):
        result = dict(target_id=4, source_id=1, evidence=evidence, reply='可能把疲惫感理解得太阴沉了。')
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)))])
    monkeypatch.setattr(runtime, 'create_completion', model)
    result = asyncio.run(runtime._judge_and_reply(system.assistant, state, last, 'interject'))
    assert result['delivered'] is delivered


def test_explicit_summon_then_window_followup_judges_then_replies_with_tools(system):
    async def run():
        await runtime.handle_group_message(system.service, event(1))
        await runtime.handle_group_message(system.service, event(2, '那为什么呢'))
        await runtime.handle_group_message(system.service, event(3, '今天吃了面'))
    asyncio.run(run())
    assert len(system.requests) == 5
    assert system.snapshots[0] == []
    assert system.snapshots[1][-1] == 1
    assert not system.quotes
    # 同一用户请求内的工具/追问调用不再逐次扣减窗口额度，只按窗口内用户轮次扣减。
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
    async def run():
        await after_wait(system, event(1, '这首唐豪瑟序曲很有意思'))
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
    assert system.snapshots == [[], [1]]
    assert not system.quotes


@pytest.mark.parametrize('text', ['*点歌 雪豹', '/点歌 雪豹'])
def test_prefixed_commands_do_not_enter_llm_even_if_they_contain_bot_name(system, text):
    asyncio.run(runtime.handle_group_message(system.service, event(1, text)))
    assert not system.requests and not system.snapshots and not system.quotes


def test_name_mention_in_topic_uses_addressed_judgement_without_opening_window(system, monkeypatch):
    calls = []

    async def addressed(*args):
        calls.append(1)
        return True

    monkeypatch.setattr(runtime, '_addressed_to_bot', addressed, raising=False)
    asyncio.run(runtime.handle_group_message(system.service, event(1, '我昨天在动物园看到雪豹了')))
    assert len(calls) == 1
    assert system.requests and system.snapshots == [[]]
    assert system.state.active_window() is not None


def test_direct_at_must_bypass_optional_name_judgement(system, monkeypatch):
    from nonebot.adapters.onebot.v11 import MessageSegment

    async def forbidden(*_args):
        pytest.fail('直接 @ 不得经过可选回复判断')

    monkeypatch.setattr(runtime, '_addressed_to_bot', forbidden, raising=False)
    requested = event(1, '你好')
    requested.original_message = Message(MessageSegment.at(99)) + Message('你好')
    asyncio.run(runtime.handle_group_message(system.service, requested))
    assert system.snapshots == [[]]


def test_adapter_to_me_from_nickname_with_bot_name_must_reply(system, monkeypatch):
    async def not_addressed(*_args):
        pytest.fail('包含雪豹时不应再调用二次判断')
    monkeypatch.setattr(runtime,'_addressed_to_bot',not_addressed)
    requested=event(1,'今天的新闻里又出现了')
    requested.original_message=Message('雪豹今天的新闻里又出现了')
    requested.is_tome=lambda:True
    asyncio.run(runtime.handle_group_message(system.service,requested))
    assert system.snapshots and system.requests


@pytest.mark.parametrize('text', ['生成一张我在南大的图片，雪豹', '帮我看看，雪豹，这句话是什么意思', '雪豹给我抽张牌'])
def test_bot_name_anywhere_in_message_is_an_explicit_summon(system, text):
    asyncio.run(runtime.handle_group_message(system.service, event(1, text)))
    assert system.snapshots == [[]]
    assert system.state.active_window()['root_id'] == 1


def test_suffix_summon_opens_window_for_screenshot_followup(system):
    async def run():
        await runtime.handle_group_message(system.service, event(1, '生成一张我在南大的图片，雪豹'))
        await runtime.handle_group_message(system.service, event(2, '看来倒装句还是不行'))

    asyncio.run(run())
    assert len(system.requests) == 3
    assert system.snapshots == [[], [1]]


def test_turtle_soup_explicit_request_can_start_without_prior_summon(system):
    asyncio.run(runtime.handle_group_message(system.service, event(1, '我要玩海龟汤')))
    assert system.snapshots == [[]] and not system.quotes


def test_window_self_portrait_request_reaches_full_tool_capable_reply(system):
    async def run():
        await runtime.handle_group_message(system.service, event(1))
        await runtime.handle_group_message(system.service, event(2, '你画一张你的自画像'))
    asyncio.run(run())
    assert system.snapshots == [[], [1]]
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
        from operation_helpers import prepare_end
        with monkeypatch.context() as patch:
            approve = prepare_end(patch)
            await dispatch(7, '雪豹，我猜不出来，你公布汤底')
            assert game.game_is_running
            await approve()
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


def test_window_decision_receives_active_math24_context(system, monkeypatch):
    captured = []
    system.state.summon(7, 1)
    system.state.math24 = {
        "status": "running",
        "numbers": [1, 5, 3, 4],
        "remaining_tries": 2,
        "remaining_seconds": 38,
    }
    record = system.state.observe(event(2, "雪豹，这题你会做吗？"))

    async def model(*args, **kwargs):
        captured.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content='{"target_id":2,"respond":false}'
                    )
                )
            ]
        )

    monkeypatch.setattr(runtime, "create_completion", model)
    result = asyncio.run(
        runtime._judge_and_reply(
            system.assistant,
            system.state,
            record,
            "window",
        )
    )

    payload = json.loads(captured[0]["messages"][1]["content"])
    assert payload["math24"]["numbers"] == [1, 5, 3, 4]
    assert result["respond"] is False


@pytest.fixture
def ended_soup(monkeypatch, tmp_path):
    from src.vendors.nonebot_plugin_sp import solo
    from src.vendors.nonebot_plugin_sp.question_bank import Puzzle

    monkeypatch.setattr(solo, 'STATE_DIR', tmp_path / 'games')
    monkeypatch.setattr(solo.TurtleSoupGameManager(), 'active_games', {})
    game = solo.SoloTurtleSoupGame(123, 7, '99')
    game.puzzle = Puzzle('phone', '无声的铃声', '半夜电话响了', '电话线故障触发自动重拨')
    game._started = game._revealed = True
    game.game_is_running = False
    game.save_state()
    return game


def test_interjection_after_restart_never_reads_old_puzzle(system, ended_soup, monkeypatch):
    def unexpected_restore(*args):
        pytest.fail('自由插话不应加载已结束的对局')

    monkeypatch.setattr(type(ended_soup), 'restore', unexpected_restore)
    system.state.free.update(last_check=system.now[0] - 1801)
    asyncio.run(after_wait(system, event(1, '没有留气口啊')))
    messages = system.requests[0]['messages']
    assert json.loads(messages[-1]['content'])['game'] is None
    assert '海龟汤' not in messages[0]['content']
    assert ended_soup.puzzle.bottom not in str(messages)


def test_ended_soup_does_not_follow_ordinary_chat_or_window(system, ended_soup):
    from src.vendors.nonebot_plugin_sp.solo import TurtleSoupGameManager

    # 结束标记已写入，但游戏管理器还未来得及移除对象。
    TurtleSoupGameManager().active_games[123] = ended_soup

    async def run():
        await runtime.handle_group_message(system.service, event(1, '雪豹，这首歌怎么样'))
        await runtime.handle_group_message(system.service, event(2, '没有留气口啊'))

    asyncio.run(run())
    assert [c['_turtle_soup'] for c in system.configs] == [None, None]
    assert json.loads(system.requests[1]['messages'][-1]['content'])['game'] is None


@pytest.mark.parametrize('text', ['雪豹，上一局汤底是什么', '雪豹，复盘一下海龟汤'])
def test_explicit_soup_review_is_scoped_to_one_reply(system, ended_soup, text):
    async def run():
        await runtime.handle_group_message(system.service, event(1, text))
        await runtime.handle_group_message(system.service, event(2, '这首曲子呢'))

    asyncio.run(run())
    assert system.configs[0]['_turtle_soup']['published_bottom'] == ended_soup.puzzle.bottom
    assert system.configs[1]['_turtle_soup'] is None
    assert system.state.turtle_soup is None
    assert json.loads(system.requests[1]['messages'][-1]['content'])['game'] is None


@pytest.mark.parametrize('text', ['雪豹，解释一下刚刚的答案', '雪豹，海龟汤是什么', '雪豹，火锅汤底怎么做', '雪豹，开一局海龟汤'])
def test_unrelated_question_or_new_game_does_not_restore_soup(system, ended_soup, text):
    asyncio.run(runtime.handle_group_message(system.service, event(1, text)))
    assert system.configs[0]['_turtle_soup'] is None


def test_free_interjection_knows_chat_is_not_the_turtle_soup_host(system, monkeypatch):
    captured = []
    system.state.turtle_soup = {'status': 'running', 'mode': 'companion', 'source': 'turtle_soup_host',
                               'records': [{'source': 'turtle_soup_host', 'question': '门铃故障了？', 'answer': '是'}]}
    previous = system.state.observe(event(1, '那是故障吗？'))
    system.state.complete(previous, reply='不是故障，是有人按门铃。', response_id=101, sent=True)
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


@pytest.mark.parametrize("text", ["别烦我", "先别说了", "不用回了"])
def test_stop_only_current_speaker_and_explicit_resumption(system, text):
    system.state.summon(7, 100)
    system.state.summon(8, 101)
    asyncio.run(runtime.handle_group_message(system.service, event(1, text)))
    assert not system.requests and system.state.paused["7"] == system.now[0] + 600
    assert system.state.active_window()["participants"] == {8}
    asyncio.run(runtime.handle_group_message(system.service, event(2, "雪豹，你好")))
    assert "7" not in system.state.paused and len(system.requests) == 1


def test_mentions_in_other_bot_conversation_are_not_invitations(system):
    from nonebot.adapters.onebot.v11 import MessageSegment
    for i, text in enumerate(("你认识雪豹吗", "雪豹刚刚只发了一张图", "雪豹，帮我看看"), 1):
        current = event(i, text)
        current.original_message = Message(MessageSegment.at(88)) + Message(text)
        asyncio.run(runtime.handle_group_message(system.service, current))
    assert len(system.requests) == 1
    assert system.state.active_window()["root_id"] == 3
