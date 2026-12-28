import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.vendorlibs.cardmaker import HtmlCardMaker
from src.vendorlibs.command_handler import CommandHandler


@pytest.mark.parametrize('filename', ['sp.jpg', 'werewolf.jpg', '24.jpg'])
@pytest.mark.parametrize('legacy', [False, True])
def test_dedicated_background_resolves_original_file(tmp_path, monkeypatch, filename, legacy):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / 'data/nonebot_plugin_cardmaker'
    if legacy: folder /= 'data'
    folder.mkdir(parents=True)
    original = folder / filename
    Image.new('RGB', (20, 30), (75, 100, 125)).save(original)
    html = HtmlCardMaker({'template': 'service_tree', 'image': filename})
    assert Path(html.background).resolve() == original.resolve()


def test_dedicated_image_wins_over_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / 'data/nonebot_plugin_cardmaker'
    folder.mkdir(parents=True)
    for filename in ('sp.jpg', 'background.jpg'):
        Image.new('RGB', (20, 30)).save(folder / filename)
    assert Path(HtmlCardMaker({'image': 'sp.jpg'}).background).name == 'sp.jpg'


@pytest.mark.parametrize('filename', ['sp.jpg', 'werewolf.jpg', '24.jpg'])
@pytest.mark.parametrize('mode', ['text', 'image'])
@pytest.mark.parametrize('role', ['member', 'admin', 'owner'])
@pytest.mark.parametrize('has_background', [False, True])
def test_game_menu_respects_mode_and_keeps_game_result(tmp_path, monkeypatch, filename, mode, role, has_background):
    monkeypatch.chdir(tmp_path)
    folder = tmp_path / 'data/nonebot_plugin_cardmaker'
    folder.mkdir(parents=True)
    Image.new('RGB', (20, 30)).save(folder / 'background.jpg')
    if has_background: Image.new('RGB', (20, 30)).save(folder / filename)
    import src.services.registry as registry
    import src.services.menu_navigation as menu
    sent, deleted, cards = {}, [], []
    def event(text, mid):
        return SimpleNamespace(self_id=123, group_id=456, user_id=7, message_id=mid,
                               get_message=lambda: Message(text))
    async def send(value):
        mid = 100 + len(sent)
        sent[mid] = value
        return {'message_id': mid}
    async def delete(mid): deleted.append(mid)
    async def member(uid): return {'role': role}
    group = SimpleNamespace(send_msg=send, delete_msg=delete, get_group_member_info=member)
    monkeypatch.setattr(registry, 'service_manager', SimpleNamespace(get_group=lambda *args, **kwargs: group))
    monkeypatch.setattr(menu, 'get_menu_output_mode', lambda group: mode)
    async def render(card): cards.append(card); return Message('[图片]')
    async def wait(*args, **kwargs): return event('1', 2)
    monkeypatch.setattr(menu, 'render_card_message', render)
    monkeypatch.setattr(menu, 'wait_menu_event', wait)
    class Game(CommandHandler):
        name = '游戏'
        background = filename
        def get_commands(self): return [('启动', self.start)]
        async def start(self):
            assert 100 in deleted
            await send('最终游戏题目')
    asyncio.run(Game(object(), event('/游戏', 1), Message()).execute())
    assert sent[101] == '最终游戏题目' and 101 not in deleted
    assert set(deleted) == ({100} if role == 'member' else {1, 2, 100})
    if mode == 'image' and has_background:
        assert Path(cards[0]['image']).resolve() == (folder / filename).resolve()
        assert Path(HtmlCardMaker(cards[0]).background).resolve() == (folder / filename).resolve()
    else:
        assert not cards and '1. 启动' in sent[100]


def test_game_menu_accepts_common_exit_typo(monkeypatch):
    import src.services.registry as registry
    import src.services.menu_navigation as menu
    import src.support.interaction_cleanup as cleanup_module

    group = SimpleNamespace()
    monkeypatch.setattr(
        registry,
        'service_manager',
        SimpleNamespace(get_group=lambda *args, **kwargs: group),
    )

    async def selected_event(*args, **kwargs):
        return SimpleNamespace(
            get_message=lambda: Message('推出'),
            user_id=7,
            group_id=456,
            self_id=123,
            message_id=2,
        )

    monkeypatch.setattr(menu, 'wait_menu_event', selected_event)

    class Cleanup:
        def __init__(self, *args, **kwargs):
            pass

        async def consume(self, *args, **kwargs):
            return None

        async def finish(self):
            return None

    monkeypatch.setattr(cleanup_module, 'InteractionCleanup', Cleanup)

    class Game(CommandHandler):
        name = '游戏'
        background = 'werewolf.jpg'

        def get_commands(self):
            return [('启动', self.start)]

        async def start(self):
            raise AssertionError('退出别名不应触发操作')

        async def _show_welcome_card(self):
            return True

    matcher = SimpleNamespace(finish=AsyncMock())
    first_event = SimpleNamespace(
        self_id=123,
        group_id=456,
        user_id=7,
        message_id=1,
        get_message=lambda: Message(''),
    )

    asyncio.run(Game(matcher, first_event, Message()).execute())

    matcher.finish.assert_not_awaited()
