import asyncio
from collections import defaultdict
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai import conversation_runtime
from src.services._ai import conversation_state as conversation_state_module
from src.services._ai.conversation_state import ConversationState
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.services._ai.group_reply import GroupReplyMixin
from src.services._ai.message_references import resolve_reply_reference
from src.services._ai.model_requests import ModelRun, model_run
from src.services._ai.message_utils import build_message_record
from src.support.tool_delivery import quoted_message
from src.services._vision.tools import VisionToolMixin


class MemoryDB:
    def __init__(self):
        self.values = {}

    def get_service_state_entry(self, *key):
        return self.values.get(key)

    def upsert_service_state_entry(self, *args):
        self.values[args[:-1]] = args[-1]

    def list_service_state_entries(self, *args):
        return []


def event(mid, text='雪豹，这张图是什么？', *, user=7, message=None, reply=None):
    return SimpleNamespace(
        self_id=99, group_id=123, user_id=user, message_id=mid, reply=reply,
        sender=SimpleNamespace(user_id=user, nickname=f'群友{user}', card='', role='member'),
        get_message=lambda: message if message is not None else Message(text), is_tome=lambda: False,
    )


def image(url):
    return Message(MessageSegment.image(url))


class Bot:
    self_id = 99

    def __init__(self, messages=None):
        self.messages = messages or {}
        self.reads, self.sent = [], []

    async def get_msg(self, *, message_id):
        self.reads.append(message_id)
        if message_id not in self.messages:
            raise RuntimeError('message unavailable')
        return self.messages[message_id]

    async def send_group_msg(self, **kwargs):
        self.sent.append(kwargs)
        return {'message_id': 900 + len(self.sent)}


def stored(mid, message, *, user=8, group_id=123):
    return dict(message_id=mid, group_id=group_id, sender={'user_id': user, 'nickname': f'群友{user}'},
                message=message, time=100, message_type='group', real_id=mid)


class Assistant(GroupReplyMixin, AIAssistantDialogRuntimeMixin):
    server_id = 123
    CHAT_BUFFER_MAX_MESSAGES = 10
    CHAT_BUFFER_MAX_LENGTH = 1500

    def __init__(self, bot):
        self._bot = bot
        self._config = {'group_mode': True, 'rate_limit_enabled': False}
        self._image_registry, self._video_registry = {}, {}
        self._image_counter = self._video_counter = 0
        self._chat_buffer, self.msg_list = [], [{'role': 'system', 'content': '雪豹'}]
        self.user_reply_history = defaultdict(list)
        self.calls, self.analysed = 0, []
        self.context = None

    def _get_runtime_bot(self):
        return self._bot

    def _get_service_manager(self):
        return None

    def _normalize_registry_media_url(self, url, media_type):
        return url

    def add_message(self, record):
        self.msg_list.append(record)

    def _record_group_text_output(self, *args, **kwargs):
        pass

    async def _get_response(self, context):
        self.calls += 1
        self.context = context
        # 仅模拟模型选参和视觉上游，运行实际识图工具及QQ发送出口。
        if self._image_registry:
            target_id = context['service_config'].get('_reference_target_id')
            records = context['service_config'].get('_conversation_records', [])
            target = next((item for item in records if item['message_id'] == target_id), None)
            selected_id = target['image_ids'][0] if target and target.get('image_ids') else list(self._image_registry)[-1]
            vision = VisionToolMixin()
            async def describe(url, prompt=None):
                self.analysed.append(url)
                return '这是猫。'
            vision._describe_image_api = describe
            result = await vision.describe_image_core(user_id=7, group_id=123, image_id=selected_id,
                                                      image_registry=context['image_registry'])
            assert result['success']
        return '这是猫。'

    async def send(self, text, *args, **kwargs):
        if not text:
            return None
        return await self._bot.send_group_msg(group_id=123, message=Message(text))


def config(state, current):
    return {'group_mode': True, 'voice_enable': False,
            '_conversation_records': state.snapshot(current)}


def test_unquoted_recent_picture_is_not_auto_resolved_only_retrieved_on_demand():
    from unittest.mock import AsyncMock
    from src.services._ai.context_retrieval import find_messages, inspect_message_media_tool
    from src.services._ai.message_references import prepare_reference_context
    state = ConversationState(MemoryDB(), 99)
    pic = image("https://example.test/old.png")
    state.observe(event(10, message=pic))
    state.clear_media(10)
    data = stored(10, image('https://example.test/new.png'), user=7)
    bot = Bot({10: data})
    assistant = Assistant(bot)
    chat = event(11, "脱离了我的预想了")
    chat_config = config(state, state.observe(chat))
    asyncio.run(prepare_reference_context(assistant, chat, chat_config))
    assert not bot.reads and not assistant._image_registry
    question = event(12, "雪豹，我刚发的图是什么")
    current = state.observe(question)
    result = asyncio.run(prepare_reference_context(assistant, question, config(state, current)))
    assert not bot.reads and not assistant._image_registry
    assert '_reference_target_id' not in result and not result['_reference_clarification']
    found = find_messages(state, current, media_type="image")
    assert [item["message_id"] for item in found] == [10]
    assert found[0]["attachments"][0]["handle"] == "msg:10:image"
    vision = SimpleNamespace(_describe_image_api=AsyncMock(return_value="这是一只猫。"))
    manager = SimpleNamespace(get_service=AsyncMock(return_value=vision))
    inspected = asyncio.run(inspect_message_media_tool(
        {"message_id": 10},
        {"group_id": 123, "self_id": 99, "event": question, "bot": bot, "service_manager": manager},
    ))
    assert inspected["success"] and inspected["message"] == "这是一只猫。"
    assert bot.reads == [10]
    assert not state.recent[0]['images']


