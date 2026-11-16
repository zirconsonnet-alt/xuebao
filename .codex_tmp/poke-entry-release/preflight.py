import asyncio
from types import SimpleNamespace
import bot
import src.app as app
from nonebot.adapters.onebot.v11 import Message, PokeNotifyEvent
from src.services import registry, menu_navigation as menu, settings_navigation as settings
from src.support.core import Services


async def main():
    actual = registry.service_manager
    gid, uid = 1034063784, 3408543754
    real_group = actual.get_group(gid, self_id=346241182)
    real_group.db.upsert_service_config('ai', {'enabled': True})
    sent = []
    async def send(value): sent.append(value)
    group = SimpleNamespace(db=real_group.db, send_msg=send)
    class Manager:
        _service_classes = actual._service_classes
        get_service = actual.get_service
        get_service_commands = actual.get_service_commands
        get_all_service_types = actual.get_all_service_types
        def get_group(self, *args, **kwargs): return group
    manager = Manager()
    registry.service_manager = app.service_manager = manager
    class Bot:
        async def get_group_member_info(self, **kwargs):
            return {'user_id': uid, 'nickname': '诊断', 'role': 'admin'}
    notice = PokeNotifyEvent(time=1, self_id=346241182, post_type='notice', notice_type='notify', sub_type='poke', group_id=gid, user_id=uid, target_id=346241182)
    origin = SimpleNamespace(self_id=346241182, group_id=gid, user_id=uid, sender=SimpleNamespace(role='admin'), get_message=lambda: Message('/群服务'))
    choices = iter(['1', '0', '0'])
    async def wait(*args, **kwargs):
        text = next(choices, None)
        return None if text is None else SimpleNamespace(self_id=346241182, group_id=gid, user_id=uid, sender=origin.sender, get_message=lambda: Message(text))
    menu.wait_menu_event = settings.wait_menu_event = wait
    await registry.run_service(group_id=gid, service_enum=Services.AI, action='handle_poke', event=notice, matcher=object(), bot=Bot())
    assert len(sent) == 3
    poke_root = sent[0]
    assert poke_root.startswith('🐾 群服务') and '菜单显示' not in poke_root
    assert '音乐创作' in sent[1] and 'AI助手菜单' not in ''.join(sent)
    sent.clear(); choices = iter([])
    await app.handle_menu(object(), origin, Message())
    assert len(sent) == 1 and sent[0] == poke_root
    print('PREFLIGHT_REAL_POKE_DISPATCH_EQUALS_COMMAND_MENU_OK', flush=True)
    sent.clear()
    await app.handle_settings(object(), origin, Message())
    assert len(sent) == 1 and '7. 🖼️ 菜单显示' in sent[0]
    print('PREFLIGHT_DISPLAY_SETTING_ONLY_IN_SETTINGS_OK', flush=True)
    real_group.db.upsert_service_state_entry(*menu._MODE_STATE, 'image')
    sent.clear()
    await registry.run_service(group_id=gid, service_enum=Services.AI, action='handle_poke', event=notice, matcher=object(), bot=Bot())
    assert len(sent) == 1 and sent[0].type == 'image'
    print('PREFLIGHT_POKE_IMAGE_MODE_OK', flush=True)
    print('PREFLIGHT_PASSED', flush=True)


asyncio.run(main())
