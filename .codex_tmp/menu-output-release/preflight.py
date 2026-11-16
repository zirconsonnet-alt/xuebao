import asyncio
from types import SimpleNamespace
import bot
from nonebot.adapters.onebot.v11 import Message
from src.services import SERVICE_CLASS_IMPORTS
from src.services.registry import service_manager
from src.services import menu_navigation as menu
from src.support.db import GroupDatabase


async def main():
    gid = 1034063784
    event = SimpleNamespace(self_id=346241182, group_id=gid, user_id=12345, sender=SimpleNamespace(role='owner'), get_message=lambda: Message('/群服务'))
    real_group = service_manager.get_group(gid, self_id=event.self_id)
    for stype in SERVICE_CLASS_IMPORTS:
        real_group.db.upsert_service_config(stype.value, {'enabled': True})
    sent = []
    async def send(value):
        sent.append(value)
    group = SimpleNamespace(db=real_group.db, send_msg=send)
    class Manager:
        _service_classes = service_manager._service_classes
        get_service = service_manager.get_service
        def get_group(self, *args, **kwargs): return group
    manager = Manager()
    original_render = menu.render_card_message
    rendered = []
    async def render(card):
        rendered.append(card)
        return await original_render(card)
    menu.render_card_message = render
    async def no_input(*args, **kwargs): return None
    menu.wait_menu_event = no_input
    await menu.open_service_navigation(manager, event, object())
    assert len(sent) == 1 and isinstance(sent[0], str)
    assert not rendered
    assert '1. 音乐创作\n2. 聊天图像' in sent[0]
    print('PREFLIGHT_DEFAULT_TEXT_ZERO_RENDER_OK', flush=True)
    for stype in SERVICE_CLASS_IMPORTS:
        sent.clear()
        await menu.open_service_navigation(manager, event, object(), stype)
        assert len(sent) == 1 and isinstance(sent[0], str), stype
    assert not rendered
    print('PREFLIGHT_ALL_27_TEXT_PAGES_OK', flush=True)
    choices = iter(['7', '2', '0', '0'])
    async def select(*args, **kwargs):
        value = next(choices, None)
        return None if value is None else SimpleNamespace(self_id=event.self_id, group_id=gid, user_id=event.user_id, sender=event.sender, get_message=lambda: Message(value))
    sent.clear()
    menu.wait_menu_event = select
    await menu.open_service_navigation(manager, event, object())
    assert len(sent) == 4 and len(rendered) == 2
    assert isinstance(sent[0], str) and isinstance(sent[1], str)
    assert sent[2].type == sent[3].type == 'image'
    reopened = GroupDatabase(gid)
    assert menu.get_menu_output_mode(SimpleNamespace(db=reopened)) == 'image'
    reopened.conn.close()
    print('PREFLIGHT_ADMIN_SWITCH_PERSIST_IMAGE_OK', flush=True)
    choices = iter(['7', '1', '0', '0'])
    sent.clear()
    await menu.open_service_navigation(manager, event, object())
    assert len(sent) == 4
    assert sent[0].type == sent[1].type == 'image'
    assert isinstance(sent[2], str) and isinstance(sent[3], str)
    assert menu.get_menu_output_mode(group) == 'text'
    another_db = GroupDatabase(760430808)
    assert menu.get_menu_output_mode(SimpleNamespace(db=another_db)) == 'text'
    another_db.conn.close()
    print('PREFLIGHT_TEXT_SWITCH_GROUP_ISOLATION_OK', flush=True)
    print('PREFLIGHT_PASSED', flush=True)


asyncio.run(main())