def test_generated_picture_is_distinct_from_requesters_newer_picture():
    from src.services._ai.context_retrieval import build_retrieval_manifest, find_messages
    clock = [100.0]
    state = ConversationState(MemoryDB(), 99, clock=lambda: clock[0], group_id=123)
    state.complete_media(message_id=1, user_id=7, request="画幅风景", kind="绘画", reply="图片已发送", response_id=9)
    clock[0] = 101.0
    state.observe(event(10, message=image('https://example.test/mine.png')))
    state.clear_media(10)
    clock[0] = 102.0
    question = event(12, "雪豹，你刚画的图是什么")
    current = state.observe(question)
    generated = find_messages(state, current, media_type="image", sender_id=99)
    assert [(item["message_id"], item["role"]) for item in generated] == [(9, "assistant")]
    own = find_messages(state, current, media_type="image", sender_id=7)
    assert [(item["message_id"], item["role"]) for item in own] == [(10, "user")]
    media = build_retrieval_manifest(state, current)["recent_media"]
    assert {item["message_id"] for item in media} == {9, 10}
    assert all(item["loaded"] is False for item in media)


def test_old_quoted_image_is_fetched_after_history_eviction_and_answer_quotes_original():
    bot = Bot({10: stored(10, image('https://example.test/old.png'))})
    assistant = Assistant(bot)
    state = ConversationState(MemoryDB(), 99)
    state.observe(event(10, message=image('https://example.test/old.png')))
    for mid in range(11, 65):
        state.observe(event(mid, '普通聊天', user=8))
    question = event(65, message=MessageSegment.reply(10) + Message('雪豹，这张图是什么？'))
    current = state.observe(question)
    assert not any(item['message_id'] == 10 for item in state.recent)
    result = asyncio.run(assistant.reply(question, config(state, current)))
    assert result['delivered'] and assistant.analysed == ['https://example.test/old.png']
    assert assistant.context['reply_message_id'] == 10
    assert build_message_record(assistant.context['reply_message_obj'])['image_urls'] == ['https://example.test/old.png']
    assert bot.sent[-1]['message'][0].type == 'reply'
    assert bot.sent[-1]['message'][0].data['id'] == '10'
    assert '10' in assistant.msg_list[-1]['content']


def test_song_receipt_keeps_task_without_extra_chat(monkeypatch):
    assistant = Assistant(Bot())
    async def delivered(context):
        context['_task_tool_results'].append({'name': 'multincm_get_song_url', 'result': {
            'delivered': True, 'delivery': [{'message_id': 108}], 'data': {'name': 'Don Giovanni'}}})
        return ''
    async def unexpected(*args, **kwargs):
        pytest.fail('点歌已送达，不再调用聊天发送')
    monkeypatch.setattr(assistant, '_get_response', delivered)
    monkeypatch.setattr(assistant, 'send', unexpected)
    result = asyncio.run(assistant.reply(event(10, '我要莫扎特的'), {
        '_ordinary_chat': True, '_conversation_records': [],
        '_resolved_task': {'request': '点莫扎特的唐璜', 'source': 9},
    }))
    assert result['delivered'] and result['receipt']['message_id'] == 108
    assert '点莫扎特的唐璜' in assistant.msg_list[-2]['content']
    assert '我要莫扎特的' in assistant.msg_list[-1]['content']


def test_continued_information_search_uses_topic_but_keeps_original_message(monkeypatch):
    from src.services._ai import group_reply
    from unittest.mock import AsyncMock
    assistant = Assistant(Bot())
    assistant.is_searching = False
    search = AsyncMock(return_value='https://example.test/search')
    monkeypatch.setattr(group_reply, 'run_search_spider_and_get_first_result', search)
    monkeypatch.setattr(group_reply, 'fetch_answers', AsyncMock(return_value='检索内容'))
    monkeypatch.setattr(assistant, '_sync_recent_assistant_outputs', AsyncMock())
    result = asyncio.run(assistant.reply_with_zhihu(event(10, '首演呢？？'), {
        '_resolved_task': {'request': '唐璜什么时候首演', 'query': '莫扎特 唐璜 首演时间', 'source': 9},
    }))
    assert result['delivered']
    search.assert_awaited_once_with('莫扎特 唐璜 首演时间')
    assert assistant.msg_list[-1]['content'] == '首演呢？？'


def test_old_text_quote_preserves_content_and_original_sender_even_when_bot_authored():
    text = '原消息正文：第一行\n第二行包含具体数字 314159'
    bot = Bot({10: stored(10, Message(text), user=99)})
    assistant = Assistant(bot)
    question = event(65, message=MessageSegment.reply(10) + Message('雪豹，解释原话'))
    result = asyncio.run(assistant.reply(question, {'_conversation_records': []}))
    assert result['delivered']
    assert '314159' in assistant.msg_list[-1]['content']
    assert 'QQ：99' in assistant.msg_list[-1]['content'] and 'QQ：7' in assistant.msg_list[-1]['content']
    assert assistant.context['reply_text'] == text
    assert bot.sent[-1]['message'][0].data['id'] == '10'


