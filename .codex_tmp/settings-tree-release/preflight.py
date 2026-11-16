import asyncio
from types import SimpleNamespace
import bot
from nonebot.adapters.onebot.v11 import Message
from src.services import SERVICE_CLASS_IMPORTS
from src.services.registry import service_manager
from src.services import menu_navigation as menu, settings_navigation as settings
from src.support.core import Services


async def main():
    gid = 1034063784
    origin = SimpleNamespace(self_id=346241182, group_id=gid, user_id=12345, sender=SimpleNamespace(role='owner'), get_message=lambda: Message('/设置'))
    real_group = service_manager.get_group(gid, self_id=origin.self_id)
    for stype in SERVICE_CLASS_IMPORTS:
        real_group.db.upsert_service_config(stype.value, {'enabled': True})
    sent = []
    async def send(value): sent.append(value)
    group = SimpleNamespace(db=real_group.db, send_msg=send)
    class Manager:
        _service_classes = service_manager._service_classes
        get_service = service_manager.get_service
        get_service_commands = service_manager.get_service_commands
        def get_group(self, *args, **kwargs): return group
    manager = Manager()
    async def no_input(*args, **kwargs): return None
    menu.wait_menu_event = settings.wait_menu_event = no_input
    await menu.open_service_navigation(manager, origin, object())
    assert len(sent) == 1 and sent[0].startswith('🐾 群服务')
    sent.clear()
    await menu.open_service_navigation(manager, origin, object(), settings=True)
    assert len(sent) == 1 and sent[0].startswith('⚙️ 群设置')
    assert '1. 🎵 音乐创作' in sent[0] and '7. 🖼️ 菜单显示' in sent[0]
    print('PREFLIGHT_BOTH_EMOJI_TEXT_ROOTS_OK', flush=True)
    for stype in SERVICE_CLASS_IMPORTS:
        sent.clear()
        await menu.open_service_navigation(manager, origin, object(), stype, settings=True)
        assert len(sent) == 1 and isinstance(sent[0], str), stype
    print('PREFLIGHT_ALL_27_SETTINGS_PAGES_OK', flush=True)
    def choices(values):
        iterator = iter(values)
        async def select(*args, **kwargs):
            text = next(iterator, None)
            return None if text is None else SimpleNamespace(self_id=origin.self_id, group_id=gid, user_id=origin.user_id, sender=origin.sender, get_message=lambda: Message(text))
        menu.wait_menu_event = settings.wait_menu_event = select
    service = await service_manager.get_service(gid, Services.AI)
    sent.clear(); choices(['1', '退出'])
    await menu.open_service_navigation(manager, origin, object(), Services.AI, settings=True)
    assert not service.enabled and len(sent) == 2
    service.enabled = True
    choices(['2', '1', '退出'])
    await menu.open_service_navigation(manager, origin, object(), Services.AI, settings=True)
    command = service_manager.get_service_commands(Services.AI)[0]
    assert not service.is_feature_enabled(command.handler_name)
    choices(['3', '3', '2', '6', '退出'])
    await menu.open_service_navigation(manager, origin, object(), Services.AI, settings=True)
    assert service.rate_limit_per_hour == 6
    print('PREFLIGHT_REAL_SERVICE_MASTER_FEATURE_CONFIG_OK', flush=True)
    sent.clear(); choices(['7', '2', '0', '0'])
    await menu.open_service_navigation(manager, origin, object(), settings=True)
    assert len(sent) == 4 and isinstance(sent[0], str) and sent[2].type == sent[3].type == 'image'
    print('PREFLIGHT_SETTINGS_IMAGE_SWITCH_OK', flush=True)
    print('PREFLIGHT_PASSED', flush=True)


asyncio.run(main())
