import asyncio
from types import SimpleNamespace

from nonebot.adapters.onebot.v11 import Message

from src.services import title as title_module
from src.services.title import TitleService
from src.support.reputation import adapt_group_title


class TitleGroup:
    self_id = 999
    group_id = 123

    def __init__(self, *, bot_role='owner', user_title=''):
        self.bot_role = bot_role
        self.user_title = user_title
        self.sent = []
        self.titles = []

    async def get_group_member_info(self, user_id):
        if int(user_id) == self.self_id:
            return {'role': self.bot_role}
        return {'role': 'member', 'title': self.user_title}

    async def set_special_title(self, user_id, title):
        self.titles.append((int(user_id), title))

    async def send_msg(self, message):
        self.sent.append(str(message))


def make_service(group):
    service = TitleService.__new__(TitleService)
    service.group = group
    service._config = {'enabled': True}
    return service


def event(user_id=1):
    return SimpleNamespace(
        user_id=user_id,
        group_id=123,
        self_id=999,
    )


def test_custom_title_rejects_locked_achievement(monkeypatch):
    group = TitleGroup()
    service = make_service(group)
    monkeypatch.setattr(title_module, 'has_achievement', lambda *_: False)

    asyncio.run(service.set_title(event(), Message('一剑封喉')))

    assert group.titles == []
    assert '尚未获得成就' in group.sent[-1]


def test_custom_title_allows_unlocked_achievement_when_bot_owns_group(monkeypatch):
    group = TitleGroup()
    service = make_service(group)
    monkeypatch.setattr(title_module, 'has_achievement', lambda *_: True)

    asyncio.run(service.set_title(event(), Message('一剑封喉')))

    assert group.titles == [(1, '◇ 一剑封喉')]


def test_achievement_title_requires_bot_owner(monkeypatch):
    group = TitleGroup(bot_role='admin')
    service = make_service(group)
    monkeypatch.setattr(title_module, 'has_achievement', lambda *_: True)

    asyncio.run(service.set_title(event(), Message('一剑封喉')))

    assert group.titles == []
    assert '头衔功能仅能在雪豹为群主的群使用' in group.sent[-1]


def test_equip_and_unequip_achievement_title(monkeypatch):
    group = TitleGroup(user_title='一剑封喉')
    service = make_service(group)
    monkeypatch.setattr(title_module, 'has_achievement', lambda *_: True)

    asyncio.run(service.equip_achievement(event(), Message('一剑封喉')))
    asyncio.run(service.unequip_achievement(event()))

    assert group.titles == [(1, '◇ 一剑封喉'), (1, '')]


def test_existing_title_is_upgraded_with_reputation_badge():
    group = TitleGroup(user_title='一剑封喉')
    service = make_service(group)

    asyncio.run(service.check_title(event()))

    assert group.titles == [(1, '◇ 一剑封喉')]


def test_title_length_accounts_for_badge_bytes():
    title, truncated = adapt_group_title('超长头衔测试内容', 20)

    assert truncated is True
    assert title == '🐾 超长头衔'
    assert len(title.encode('utf-8')) <= 18


def test_global_achievement_query_works_with_title_service_disabled(monkeypatch):
    group = TitleGroup()
    service = make_service(group)
    service._config = {'enabled': False}
    monkeypatch.setattr(
        title_module,
        'render_achievement_center',
        lambda *, user_id, display_name, choices=None: f'image:{user_id}:{display_name}'.encode(),
    )

    asyncio.run(service.show_achievements(SimpleNamespace(
        user_id=1,
        group_id=123,
        self_id=999,
        sender=SimpleNamespace(card='甲', nickname='甲'),
    )))

    assert len(group.sent) == 1
    assert group.sent[0].startswith('[CQ:image,file=base64://')