def test_original_message_reply_segment_is_used_when_adapter_removed_it():
    bot = Bot({10: stored(10, Message('完整原话'))})
    question = event(65, '雪豹，解释一下')
    question.original_message = MessageSegment.reply(10) + question.get_message()
    reference = asyncio.run(resolve_reply_reference(question, bot))
    assert reference['available'] and reference['text'] == '完整原话'
    assert bot.reads == [10]
    assert ConversationState(MemoryDB(), 99).observe(question)['reply_id'] == 10


def test_adapter_hydrated_old_quote_does_not_require_it_in_local_history():
    question = event(65, reply=SimpleNamespace(message_id=10, message=image('https://example.test/old.png'),
                                             sender=SimpleNamespace(user_id=8), time=1))
    bot = Bot()
    reference = asyncio.run(resolve_reply_reference(question, bot))
    assert reference['available'] and reference['images'] == ['https://example.test/old.png']
    assert not bot.reads


@pytest.mark.parametrize('failure', ['missing', 'other_group', 'wrong_id'])
def test_missing_or_foreign_quote_does_not_guess_or_analyse_other_images(failure):
    payload = stored(11 if failure == 'wrong_id' else 10, image('https://example.test/other.png'),
                     group_id=456 if failure == 'other_group' else 123)
    bot = Bot({} if failure == 'missing' else {10: payload})
    assistant = Assistant(bot)
    question = event(65, message=MessageSegment.reply(10) + Message('雪豹，这张图是什么？'))
    result = asyncio.run(assistant.reply(question, {'_conversation_records': []}))
    assert result['delivered'] and assistant.calls == 0 and not assistant.analysed
    assert '没能取到' in result['text']


def test_own_latest_image_is_found_by_sender_even_when_snapshot_omits_it():
    from src.services._ai.context_retrieval import build_retrieval_manifest, find_messages
    state = ConversationState(MemoryDB(), 99, group_id=123)
    state.observe(event(10, message=image('https://example.test/mine.png')))
    for mid in [*range(11, 20), *range(22, 40)]:
        state.observe(event(mid, '我的普通聊天', user=7))
    state.observe(event(20, message=image('https://example.test/someone-else.png'), user=8))
    question = event(41, '雪豹，我刚刚发的图是什么？')
    current = state.observe(question)
    initial = config(state, current)
    assert not any(item['message_id'] == 10 for item in initial['_conversation_records'])
    own = find_messages(state, current, sender_id=7, media_type="image")
    assert [item["message_id"] for item in own] == [10]
    others = find_messages(state, current, sender_id=8, media_type="image")
    assert [item["message_id"] for item in others] == [20]
    manifest = build_retrieval_manifest(state, current)
    assert manifest["recent_media"] and all(item["loaded"] is False for item in manifest["recent_media"])
    assert "find_messages" in manifest["available_tools"]
    assistant = Assistant(Bot({10: stored(10, image('https://example.test/mine.png'), user=7)}))
    result = asyncio.run(assistant.reply(question, initial))
    assert result['delivered']
    background = json.loads(assistant.msg_list[1]['content'].split('\n', 1)[1])
    assert "retrieval_manifest" in background and "recent_turns" in background
    assert not assistant._image_registry and not assistant.analysed
    assert '_reference_target_id' not in initial


def test_two_own_images_retrieval_returns_order_for_model_to_pick_latest():
    from src.services._ai.context_retrieval import find_messages, inspect_message_media_tool
    state = ConversationState(MemoryDB(), 99, group_id=123)
    state.observe(event(10, message=image('https://example.test/first.png')))
    state.observe(event(11, message=image('https://example.test/latest.png')))
    question = event(12, '雪豹，我刚刚发的图片是什么？')
    current = state.observe(question)
    found = find_messages(state, current, sender_id=7, media_type="image")
    assert [item["message_id"] for item in found] == [10, 11]
    bot = Bot({11: stored(11, image('https://example.test/latest.png'), user=7)})
    vision = SimpleNamespace(_describe_image_api=AsyncMock(return_value="第二张图。"))
    manager = SimpleNamespace(get_service=AsyncMock(return_value=vision))
    result = asyncio.run(inspect_message_media_tool(
        {"message_id": 11},
        {"group_id": 123, "self_id": 99, "event": question, "bot": bot, "service_manager": manager},
    ))
    assert result["success"] and result["message"] == "第二张图。"
    assert bot.reads == [11]
    assert "latest.png" not in str(found)


