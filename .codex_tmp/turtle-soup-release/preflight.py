import asyncio
import json
from types import SimpleNamespace

import bot
import nonebot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.services._ai.tool_runtime import AIAssistantToolRuntimeMixin
from src.services._ai.conversation_runtime import _explicit, _judge_and_reply
from src.services._ai.conversation_state import ConversationState
from src.services.sp import TurtleSoupService
from src.services.multincm import MultiNCMService
from src.support.ai import config, get_llm_models_to_try, get_llm_upstream_context
from src.support.core import ServiceBridge, Services, tool_registry
from src.support.db import GroupDatabase
from src.vendors.nonebot_plugin_sp.game import TurtleSoupGameManager
from src.vendors.nonebot_plugin_sp.question_bank import load_puzzles, Puzzle
from src.vendors.nonebot_plugin_sp.ai_host import prepare_chinese


def event(mid, text, user=7):
    return GroupMessageEvent(time=0, self_id=99, post_type='message', message_type='group',
                             sub_type='normal', user_id=user, group_id=123, message_id=mid,
                             message=Message(text), raw_message=text, font=0,
                             sender={'user_id': user, 'nickname': '隔离测试', 'role': 'member'})


class Transport:
    self_id = '99'

    def __init__(self):
        self.sent = []

    async def send_group_msg(self, **kwargs):
        self.sent.append(kwargs['message'])
        return {'message_id': 1000+len(self.sent)}


class Probe(AIAssistantDialogRuntimeMixin, AIAssistantApiRuntimeMixin, AIAssistantToolRuntimeMixin):
    model = config.model
    temperature = 0
    tools_enable = True
    tarot_enable = True
    memes_enable = True
    thinking_enable = False

    def __init__(self, text):
        self.msg_list = [{'role': 'system', 'content': '你是雪豹。用户要求使用已有功能时必须调用对应工具。不要假装已执行，也不要把题库游戏编造成普通聊天。'},
                         {'role': 'user', 'content': text}]

    def _get_client_for_model(self, model):
        return get_llm_upstream_context(model).client

    async def send_text(self, text):
        raise AssertionError('Unexpected runtime failure')


