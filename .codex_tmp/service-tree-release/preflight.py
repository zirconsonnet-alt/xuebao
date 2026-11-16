import asyncio
import base64
from pathlib import Path
from types import SimpleNamespace
import bot
from nonebot.adapters.onebot.v11 import Message
from src.services import SERVICE_CLASS_IMPORTS
from src.services.registry import service_manager
from src.services import menu_navigation as menu


async def main():
    event = SimpleNamespace(self_id=346241182, group_id=1034063784, user_id=12345, sender=SimpleNamespace(role='owner'), get_message=lambda: Message('/群服务'))
    real_group = service_manager.get_group(event.group_id, self_id=event.self_id)
    for stype in SERVICE_CLASS_IMPORTS:
        real_group.db.upsert_service_config(stype.value, {'enabled': True})
    sent = []
    async def send(value):
        sent.append(value)
    group = SimpleNamespace(db=real_group.db, send_msg=send)
    class Manager:
        _service_classes = service_manager._service_classes
        get_service = service_manager.get_service
        def get_group(self, *args, **kwargs):
            return group
    manager = Manager()
    async def no_input(*args, **kwargs):
        return None
    menu.wait_menu_event = no_input
    await menu.open_service_navigation(manager, event, object())
    assert len(sent) == 1 and sent[0].type == 'image'
    Path('/preview/root.png').write_bytes(base64.b64decode(sent[0].data['file'].split('base64://',1)[1]))
    print('PREFLIGHT_ROOT_ONE_IMAGE_OK', flush=True)
    actual_render = menu.render_card_message
    cards = []
    async def capture(card):
        cards.append(card)
        from nonebot.adapters.onebot.v11 import MessageSegment
        return MessageSegment.image('base64://test')
    menu.render_card_message = capture
    for stype in SERVICE_CLASS_IMPORTS:
        sent.clear()
        await menu.open_service_navigation(manager, event, object(), stype)
        assert len(sent) == 1 and sent[0].type == 'image', stype
        assert len(cards[-1]['items']) <= 7
        if stype.value in ('vote', 'multincm'):
            image = await actual_render(cards[-1])
            Path('/preview/'+stype.value+'.png').write_bytes(base64.b64decode(image.data['file'].split('base64://',1)[1]))
    assert len(cards) == 27
    print('PREFLIGHT_ALL_27_SERVICE_PAGES_OK', 'loaded',len(manager._service_classes),'registered',len(SERVICE_CLASS_IMPORTS), flush=True)
    for title, types in menu.get_categories(list(SERVICE_CLASS_IMPORTS)):
        card,_ = menu.build_page(title,[title],[{'title': stype.chinese_name.removesuffix('服务'), 'status': '已开启'} for stype in types])
        image = await actual_render(card)
        assert image.type == 'image'
    print('PREFLIGHT_ALL_6_CATEGORIES_RENDER_OK', flush=True)
    print('PREFLIGHT_PASSED', flush=True)


asyncio.run(main())