@pytest.mark.parametrize('owner', ['mention', 'name'])
def test_another_senders_image_is_selected_by_sender_filter(owner):
    from src.services._ai.context_retrieval import find_messages, inspect_message_media_tool
    state = ConversationState(MemoryDB(), 99, group_id=123)
    state.observe(event(10, message=image('https://example.test/member8.png'), user=8))
    state.observe(event(11, message=image('https://example.test/member9.png'), user=9))
    message = MessageSegment.at(8) + Message('雪豹，他刚刚发的图是什么？') if owner == 'mention' else Message('雪豹，群友8刚刚发的图是什么？')
    question = event(12, message=message)
    current = state.observe(question)
    found = find_messages(state, current, sender_id=8, media_type="image")
    assert [item["message_id"] for item in found] == [10]
    bot = Bot({10: stored(10, image('https://example.test/member8.png'), user=8)})
    vision = SimpleNamespace(_describe_image_api=AsyncMock(return_value="群友8的图。"))
    manager = SimpleNamespace(get_service=AsyncMock(return_value=vision))
    result = asyncio.run(inspect_message_media_tool(
        {"message_id": 10},
        {"group_id": 123, "self_id": 99, "event": question, "bot": bot, "service_manager": manager},
    ))
    assert result["success"] and result["message"] == "群友8的图。"
    assert bot.reads == [10]


def test_explicit_quote_takes_precedence_over_latest_own_image():
    state = ConversationState(MemoryDB(), 99)
    state.observe(event(20, message=image('https://example.test/mine.png')))
    bot = Bot({10: stored(10, image('https://example.test/quoted.png'))})
    question = event(21, message=MessageSegment.reply(10) + Message('雪豹，这张图是什么？'))
    current = state.observe(question)
    assistant = Assistant(bot)
    assert asyncio.run(assistant.reply(question, config(state, current)))['delivered']
    assert assistant.analysed == ['https://example.test/quoted.png']
    assert bot.sent[-1]['message'][0].data['id'] == '10'


@pytest.mark.parametrize('question_text', ['雪豹，我之前发的图是什么？', '雪豹，那张图是什么？'])
def test_unspecified_images_use_retrieval_not_prompt_clarification(question_text):
    from src.services._ai.context_retrieval import build_retrieval_manifest, find_messages
    state = ConversationState(MemoryDB(), 99, group_id=123)
    state.observe(event(10, message=image('https://example.test/first.png')))
    state.observe(event(11, message=image('https://example.test/second.png')))
    question = event(12, question_text)
    current = state.observe(question)
    found = find_messages(state, current, media_type="image")
    assert [item["message_id"] for item in found] == [10, 11]
    assert found[-1]["attachments"][0]["handle"] == "msg:11:image"
    manifest = build_retrieval_manifest(state, current)
    assert manifest["recent_media"] and all(item["loaded"] is False for item in manifest["recent_media"])
    assistant = Assistant(Bot())
    settings = dict(config(state, current), _retrieval_manifest=manifest)
    result = asyncio.run(assistant.reply(question, settings))
    assert result['delivered'] and assistant.calls == 1
    assert not assistant._image_registry and not assistant.analysed
    background = json.loads(assistant.msg_list[1]['content'].split('\n', 1)[1])
    assert background["retrieval_manifest"]["recent_media"]
    assert "second.png" not in json.dumps(background, ensure_ascii=False)


def test_unavailable_implicit_image_is_reported_by_inspect_tool_not_fabricated():
    from src.services._ai.context_retrieval import inspect_message_media_tool
    bot = Bot()
    question = event(12, '雪豹，我刚刚发的图是什么？')
    vision = SimpleNamespace(_describe_image_api=AsyncMock())
    manager = SimpleNamespace(get_service=AsyncMock(return_value=vision))
    result = asyncio.run(inspect_message_media_tool(
        {"message_id": 11},
        {"group_id": 123, "self_id": 99, "event": question, "bot": bot, "service_manager": manager},
    ))
    assert result["success"] is False
    assert "平台读取消息失败" in result["message"] or "不存在" in result["message"]
    vision._describe_image_api.assert_not_awaited()


def test_multiple_images_in_one_message_are_passed_together():
    message = image('https://example.test/one.png') + image('https://example.test/two.png')
    question = event(12, message=message)
    assistant = Assistant(Bot())
    result = asyncio.run(assistant.reply(question, {'group_mode': True, '_conversation_records': []}))
    assert result['delivered']
    assert set(assistant.context['image_registry'].values()) == {
        'https://example.test/one.png',
        'https://example.test/two.png',
    }


def test_ordinary_chat_sends_model_generated_message_list_in_order():
    conversation_state_module.reset_ordinary_rate_limits()
    state = ConversationState(MemoryDB(), 99, group_id=123)
    question = event(12, '雪豹，分两点说')
    current = state.observe(question)
    bot = Bot({12: stored(12, Message('雪豹，分两点说'), user=7)})
    assistant = Assistant(bot)
    assistant._conversation_state = state
    async def response(_context):
        return '<msg>第一点。</msg><msg>第二点。</msg>'
    async def no_wait(_group_id):
        return None
    assistant._get_response = response
    state.wait_ordinary_send_gap = no_wait
    result = asyncio.run(assistant.reply(question, {
        'group_mode': True,
        '_ordinary_chat': True,
        '_quote_message_id': 12,
        '_current_conversation_record': current,
        '_conversation_records': state.snapshot(current),
    }))
    assert result['delivered'] and len(result['message_ids']) == 2
    assert [item['message'][-1].data['text'] for item in bot.sent] == [
        '第一点。',
        '第二点。',
    ]
    assert all(item['message'][0].type == 'reply' and item['message'][0].data['id'] == '12' for item in bot.sent)


