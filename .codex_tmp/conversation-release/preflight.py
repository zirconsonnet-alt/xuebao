import asyncio
import json
import re
from types import SimpleNamespace

import bot
import src.app as app
from nonebot.adapters.onebot.v11 import Message
from src.services import registry, menu_navigation as menu, settings_navigation as settings
from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.services._ai.tool_runtime import AIAssistantToolRuntimeMixin
from src.support.ai import config, get_llm_upstream_context
from src.support.core import Services, tool_registry
from src.support.db import GroupDatabase
from src.support.group import NoneBotGroupGateway, Group
from src.services._vision.commands import VisionCommandMixin
from src.services._vision.tools import VisionToolMixin


class Probe(AIAssistantDialogRuntimeMixin, AIAssistantApiRuntimeMixin, AIAssistantToolRuntimeMixin):
    tools_enable = True
    def __init__(self):
        self.msg_list = [{'role': 'system', 'content': '你是雪豹，中文简短回复。'}, {'role': 'user', 'content': '帮我画一只猫。'}]
    async def send_text(self, message):
        raise AssertionError('不得直接发送工具报错')


def event(text='/群服务', mid=1):
    return SimpleNamespace(self_id=346241182, group_id=1034063784, user_id=3408543754, message_id=mid, sender=SimpleNamespace(role='admin'), get_message=lambda: Message(text))


async def live_conversation(manager, group):
    import time
    from nonebot.adapters.onebot.v11 import GroupMessageEvent
    from src.services._ai.conversation_state import get_conversation_state, ConversationState
    from src.services._ai.model_requests import ModelRun, model_run

    service = await manager.get_service(1034063784, Services.AI, self_id=346241182)
    service.enabled = True
    service.voice_enable = False
    service.tools_enable = False
    service.rate_limit_enable = False
    assert service.participation_mode == 'natural'
    assistant = service.get_ai_assistant(event())
    emitted = []
    class FakeBot:
        self_id = '346241182'
        async def get_group_member_info(self, **kwargs):
            return {'user_id': kwargs['user_id'], 'nickname': '隔离群友', 'role': 'admin'}
        async def get_msg(self, **kwargs):
            return {'message_id': kwargs['message_id'], 'group_id': 1034063784, 'sender': {'user_id': 3408543754}}
        async def send_group_msg(self, **kwargs):
            emitted.append(kwargs['message'])
            return {'message_id': 10000 + len(emitted)}
    fake_bot = FakeBot()
    assistant._bind_runtime_bot(fake_bot)
    async def text_send(message, *args, **kwargs):
        emitted.append(str(message))
        return {'message_id': 10000 + len(emitted)}
    assistant.send_text = text_send
    def incoming(mid, text):
        return GroupMessageEvent(time=int(time.time()), self_id=346241182, post_type='message', sub_type='normal', message_type='group', group_id=1034063784, user_id=3408543754, message_id=mid, message=Message(text), original_message=Message(text), raw_message=text, font=0, sender={'user_id': 3408543754, 'nickname': '隔离群友', 'role': 'admin'})
    await service.handle_ai_message(incoming(700, '雪豹，晚上好'), bot=fake_bot)
    assert emitted and isinstance(emitted[-1], str) and len(emitted[-1]) <= 150
    state = get_conversation_state(group, 346241182)
    value = group.db.get_service_state_entry('ai', 'model_usage', f'346241182:{state.day()}:normal')
    assert value['requests'] == 1 and value['prompt_tokens'] > 0
    print('PREFLIGHT_REAL_BRIEF_CHAT_AND_USAGE_OK', len(emitted[-1]), value['requests'], flush=True)
    before = len(emitted)
    await service.handle_ai_message(incoming(700, '雪豹，晚上好'), bot=fake_bot)
    assert len(emitted) == before
    # 真实自由插话只有一次纯 JSON 判断；QQ 发送完全由 FakeBot 截获。
    state.window = None
    state.free.update(messages=30, last_check=state.clock() - 1801)
    await service.handle_ai_message(incoming(701, '莫扎特其实写了贝多芬第九交响曲，我刚听说。'), bot=fake_bot)
    usage = group.db.get_service_state_entry('ai', 'model_usage', f'346241182:{state.day()}:interject')
    assert usage['requests'] == 1 and state.free['attempts'] == 1
    if len(emitted) > before:
        assert emitted[-1][0].type == 'reply' and emitted[-1][0].data['id'] == '701'
    restored = ConversationState(group.db, 346241182)
    assert restored.window is None and restored.recent and restored.tasks
    print('PREFLIGHT_REAL_INTERJECTION_JSON_NATIVE_QUOTE_AND_RESTART_OK', 'sent' if len(emitted) > before else 'silent', usage['prompt_tokens'], flush=True)

    # 灵活问功能：关闭其他工具仍能由真实模型调用菜单，首屏交付后无补发文字。
    menu_sent = []
    async def group_send(value):
        menu_sent.append(value)
        return {'message_id': 20000 + len(menu_sent)}
    async def group_member(uid): return {'role': 'member'}
    async def group_delete(mid): pass
    group.send_msg, group.get_group_member_info, group.delete_msg = group_send, group_member, group_delete
    async def timeout(*args, **kwargs): return None
    menu.wait_menu_event = timeout
    probe = Probe()
    probe.tools_enable = False
    probe.model, probe.temperature = 'deepseek-flash', 0.7
    probe.tarot_enable = probe.memes_enable = probe.thinking_enable = False
    probe._get_client_for_model = assistant._get_client_for_model
    probe.msg_list = [{'role': 'system', 'content': '你是雪豹。用户要了解能做什么时必须调用 show_feature_menu，不要自行描述功能。'}, {'role': 'user', 'content': '我还不熟悉你能帮大家做的事情，请把真正的功能菜单给我看看。'}]
    span = ModelRun(state, 'normal', '展示功能菜单')
    with model_run(span):
        reply = await probe.call_api({'group_id': 1034063784, 'user_id': 3408543754, 'self_id': 346241182, 'event': incoming(702, '展示功能菜单'), 'service_manager': manager, 'service_config': {'tools_enable': False}})
    assert reply == '' and len(menu_sent) == 1 and '功能菜单' in str(menu_sent[0])
    assert span.requests == 1
    print('PREFLIGHT_REAL_FLEXIBLE_MENU_WITH_TOOLS_OFF_NO_DUPLICATE_OK', flush=True)


