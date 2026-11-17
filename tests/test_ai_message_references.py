import asyncio
from collections import defaultdict
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai import conversation_runtime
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
            '_conversation_records': state.snapshot(current),
            '_reference_records': [dict(item) for item in state.recent if item['order'] <= current['order']]}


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


def test_own_latest_image_is_pinned_even_when_background_selection_omits_it():
    bot = Bot({10: stored(10, image('https://example.test/mine.png'), user=7)})
    assistant = Assistant(bot)
    state = ConversationState(MemoryDB(), 99)
    state.observe(event(10, message=image('https://example.test/mine.png')))
    for mid in range(11, 20):
        state.observe(event(mid, '我的普通聊天', user=7))
    state.observe(event(20, message=image('https://example.test/someone-else.png'), user=8))
    question = event(21, '雪豹，我刚刚发的图是什么？')
    current = state.observe(question)
    initial = config(state, current)
    assert not any(item['message_id'] == 10 for item in initial['_conversation_records'])
    result = asyncio.run(assistant.reply(question, initial))
    assert result['delivered']
    background = json.loads(assistant.msg_list[1]['content'].split('\n', 1)[1])
    original = next(item for item in background['recent_messages'] if item['message_id'] == 10)
    assert original['image_ids'] and original['media_refs']
    assert assistant._image_registry[original['image_ids'][0]] == 'https://example.test/mine.png'
    assert assistant.analysed == ['https://example.test/mine.png']
    assert list(assistant.context['image_registry'].values()) == ['https://example.test/mine.png']
    assert bot.sent[-1]['message'][0].data['id'] == '10'
    assert '_reference_target_id' not in initial
    assert not any('image_ids' in item for item in state.recent)


def test_two_own_images_select_latest_when_user_says_just_sent():
    state = ConversationState(MemoryDB(), 99)
    state.observe(event(10, message=image('https://example.test/first.png')))
    state.observe(event(11, message=image('https://example.test/latest.png')))
    question = event(12, '雪豹，我刚刚发的图片是什么？')
    current = state.observe(question)
    bot = Bot({11: stored(11, image('https://example.test/latest.png'), user=7)})
    assistant = Assistant(bot)
    assert asyncio.run(assistant.reply(question, config(state, current)))['delivered']
    assert bot.sent[-1]['message'][0].data['id'] == '11'


@pytest.mark.parametrize('owner', ['mention', 'name'])
def test_another_senders_image_is_selected_by_identity(owner):
    state = ConversationState(MemoryDB(), 99)
    state.observe(event(10, message=image('https://example.test/member8.png'), user=8))
    state.observe(event(11, message=image('https://example.test/member9.png'), user=9))
    message = MessageSegment.at(8) + Message('雪豹，他刚刚发的图是什么？') if owner == 'mention' else Message('雪豹，群友8刚刚发的图是什么？')
    question = event(12, message=message)
    current = state.observe(question)
    bot = Bot({10: stored(10, image('https://example.test/member8.png'))})
    assistant = Assistant(bot)
    assert asyncio.run(assistant.reply(question, config(state, current)))['delivered']
    assert assistant.analysed == ['https://example.test/member8.png']
    assert bot.sent[-1]['message'][0].data['id'] == '10'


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
def test_ambiguous_images_ask_for_quote_without_model_or_vision_call(question_text):
    state = ConversationState(MemoryDB(), 99)
    state.observe(event(10, message=image('https://example.test/first.png')))
    state.observe(event(11, message=image('https://example.test/second.png')))
    question = event(12, question_text)
    current = state.observe(question)
    assistant = Assistant(Bot())
    result = asyncio.run(assistant.reply(question, config(state, current)))
    assert result['delivered'] and '有多张图片' in result['text']
    assert assistant.calls == 0


def test_unavailable_implicit_image_does_not_claim_to_see_it():
    assistant = Assistant(Bot())
    result = asyncio.run(assistant.reply(event(12, '雪豹，我刚刚发的图是什么？'), {'_conversation_records': []}))
    assert '没找到你指的图片' in result['text'] and assistant.calls == 0


def test_help_me_look_at_his_picture_is_not_mistaken_for_my_picture():
    state = ConversationState(MemoryDB(), 99)
    state.observe(event(10, message=image('https://example.test/mine.png')))
    state.observe(event(11, message=image('https://example.test/his.png'), user=8))
    question = event(12, '雪豹，帮我看看他刚刚发的图是什么')
    current = state.observe(question)
    assistant = Assistant(Bot())
    result = asyncio.run(assistant.reply(question, config(state, current)))
    assert assistant.calls == 0 and '请引用' in result['text']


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
    assert json.loads(instruction.split('\n', 1)[1]) == catalog
    assert '没有可用工具' in instruction and '不要声称已经执行' in instruction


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


def test_queued_request_keeps_its_image_source_after_later_messages_evict_it(monkeypatch):
    async def addressed(*_args):
        return True
    monkeypatch.setattr(conversation_runtime, '_addressed_to_bot', addressed)
    state = ConversationState(MemoryDB(), 99)
    state.observe(event(10, message=image('https://example.test/mine.png')))
    bot = Bot({10: stored(10, image('https://example.test/mine.png'), user=7)})
    assistant = Assistant(bot)
    assistant.black_list, assistant.nickname = [], None
    assistant.character = SimpleNamespace(name='雪豹')
    assistant._bind_runtime_bot = lambda bot: None
    service = SimpleNamespace(enabled=True, group=SimpleNamespace(db=state.db, group_id=123),
                              participation_mode='natural', get_ai_assistant=lambda e: assistant,
                              voice_enable=False, music_enable=False, tools_enable=True, thinking_enable=False,
                              rate_limit_enable=False, rate_limit_per_hour=100, _get_trigger_character_name=lambda *a: None)
    monkeypatch.setattr(conversation_runtime, '_is_other_bot', lambda e: False)
    monkeypatch.setattr(conversation_runtime, '_is_command', lambda *a: False)
    monkeypatch.setattr(conversation_runtime, 'get_conversation_state', lambda *a: state)
    async def exercise():
        async with state.lock:
            pending = asyncio.create_task(conversation_runtime.handle_group_message(service, event(11, '雪豹，我刚刚发的图是什么')))
            await asyncio.sleep(0)
            assert 11 in state.seen
            for mid in range(12, 60):
                state.observe(event(mid, '后续群聊', user=8))
            assert not any(item['message_id'] == 10 for item in state.recent)
        await pending
    asyncio.run(exercise())
    assert assistant.analysed == ['https://example.test/mine.png']
    assert bot.sent[-1]['message'][0].data['id'] == '10'


def test_tool_config_can_be_serialized_without_raw_adapter_reply_objects():
    bot = Bot({10: stored(10, image('https://example.test/old.png'))})
    assistant = Assistant(bot)
    question = event(65, message=MessageSegment.reply(10) + Message('雪豹，这张图是什么？'))
    asyncio.run(assistant.reply(question, {'_conversation_records': []}))
    json.dumps(assistant.context['service_config'])
    assert '_reply_reference' not in assistant.context['service_config']
    assert assistant.context['reply_message_obj']