def test_ordinary_chat_merges_segments_when_rate_budget_is_low():
    conversation_state_module.reset_ordinary_rate_limits()
    state = ConversationState(MemoryDB(), 99, group_id=123)
    state.record_ordinary_delivery(7, 123)
    state.record_ordinary_delivery(7, 123)
    assistant = Assistant(Bot())
    messages = assistant._split_ordinary_messages('<msg>一。</msg><msg>二。</msg><msg>三。</msg>')
    capacity = state.ordinary_message_capacity(7, 123, len(messages))
    assert capacity == 1
    assert assistant._merge_ordinary_messages(messages, capacity) == ['一。 二。 三。']


def test_ordinary_chat_partial_send_failure_does_not_retry_or_send_tail():
    conversation_state_module.reset_ordinary_rate_limits()
    try:
        state = ConversationState(MemoryDB(), 99, group_id=123)
        question = event(12, '雪豹，分三点说')
        current = state.observe(question)
        assistant = Assistant(Bot())
        assistant._conversation_state = state
        calls = []

        async def send(text, *args, **kwargs):
            calls.append(text)
            return {'message_id': 1} if len(calls) == 1 else None

        async def no_wait(_group_id):
            return None

        assistant.send = send
        state.wait_ordinary_send_gap = no_wait
        sent, receipts = asyncio.run(assistant._send_ordinary_messages(
            response='<msg>第一点。</msg><msg>第二点。</msg><msg>第三点。</msg>',
            event=question,
            quote_id=0,
            source_record=current,
        ))
        assert sent == ['第一点。']
        assert len(receipts) == 1 and len(calls) == 2
    finally:
        conversation_state_module.reset_ordinary_rate_limits()


def test_ordinary_chat_user_cancellation_stops_remaining_segments():
    conversation_state_module.reset_ordinary_rate_limits()
    try:
        state = ConversationState(MemoryDB(), 99, group_id=123)
        question = event(12, '雪豹，分三点说')
        current = state.observe(question)
        assistant = Assistant(Bot())
        assistant._conversation_state = state
        calls = []

        async def send(text, *args, **kwargs):
            calls.append(text)
            if len(calls) == 1:
                state.observe(event(13, '不用回复了', user=7))
            return {'message_id': len(calls)}

        async def no_wait(_group_id):
            return None

        assistant.send = send
        state.wait_ordinary_send_gap = no_wait
        sent, receipts = asyncio.run(assistant._send_ordinary_messages(
            response='<msg>第一点。</msg><msg>第二点。</msg><msg>第三点。</msg>',
            event=question,
            quote_id=0,
            source_record=current,
        ))
        assert sent == ['第一点。']
        assert len(receipts) == 1 and len(calls) == 1
    finally:
        conversation_state_module.reset_ordinary_rate_limits()


def test_help_me_look_at_his_picture_uses_sender_filter_not_mine():
    from src.services._ai.context_retrieval import find_messages
    state = ConversationState(MemoryDB(), 99, group_id=123)
    state.observe(event(10, message=image('https://example.test/mine.png')))
    state.observe(event(11, message=image('https://example.test/his.png'), user=8))
    question = event(12, '雪豹，帮我看看他刚刚发的图是什么')
    current = state.observe(question)
    assert [item["message_id"] for item in find_messages(state, current, sender_id=8, media_type="image")] == [11]
    assert [item["message_id"] for item in find_messages(state, current, sender_id=7, media_type="image")] == [10]


def test_tool_delivery_uses_same_original_quote_as_final_answer():
    bot = Bot({10: stored(10, image('https://example.test/old.png'))})
    assistant = Assistant(bot)
    state = ConversationState(MemoryDB(), 99)
    run = ModelRun(state, 'normal')
    async def exercise():
        with model_run(run):
            await assistant.reply(event(65, message=MessageSegment.reply(10) + Message('雪豹，这张图是什么？')),
                                  {'_conversation_records': []})
            output = quoted_message(Message('工具实际交付'))
            assert output[0].type == 'reply' and output[0].data['id'] == '10'
    asyncio.run(exercise())


def test_window_image_question_uses_tool_capable_route(monkeypatch):
    state = ConversationState(MemoryDB(), 99)
    state.summon(7, 1)
    assistant = Assistant(Bot({2: stored(2, Message('我刚刚发的图是什么？'), user=7)}))
    assistant.black_list, assistant.nickname = [], None
    assistant.character = SimpleNamespace(name='雪豹')
    assistant._bind_runtime_bot = lambda bot: None
    captured = []
    async def reply(question, config):
        captured.append(config)
        return {'text': '这是一张图', 'delivered': True}
    assistant.reply = reply
    service = SimpleNamespace(enabled=True, group=SimpleNamespace(db=state.db, group_id=123),
                              participation_mode='natural', get_ai_assistant=lambda e: assistant,
                              voice_enable=False, music_enable=False, tools_enable=True, thinking_enable=False,
                              rate_limit_enable=False, rate_limit_per_hour=100, _get_trigger_character_name=lambda *a: None)
    monkeypatch.setattr(conversation_runtime, '_is_other_bot', lambda e: False)
    monkeypatch.setattr(conversation_runtime, '_is_command', lambda *a: False)
    monkeypatch.setattr(conversation_runtime, 'get_conversation_state', lambda *a: state)
    monkeypatch.setattr(conversation_runtime, 'DEBOUNCE_SECONDS', 0)
    async def decision(*_args):
        return {'respond': True}
    monkeypatch.setattr(conversation_runtime, '_judge_and_reply', decision)
    asyncio.run(conversation_runtime.handle_group_message(service, event(2, '我刚刚发的图是什么')))
    assert len(captured) == 1 and captured[0]['tools_enable']