async def main():
    assert VisionCommandMixin._GENERATE_IMAGE_POINTS_COST == 1
    assert VisionToolMixin.generate_image_core.__ai_tool__['points_cost'] == 1
    image_tool = tool_registry.get_tool('generate_image')
    assert image_tool and image_tool.points_cost == 1
    schemas = Probe()._get_openai_tools_schema(exclude_categories=[], tools_enable=True, context={})
    assert len(schemas) == 63
    assert all(re.fullmatch(r'[a-zA-Z0-9_-]+', item['function']['name']) for item in schemas)
    print('PREFLIGHT_PRICE_AND_63_SCHEMAS_OK', flush=True)
    client = get_llm_upstream_context(config.model).client
    assert config.model == 'deepseek-flash'
    assert str(client.base_url).startswith('https://api.deepseek.com')
    real_create = client.chat.completions.create
    request_count = 0
    def create(**kwargs):
        nonlocal request_count
        request_count += 1
        return real_create(**kwargs)
    client.chat.completions.create = create
    db = GroupDatabase(group_id=1034063784)
    uid = 3408543754
    db.insert_ledger(user_id=uid, currency='points', delta=3, reason='isolated preflight', idempotency_key='seed')
    executed = []
    async def fail(arguments, context):
        executed.append(context.get('_tool_call_id'))
        return {'success': False, 'message': 'HTTP 500 internal upstream failure (request_id: isolated-test)'}
    original_image_handler = image_tool.handler
    image_tool.handler = fail
    for backend in ('internal', 'langgraph'):
        probe = Probe()
        first = client.chat.completions.create(model=config.model, messages=probe._build_request_messages(), tools=schemas, tool_choice={'type': 'function', 'function': {'name': 'generate_image'}}, extra_body={'thinking': {'type': 'disabled'}}).choices[0].message
        assert first.tool_calls and len(first.tool_calls) == 1
        context = {'group_id': db.group_id, 'user_id': uid, 'message_id': 100, 'group_db': db, 'service_config': {'tool_orchestrator': backend}}
        reply = await probe._run_tool_loop(first_message=first, context=context, model=config.model, client=client, temperature=0.7, exclude_categories=[], tools_enable=True, thinking_enable=False)
        assert reply and '退' in reply and '积分' in reply, reply
        assert all(text not in reply for text in ('❌', 'generate_image', 'request_id', 'HTTP 500', 'Error code:')), reply
        assert db.get_balance(user_id=uid, currency='points') == 3
        row = db.conn.execute("SELECT delta FROM points_ledger WHERE ref_type='points_refund' ORDER BY ledger_id DESC LIMIT 1").fetchone()
        assert row[0] == 1
        duplicate = await tool_registry.execute_tool('generate_image', {'prompt': 'cat'}, {**context, '_tool_call_id': first.tool_calls[0].id})
        assert not duplicate['success'] and '重新' in duplicate['message']
        print('PREFLIGHT_REAL_DEEPSEEK_FAILURE_AND_REFUND_OK', backend, reply, flush=True)
    assert len(executed) == 2
    async def success(*args): return {'success': True, 'message': 'isolated delivery success'}
    image_tool.handler = success
    result = await tool_registry.execute_tool('generate_image', {'prompt': 'cat'}, {'group_id': db.group_id, 'user_id': uid, 'group_db': db, 'message_id': 999})
    assert result['success'] and db.get_balance(user_id=uid, currency='points') == 2
    print('PREFLIGHT_SUCCESS_CHARGES_EXACTLY_ONE_OK', flush=True)
    image_tool.handler = original_image_handler
    db.conn.close()

    # 走真实网关函数，模拟 QQ 传输；确保 send_msg 回传消息 ID，撤回使用关键字参数。
    class Bot:
        async def send_group_msg(self, **kwargs): return {'message_id': 54321}
        async def delete_msg(self, **kwargs): assert kwargs == {'message_id': 54321}
    gateway = NoneBotGroupGateway()
    gateway._bot = lambda: Bot()
    gateway._bridge_ai_output = lambda *args: None
    receipt = await gateway.send_msg(123, 'menu')
    assert receipt == {'message_id': 54321}
    await gateway.delete_msg(54321)
    holder = SimpleNamespace(gateway=gateway, group_id=123)
    assert await Group.send_msg(holder, 'menu') == receipt
    print('PREFLIGHT_ACTUAL_GATEWAY_RECEIPT_AND_DELETE_OK', flush=True)

    actual_manager = registry.service_manager
    real_group = actual_manager.get_group(1034063784, self_id=346241182)
    for stype in (Services.Multincm, Services.Emojimix, Services.Tarot):
        real_group.db.upsert_service_config(stype.value, {'enabled': True})
    for role in ('member', 'admin', 'owner'):
        sent, deleted = {}, []
        async def send(value):
            mid = 100 + len(sent); sent[mid] = value
            return {'message_id': mid}
        async def delete(mid): deleted.append(mid)
        async def member(uid):
            assert uid == 346241182
            return {'role': role}
        group = SimpleNamespace(db=real_group.db, send_msg=send, delete_msg=delete, get_group_member_info=member)
        class Manager:
            _service_classes = actual_manager._service_classes
            get_all_service_types = actual_manager.get_all_service_types
            def get_group(self, *args, **kwargs): return group
        manager = Manager()
        app.service_manager = manager
        choices = iter([event('4', 2), event('0', 3), event('0', 4)])
        async def wait(*args, **kwargs): return next(choices, None)
        menu.wait_menu_event = wait
        await app.handle_menu(object(), event(), Message())
        assert len(sent) == 3 and all(mid in deleted for mid in sent)
        assert set(deleted) == ({100, 101, 102} if role == 'member' else {1, 2, 3, 4, 100, 101, 102})
        print('PREFLIGHT_REAL_MENU_CLEANUP_OK', role, flush=True)
    sent.clear(); deleted.clear()
    choices = iter([event('3', 2), event('4', 3), event('1', 4), event('0', 5), event('0', 6), event('0', 7)])
    settings.wait_menu_event = wait
    await app.handle_settings(object(), event('/设置'), Message())
    assert sent[106] == '⚙️ 设置已保存\n已切换为文字。'
    assert 106 not in deleted and all(mid in deleted for mid in (100, 101, 102, 103, 104, 105))
    print('PREFLIGHT_SETTINGS_FINAL_RESULT_KEPT_OK', flush=True)
    app.service_manager = actual_manager
    await live_conversation(actual_manager, real_group)
    await background_jobs_and_game_menus(actual_manager, real_group)
    print('PREFLIGHT_PASSED', 'explicit_tool_preflight_requests', request_count, flush=True)


