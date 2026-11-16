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


async def main():
    assert VisionCommandMixin._GENERATE_IMAGE_POINTS_COST == 1
    assert VisionToolMixin.generate_image_core.__ai_tool__['points_cost'] == 1
    image_tool = tool_registry.get_tool('generate_image')
    assert image_tool and image_tool.points_cost == 1
    schemas = Probe()._get_openai_tools_schema(exclude_categories=[], tools_enable=True, context={})
    assert len(schemas) == 62
    assert all(re.fullmatch(r'[a-zA-Z0-9_-]+', item['function']['name']) for item in schemas)
    print('PREFLIGHT_PRICE_AND_62_SCHEMAS_OK', flush=True)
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
        choices = iter([event('1', 2), event('0', 3), event('0', 4)])
        async def wait(*args, **kwargs): return next(choices, None)
        menu.wait_menu_event = wait
        await app.handle_menu(object(), event(), Message())
        assert len(sent) == 3 and all(mid in deleted for mid in sent)
        assert set(deleted) == ({100, 101, 102} if role == 'member' else {1, 2, 3, 4, 100, 101, 102})
        print('PREFLIGHT_REAL_MENU_CLEANUP_OK', role, flush=True)
    sent.clear(); deleted.clear()
    choices = iter([event('7', 2), event('1', 3), event('0', 4), event('0', 5)])
    settings.wait_menu_event = wait
    await app.handle_settings(object(), event('/设置'), Message())
    assert sent[104] == '⚙️ 设置已保存\n菜单显示：文字'
    assert 104 not in deleted and all(mid in deleted for mid in (100, 101, 102, 103))
    print('PREFLIGHT_SETTINGS_FINAL_RESULT_KEPT_OK', flush=True)
    print('PREFLIGHT_PASSED', 'real_deepseek_requests', request_count, flush=True)


asyncio.run(main())