@pytest.mark.parametrize('status', ['running', 'ended'])
def test_authoritative_game_context_reaches_actual_group_reply_prompt(status):
    assistant = Assistant(Bot())
    game = {'status': status, 'title': '杯子', 'surface': '每天多一个杯子', 'records': []}
    if status == 'ended':
        game['published_bottom'] = '朋友有钥匙，半夜来喝水。'
    asyncio.run(assistant.reply(event(70, '雪豹，刚刚的题是怎么回事'),
                               {'_conversation_records': [], '_turtle_soup': game}))
    instruction = next(item['content'] for item in assistant.msg_list if '海龟汤权威状态' in item['content'])
    if status == 'running':
        assert 'play_turtle_soup' in instruction and '未提供汤底不代表没有保存答案' in instruction
    else:
        assert '本局已经结束' in instruction and 'published_bottom' in instruction
    assert json.loads(instruction.split('\n', 1)[1]) == game


def test_command_recommendation_catalog_reaches_chat_request_without_executing_commands(monkeypatch):
    from src.services._ai import command_context
    from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
    catalog = [{'command': '/查看牌义', 'description': '查看指定牌的含义', 'accepts_arguments': True}]
    async def available(*args):
        return catalog
    monkeypatch.setattr(command_context, 'available_commands', available)
    class RequestAssistant(Assistant, AIAssistantApiRuntimeMixin):
        async def _get_response(self, context):
            self.request_messages = self._build_request_messages()
            return '可以使用 /查看牌义。'
    assistant = RequestAssistant(Bot())
    asyncio.run(assistant.reply(event(71, '雪豹，能不能看牌义'), {'_conversation_records': []}))
    instruction = next(item['content'] for item in assistant.request_messages if item['content'].startswith('[本群可用指令]'))
    assert 'open_tool_category' in instruction and 'search_tools' in instruction
    assert '不得声称完成' in instruction and catalog[0]['command'] not in instruction


@pytest.mark.parametrize('ended', [False, True])
@pytest.mark.parametrize('mode', ['host', 'companion'])
def test_host_facts_and_chat_replies_keep_distinct_sources_in_model_request(tmp_path, monkeypatch, ended, mode):
    import nonebot
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.vendors.nonebot_plugin_sp import solo
    from src.vendors.nonebot_plugin_sp.question_bank import Puzzle
    from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin

    monkeypatch.setattr(solo, 'STATE_DIR', tmp_path / 'games')
    manager = solo.TurtleSoupGameManager()
    monkeypatch.setattr(manager, 'active_games', {})
    game = solo.SoloTurtleSoupGame(123, 7, '99', mode=mode)
    game._started = True
    game.puzzle = Puzzle(id='doorbell', title='幽灵的门铃', surface='每晚门铃响，门外没人。',
                         bottom='门铃按钮内部短路，夜间冷凝触发门铃。')
    game.records = [{'user_id': 7, 'question': '门铃故障了？', 'answer': '是'}, {'hint': '留意门铃本身。'}]
    original_records = [dict(item) for item in game.records]
    manager.active_games[123] = game
    async def send(_message):
        pass
    monkeypatch.setattr(game, 'send', send)
    if ended:
        asyncio.run(game.finish_game('游戏结束。'))
        manager.end_game(123)
    else:
        game.save_state()

    class RequestAssistant(Assistant, AIAssistantApiRuntimeMixin):
        async def _get_response(self, context):
            self.request_messages = self._build_request_messages()
            return '测试回复'

    assistant = RequestAssistant(Bot())
    prior_task = {'message_id': 60, 'response_id': 61, 'user_id': 7,
                  'reply': '不是故障，是有人在按门铃。', 'tools': []}
    public = solo.chat_game_state(123, 99)
    asyncio.run(assistant.reply(event(70, '雪豹，你刚刚不是说是故障了吗', user=8),
                               {'_conversation_records': [], '_conversation_tasks': [prior_task],
                                '_turtle_soup': public}))
    instruction = next(item['content'] for item in assistant.request_messages if '海龟汤权威状态' in item['content'])
    state = json.loads(instruction.split('\n', 1)[1])
    if ended:
        assert '本局已经结束' in instruction
    else:
        assert ('本局你是陪玩玩家雪豹' if mode == 'companion' else '本局你就是主持人雪豹') in instruction
    assert '推翻' in instruction and '自由聊天' in instruction
    assert state['source'] == 'turtle_soup_host'
    assert all(item['source'] == 'turtle_soup_host' for item in state['records'])
    assert state['records'][0]['answer'] == '是'
    background = next(item['content'] for item in assistant.request_messages if '[有来源的群聊背景' in item['content'])
    task = json.loads(background.split('\n', 1)[1])['related_tasks'][0]
    assert task['reply_source'] == 'assistant_chat'
    assert prior_task.get('reply_source') is None
    assert game.records == original_records
    if ended:
        assert state['status'] == 'ended' and state['published_bottom'] == game.puzzle.bottom
    else:
        assert state['status'] == 'running'
        if mode == 'companion':
            assert game.puzzle.bottom not in json.dumps(assistant.request_messages, ensure_ascii=False)
        else:
            assert state['host_bottom'] == game.puzzle.bottom