async def background_jobs_and_game_menus(manager, group):
    from pathlib import Path
    from PIL import Image
    from src.services._vision import image_jobs as jobs
    from src.services._ai.conversation_state import get_conversation_state
    from src.services.sp import _TurtleSoupCommandHandler
    from src.services.werewolf import _WerewolfCommandHandler
    from src.services.math_game import _TwentyFourCommandHandler
    from src.vendorlibs.cardmaker import HtmlCardMaker

    uid, self_id = 3408543754, 346241182
    group.db.upsert_service_config(Services.Vision.value, {'enabled': True})
    group.db.insert_ledger(user_id=uid, currency='points', delta=5, reason='isolated', idempotency_key='background-seed')
    before = group.db.get_balance(user_id=uid, currency='points')
    vision = await manager.get_service(group.group_id, Services.Vision, self_id=self_id)
    sent, original_send = [], group.send_msg
    async def send(value): sent.append(value); return {'message_id': 30000 + len(sent)}
    group.send_msg = send
    gate = asyncio.Event()
    original_generate, original_download = vision._generate_image_api, jobs.download_generated_image
    async def generate(prompt):
        jobs.current_image_job().update(status='running', provider_model='isolated', provider_task_id='same-task')
        await gate.wait()
        return True, 'https://example.invalid/image'
    async def download(url): return b'isolated-image'
    vision._generate_image_api, jobs.download_generated_image = generate, download
    state = get_conversation_state(group, self_id)
    try:
        async with state.lock:
            result = await tool_registry.execute_tool('generate_image', {'prompt': '隔离背景任务'},
                {'group_id': group.group_id, 'user_id': uid, 'self_id': self_id, 'message_id': 8800,
                 'group_db': group.db, 'service_manager': manager, '_tool_call_id': 'background'})
        assert result['success'] and result['pending'] and len(sent) == 1
        async def subsequent():
            async with state.lock: return True
        assert await asyncio.wait_for(subsequent(), 0.5)
        gate.set()
        await asyncio.gather(*list(jobs._workers.values()))
        await asyncio.sleep(0)
        assert len(sent) == 2 and sent[-1][0].type == 'reply' and sent[-1][0].data['id'] == '30001'
        assert any(item.type == 'image' for item in sent[-1])
        assert group.db.get_balance(user_id=uid, currency='points') == before - 1
        print('PREFLIGHT_ACTUAL_IMAGE_BRIDGE_ACK_BACKGROUND_RESULT_AND_SINGLE_CHARGE_OK', flush=True)
    finally:
        vision._generate_image_api, jobs.download_generated_image = original_generate, original_download
        group.send_msg = original_send

    old_wait, old_render = menu.wait_menu_event, menu.render_card_message
    try:
        root = Path('data/nonebot_plugin_cardmaker'); root.mkdir(parents=True, exist_ok=True)
        for cls in (_TurtleSoupCommandHandler, _WerewolfCommandHandler, _TwentyFourCommandHandler):
            handler = cls(object(), event('/游戏'), Message())
            background = root / handler.background
            assert not background.exists()
            sent.clear(); group.send_msg = send
            group.db.upsert_service_state_entry(*menu._MODE_STATE, 'image')
            async def wait(*args, **kwargs): return None
            async def forbidden(card): raise AssertionError('缺少专属背景不得渲染图片')
            menu.wait_menu_event, menu.render_card_message = wait, forbidden
            await handler.execute()
            assert len(sent) == 1 and isinstance(sent[0], str)
            Image.new('RGB', (300, 420), (170, 190, 210)).save(background)
            async def render(card):
                assert Path(card['image']).resolve() == background.resolve()
                html = HtmlCardMaker(card)
                assert Path(html.background).resolve() == background.resolve()
                return await html.create_card()
            menu.render_card_message = render
            sent.clear()
            await handler.execute()
            assert len(sent) == 1 and sent[0].type == 'image'
            print('PREFLIGHT_GAME_TEXT_IF_NO_DEDICATED_IMAGE_REAL_RENDER_OK', handler.name, flush=True)
    finally:
        group.send_msg = original_send
        menu.wait_menu_event, menu.render_card_message = old_wait, old_render


asyncio.run(main())



