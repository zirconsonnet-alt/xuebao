import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.base import BaseService, service_action
from src.services.feature_catalog import FEATURES, feature_enabled, set_feature_enabled, is_menu_question, register_menu_tool
from src.support.core import Services, ToolRegistry, ToolDefinition, tool_registry, service_bridge
from src.support.db import GroupDatabase


class Vision(BaseService):
    service_type = Services.Vision
    default_config = {'enabled': False}
    @service_action(cmd='测试画图')
    async def generate_image_cmd(self, event=None):
        await self.group.send_msg('最终图片')


@pytest.fixture
def runtime(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    sent, deleted = [], []
    async def send(value):
        sent.append(value)
        return {'message_id': 100 + len(sent)}
    async def delete(mid): deleted.append(mid)
    async def member(uid): return {'role': 'member'}
    group = SimpleNamespace(group_id=123, self_id=99, db=db, group_path=tmp_path, send_msg=send, delete_msg=delete, get_group_member_info=member)
    service = Vision(group)
    class Manager:
        _service_classes = {Services.Vision: Vision}
        def get_group(self, *args, **kwargs): return group
        async def get_service(self, *args, **kwargs): return service
        def get_service_commands(self, *args): return []
    yield SimpleNamespace(db=db, group=group, service=service, manager=Manager(), sent=sent, deleted=deleted)
    db.conn.close()


def test_one_feature_switch_does_not_enable_sibling_capabilities(runtime):
    generated = next(item for item in FEATURES if item.key == 'image_generation')
    analysis = next(item for item in FEATURES if item.key == 'image_analysis')
    async def run():
        ok, _ = await set_feature_enabled(runtime.group, generated, True, runtime.manager)
        assert ok and feature_enabled(runtime.group, generated, runtime.manager)
        assert not feature_enabled(runtime.group, analysis, runtime.manager)
        await set_feature_enabled(runtime.group, analysis, True, runtime.manager)
        await set_feature_enabled(runtime.group, generated, False, runtime.manager)
        assert runtime.service.enabled and feature_enabled(runtime.group, analysis, runtime.manager)
        await set_feature_enabled(runtime.group, analysis, False, runtime.manager)
        assert not runtime.service.enabled
    asyncio.run(run())


def test_disabled_feature_blocks_both_direct_commands_and_ai_tools_before_charging(runtime, monkeypatch):
    import src.services.registry as registry
    runtime.service.enabled = True
    runtime.db.upsert_service_state_entry('vision', 'features', 'image_generation', False)
    monkeypatch.setattr(registry, 'service_manager', runtime.manager)
    origin = SimpleNamespace(self_id=99, group_id=123, user_id=7, message_id=1, sender=SimpleNamespace(role='admin'), get_message=lambda: Message('/测试画图'))
    result = asyncio.run(registry.run_service(group_id=123, service_enum=Services.Vision, action='generate_image_cmd', event=origin))
    assert result['status'] is False and '最终图片' not in runtime.sent
    registry_tools = ToolRegistry()
    async def forbidden(*args): pytest.fail('关闭的功能不得执行')
    registry_tools.register(ToolDefinition(name='generate_image', description='画图', parameters={}, handler=forbidden, service_type='vision', points_cost=1))
    monkeypatch.setattr(service_bridge, '_service_tools', {'generate_image': SimpleNamespace(service_type='vision', method_name='generate_image_core')})
    result = asyncio.run(registry_tools.execute_tool('generate_image', {}, {'group_id': 123, 'self_id': 99, 'user_id': 7, 'message_id': 1, 'service_manager': runtime.manager, 'group_db': runtime.db}))
    assert not result['success'] and '未开启' in result['message']
    assert runtime.db.get_balance(user_id=7, currency='points') == 0


def test_cached_admin_identity_cannot_override_a_current_demotion():
    executed = []
    async def member(**kwargs):
        assert kwargs['no_cache'] is True
        return {'role': 'member'}
    async def action(*args): executed.append(True)
    registry = ToolRegistry()
    registry.register(ToolDefinition(name='admin_action', description='管理员操作', parameters={}, handler=action, require_admin=True))
    result = asyncio.run(registry.execute_tool('admin_action', {}, {'group_id': 123, 'user_id': 7, 'member_role': 'admin', 'bot': SimpleNamespace(get_group_member_info=member)}))
    assert not result['success'] and not executed


@pytest.mark.parametrize('text', ['你有哪些功能？', '雪豹，你会什么', '功能菜单', '你能干什么？', '请问雪豹有什么功能', '群服务'])
def test_explicit_function_questions_are_locally_recognised(text):
    assert is_menu_question(text)


@pytest.mark.parametrize('text', ['我问他会什么', '今天听什么歌', '功能应该怎么实现'])
def test_unrelated_messages_do_not_trigger_menu(text):
    assert not is_menu_question(text)


def test_menu_tool_works_with_chat_and_tools_disabled_and_returns_after_first_page(runtime, monkeypatch):
    from src.services import menu_navigation as ui
    monkeypatch.setattr(tool_registry, 'tools', dict(tool_registry.tools))
    register_menu_tool()
    async def wait(*args, **kwargs): await asyncio.Future()
    monkeypatch.setattr(ui, 'wait_menu_event', wait)
    origin = SimpleNamespace(self_id=99, group_id=123, user_id=7, message_id=1, sender=SimpleNamespace(role='member'), get_message=lambda: Message('你会什么'))
    async def run():
        result = await asyncio.wait_for(tool_registry.execute_tool('show_feature_menu', {}, {'event': origin, 'group_id': 123, 'self_id': 99, 'user_id': 7, 'service_manager': runtime.manager, 'service_config': {'tools_enable': False}}), timeout=15)
        assert result['success'] and result['delivered'] and result['terminal']
        assert len(runtime.sent) == 1
        assert runtime.sent[0].type == "image"
        tasks = list(ui._sessions.values())
        for task in tasks: task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    asyncio.run(run())


def test_music_menu_collects_keyword_and_enters_real_selection_pipeline(runtime, monkeypatch):
    from src.services import menu_navigation as ui
    runtime.db.upsert_service_config('multincm', {'enabled': True})
    runtime.manager._service_classes[Services.Multincm] = SimpleNamespace(default_config={'enabled': True})
    calls = []
    async def ensure(): calls.append('loaded')
    music = SimpleNamespace(enabled=True, _get_visible_service_menu_commands=lambda **kwargs: [], _ensure_runtime=ensure)
    async def get_service(*args, **kwargs): return music
    runtime.manager.get_service = get_service
    runtime.manager.get_service_commands = lambda _service: []
    origin = SimpleNamespace(self_id=99, group_id=123, user_id=7, message_id=1, sender=SimpleNamespace(role='member'), get_message=lambda: Message('群服务'))
    answers = iter(['1', '1', '唐豪瑟 上海交响乐团'])
    async def wait(*args, **kwargs):
        text = next(answers, None)
        return None if text is None else SimpleNamespace(self_id=99, group_id=123, user_id=7, message_id=2 + len(calls), sender=origin.sender, get_message=lambda: Message(text))
    async def selection(searcher, matcher=None):
        calls.append(searcher.keyword)
        await runtime.group.send_msg('最终歌曲卡片')
    monkeypatch.setattr(ui, 'wait_menu_event', wait)
    monkeypatch.setitem(sys.modules, 'src.vendors.nonebot_plugin_multincm.data_source.song', SimpleNamespace(SongSearcher=lambda keyword: SimpleNamespace(keyword=keyword)))
    monkeypatch.setitem(sys.modules, 'src.vendors.nonebot_plugin_multincm.interaction.commands.search', SimpleNamespace(handle_song_or_list=selection))
    asyncio.run(ui.open_service_navigation(runtime.manager, origin, object()))
    assert calls == ['loaded', '唐豪瑟 上海交响乐团']
    assert len(runtime.sent) == 4 and runtime.sent[-1] == '最终歌曲卡片'
    final_message_id = 100 + len(runtime.sent)
    assert final_message_id not in runtime.deleted  # 前置菜单可撤回，最终歌曲保留。