def test_evicted_image_is_found_through_platform_history_not_local_cache(monkeypatch):
    from src.services._ai import context_retrieval
    from src.services._ai.context_retrieval import find_messages_tool, inspect_message_media_tool
    state = ConversationState(MemoryDB(), 99, group_id=123)
    state.observe(event(10, message=image('https://example.test/mine.png')))
    question_event = event(11, '雪豹，我刚刚发的图是什么')
    state.observe(question_event)
    for mid in range(12, 60):
        state.observe(event(mid, '后续群聊', user=8))
    assert not any(item['message_id'] == 10 for item in state.recent)
    row10 = stored(10, image('https://example.test/mine.png'), user=7)
    row10["message_seq"] = 10

    class HistoryBot(Bot):
        async def call_api(self, name, **kwargs):
            assert name == "get_group_msg_history"
            return {"messages": [row10]}

    bot = HistoryBot({10: row10})
    monkeypatch.setattr(context_retrieval, "_tool_state", AsyncMock(return_value=(state, None)))
    context = {"group_id": 123, "self_id": 99, "message_id": 11, "user_id": 7,
               "event": question_event, "bot": bot}
    found = asyncio.run(find_messages_tool({"media_type": "image", "limit": 5}, context))
    assert found["success"] is True
    assert [item["message_id"] for item in found["data"]["messages"]] == [10]
    assert "mine.png" not in str(found)
    vision = SimpleNamespace(_describe_image_api=AsyncMock(return_value="图里是雪。"))
    context["service_manager"] = SimpleNamespace(get_service=AsyncMock(return_value=vision))
    inspected = asyncio.run(inspect_message_media_tool({"message_id": 10}, context))
    assert inspected["success"] and inspected["message"] == "图里是雪。"
    assert bot.reads == [10]


def test_tool_config_can_be_serialized_without_raw_adapter_reply_objects():
    bot = Bot({10: stored(10, image('https://example.test/old.png'))})
    assistant = Assistant(bot)
    question = event(65, message=MessageSegment.reply(10) + Message('雪豹，这张图是什么？'))
    asyncio.run(assistant.reply(question, {'_conversation_records': []}))
    json.dumps(assistant.context['service_config'])
    assert '_reply_reference' not in assistant.context['service_config']
    assert assistant.context['reply_message_obj']

@pytest.mark.parametrize("bad", ["group", "wrong_id", "missing_history", ""])
def test_score_detail_media_is_opened_only_through_unified_retrieval(bad):
    from src.services._ai.context_retrieval import find_messages, inspect_message_media_tool
    state = ConversationState(MemoryDB(), 99, group_id=123)
    state.observe(event(101, "左下角缺小节线吗", user=8))
    state.observe(event(102, message=image("https://example.test/expired.png"), user=8))
    state.clear_media(102)
    sticker = image("https://example.test/sticker.png")
    sticker[0].data["subType"] = "1"
    state.observe(event(105, message=sticker, user=10))
    state.clear_media(105)
    question = event(103, "雪豹，你看看是不是少了一个小节线", user=7)
    current = state.observe(question)
    found = find_messages(state, current, media_type="image", sender_id=8)
    assert [item["message_id"] for item in found] == [102]
    assert found[0]["attachments"] == [{"type": "image", "count": 1, "handle": "msg:102:image"}]
    original = stored(999 if bad == "wrong_id" else 102, image("https://example.test/score.png"),
                      user=8, group_id=124 if bad == "group" else 123)
    bot = Bot()
    async def get_msg(*, message_id):
        bot.reads.append(message_id)
        raise RuntimeError("expired direct read")
    bot.get_msg = get_msg
    async def call_api(name, **kwargs):
        assert name == "get_group_msg_history" and kwargs["group_id"] == 123
        return {"messages": [] if bad == "missing_history" else [original]}
    bot.call_api = call_api
    vision = SimpleNamespace(_describe_image_api=AsyncMock(return_value="谱子左下角缺小节线。"))
    manager = SimpleNamespace(get_service=AsyncMock(return_value=vision))
    result = asyncio.run(inspect_message_media_tool(
        {"message_id": 102},
        {"group_id": 123, "self_id": 99, "event": question, "bot": bot, "service_manager": manager},
    ))
    assert bot.reads == [102]
    if bad:
        assert result["success"] is False and "谱子" not in result["message"]
        vision._describe_image_api.assert_not_awaited()
        return
    assert result["success"] and result["message"] == "谱子左下角缺小节线。"
    vision._describe_image_api.assert_awaited_once_with("https://example.test/score.png", None)