async def main():
    models = get_llm_models_to_try()
    assert models and all(model.startswith('deepseek-') and '/' not in model for model in models)
    for model in models:
        upstream = get_llm_upstream_context(model)
        assert upstream.base_url == 'https://api.deepseek.com/v1'
        upstream.client.close()
    print('OFFICIAL_DEEPSEEK_LLM_ONLY_OK', models, flush=True)
    puzzles = load_puzzles()
    assert len(puzzles) == 1232
    print('BUNDLED_1232_PUZZLES_OK', flush=True)
    transport = Transport()
    original_get_bot = nonebot.get_bot
    nonebot.get_bot = lambda *_args, **_kwargs: transport
    manager = TurtleSoupGameManager()
    service = TurtleSoupService.__new__(TurtleSoupService)
    service._config = {'enabled': True}

    async def get_service(*_args, **_kwargs):
        return service

    bridge = ServiceBridge()
    bridge.set_service_manager(SimpleNamespace(get_service=get_service))
    bridge._scan_service_class(TurtleSoupService, Services.TurtleSoup)
    context = {'group_id': 123, 'user_id': 7, 'self_id': 99, 'message': '我要玩海龟汤', 'message_id': 1}
    schemas = Probe('我要玩海龟汤')._get_openai_tools_schema(exclude_categories=[], tools_enable=True, context={})
    assert 'start_turtle_soup' in {item['function']['name'] for item in schemas}
    try:
        probe = Probe('我要玩海龟汤')
        result = await probe.call_api(context=context)
        assert any(row.get('role') == 'tool' and json.loads(row['content']).get('success') for row in probe.msg_list)
        assert manager.is_game_active(123), 'Real DeepSeek did not start the game'
        print('REAL_DEEPSEEK_NATURAL_REQUEST_EXECUTED_START_TOOL_OK', flush=True)
        game = manager.active_games[123]
        for _ in range(300):
            if transport.sent:
                break
            await asyncio.sleep(0.1)
        assert transport.sent and game.puzzle.surface in str(transport.sent[0])
        assert game.puzzle.bottom not in str(transport.sent[0])
        print('REAL_STARTUP_SENT_SURFACE_WITHOUT_BOTTOM_OK', flush=True)
        await game.handle_message(event(2, '故事里有人死亡吗？', user=8))
        assert game.records and game.records[-1]['answer'] in {'是','不是','不重要','是也不是'}
        assert game.game_is_running
        await game.handle_message(event(3, '/提示', user=8))
        assert 'hint' in game.records[-1]
        print('REAL_DEEPSEEK_VERDICT_AND_HINT_OK', flush=True)
        await game.handle_message(event(4, '结束吧', user=8))
        assert game.game_is_running
        await game.handle_message(event(5, '结束吧'))
        await game.task
        assert not manager.is_game_active(123)
        assert game.puzzle.bottom in str(transport.sent[-1]) and game.puzzle.surface not in str(transport.sent[-1])
        print('OWNER_END_REVEAL_AND_CLEANUP_OK', flush=True)

        english = Puzzle('live-english','The door','A man opens a locked door without a key.',
                         'He is a locksmith and uses his tools.',('Think about his job.',),'en')
        translated = await prepare_chinese(english)
        assert translated.language == 'zh' and translated.surface != english.surface and translated.bottom != english.bottom
        print('REAL_DEEPSEEK_ENGLISH_PUZZLE_TRANSLATED_OK', flush=True)

        db = GroupDatabase(group_id=124)
        state = ConversationState(db,99)
        assistant = SimpleNamespace(character=SimpleNamespace(name='雪豹'), nickname=None,
                                    model=config.model, temperature=0,
                                    _get_client_for_model=lambda model:get_llm_upstream_context(model).client)
        followups = []

        async def quoted(text, message_id):
            followups.append((message_id,text))
            return {'message_id':2001}

        assistant.send_quoted_text = quoted
        assert _explicit(event(10,'生成一张我在南大的图片，雪豹'),assistant,state)
        assert _explicit(event(11,'帮我看看，雪豹，这句话是什么意思'),assistant,state)
        assert _explicit(event(12,'雪豹给我抽张牌'),assistant,state)
        state.summon(7,10)
        state.observe(event(10,'生成一张我在南大的图片，雪豹'))
        record = state.observe(event(13,'看来倒装句还是不行'))
        assert state.window_candidate(record)
        await _judge_and_reply(assistant,state,record,'window')
        db.conn.close()
        print('SUFFIX_NAME_DETECTION_AND_REAL_WINDOW_JUDGE_OK',flush=True)

        # 实际搜索和卡片构造，仅截获发送，不向任何真实群发消息。
        music = MultiNCMService.__new__(MultiNCMService)
        music._config = {'enabled':True}
        cards = []

        async def capture(message):
            cards.append(message)
            return {'message_id':3001}

        music.group = SimpleNamespace(send_msg=capture)
        await music._ensure_runtime()
        from src.vendors.nonebot_plugin_multincm.data_source.song import SongSearcher, Song
        page = await SongSearcher('slay Funk').get_page(1)
        assert page
        if isinstance(page,Song):
            song = page
        else:
            raw = list(page.content)[0]
            song = await Song.from_id(raw.id)
        info = await song.get_info()
        await music._send_song_card_message(info)
        assert any(segment.type=='music' for message in cards for segment in message)
        print('REAL_SONG_SEARCH_AND_NATIVE_MUSIC_CARD_CONSTRUCTION_OK',flush=True)
    finally:
        for game in list(manager.active_games.values()):
            game.task.cancel()
            await asyncio.gather(game.task,return_exceptions=True)
        nonebot.get_bot = original_get_bot
    print('TURTLE_SOUP_PREFLIGHT_PASSED',flush=True)


asyncio.run(main())