def test_model_request_contains_unified_turns_and_manifest_without_preloaded_media(tmp_path, monkeypatch):
    from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
    from src.services._ai.context_retrieval import build_retrieval_manifest
    from src.services._memory import runtime as memory_runtime
    from src.services._memory.sqlite_store import SQLiteLangGraphStore
    database = memory_runtime.MemoryDatabase(tmp_path / "memory.db")
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    monkeypatch.setattr(memory_runtime, "_memory_db", database)
    monkeypatch.setattr(memory_runtime, "_memory_store", store)
    try:
        class RequestAssistant(Assistant, AIAssistantApiRuntimeMixin):
            server_type = "group"

            async def _get_response(self, context):
                self.request_messages = self._build_request_messages()
                self.request_context = context
                return "收到"

        clock = [102.0]
        state = ConversationState(MemoryDB(), 99, clock=lambda: clock[0], group_id=123)
        clock[0] = 99.0
        state.observe(event(10, message=image("https://example.test/secret.png"), user=8))
        state.clear_media(10)
        clock[0] = 100.0
        state.observe(event(11, "雪豹你看上面那张图", user=7))
        clock[0] = 101.0
        assistant_reply = {"message_id": 21, "reply_to_message_id": 11, "reply_to_user_id": 7,
                           "time": 100.5, "reply": "我不确定，先查一下。", "reply_source": "assistant_chat"}
        clock[0] = 102.0
        question = event(12, "雪豹，你刚刚说的不对", user=8)
        current = state.observe(question)
        assistant = RequestAssistant(Bot({12: stored(12, Message("雪豹，你刚刚说的不对"), user=8)}))
        assistant._conversation_state = state
        async def no_wait(_group_id):
            return None
        state.wait_ordinary_send_gap = no_wait
        manifest = build_retrieval_manifest(state, current)
        settings = dict(config(state, current), _retrieval_manifest=manifest,
                        _assistant_replies=[assistant_reply], _ordinary_chat=True,
                        _quote_message_id=12, _current_conversation_record=current)
        result = asyncio.run(assistant.reply(question, settings))
        assert result["delivered"], result
        background = next(item["content"] for item in assistant.request_messages
                          if "[有来源的群聊背景" in str(item.get("content", "")))
        data = json.loads(background.split("\n", 1)[1])
        turns = data["recent_turns"]
        assert any(item["role"] == "assistant" and item["text"] == "我不确定，先查一下。" for item in turns)
        media = data["retrieval_manifest"]["recent_media"]
        assert media and media[0]["handle"] == "msg:10:image" and media[0]["loaded"] is False
        assert "secret.png" not in background and "一只猫" not in background
        assert assistant.request_context["image_registry"] == {}
        assert "_retrieval_manifest" in assistant.request_context["service_config"]
    finally:
        database.close()
        store.close()


@pytest.mark.parametrize(
    ("tool_result", "expected"),
    [
        (
            {
                "success": False,
                "pending": True,
                "answered": True,
                "delivered": True,
                "delivery": [
                    {"message_id": 1, "has_text": True, "progress": False, "media": []},
                ],
            },
            (False, False, True, False),
        ),
        (
            {
                "success": True,
                "delivered": True,
                "delivery": [
                    {"message_id": 2, "has_text": False, "progress": False, "media": ["image"]},
                ],
            },
            (False, False, False, False),
        ),
        (
            {
                "success": True,
                "delivered": True,
                "delivery": [
                    {"message_id": 3, "has_text": True, "progress": True, "media": []},
                ],
            },
            (False, False, False, False),
        ),
        (
            {
                "success": True,
                "partial": True,
                "answered": True,
                "delivered": True,
                "delivery": [
                    {"message_id": 4, "has_text": True, "progress": False, "media": []},
                ],
            },
            (False, False, False, True),
        ),
        (
            {
                "success": True,
                "answered": True,
                "delivered": True,
                "delivery": [
                    {"message_id": 5, "has_text": True, "progress": False, "media": []},
                ],
            },
            (True, True, False, False),
        ),
    ],
)
def test_group_reply_does_not_overclaim_incomplete_tool_delivery(
    monkeypatch,
    tool_result,
    expected,
):
    from src.services._memory import runtime as memory_runtime

    summary_calls = []

    async def capture_summary(**kwargs):
        summary_calls.append(kwargs)

    monkeypatch.setattr(memory_runtime, "maybe_update_summary", capture_summary)
    monkeypatch.setattr(memory_runtime, "inject_memory_messages", lambda *args, **kwargs: None)
    monkeypatch.setattr(memory_runtime, "record_participation", lambda *args, **kwargs: None)
    assistant = Assistant(Bot())

    async def response(context):
        context["_task_tool_results"] = [{"name": "probe", "result": tool_result}]
        return ""

    assistant._get_response = response
    result = asyncio.run(assistant.reply(event(20, "雪豹，办一下"), {
        "_conversation_records": [],
        "_resolved_task": {"source": 10, "request": "延续原任务"},
        "_memory_continuity": True,
        "_memory_background_insufficient": False,
    }))
    assert (
        result["answered_directly"],
        result["delivery_complete"],
        result["pending"],
        result["partial"],
    ) == expected
    assert summary_calls[-1]["continuity"] is True
    assert summary_calls[-1]["background_insufficient"] is False
