import ast
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services import SERVICE_CLASS_IMPORTS
from src.services import menu_navigation as menu
from src.support.core import Services


def event(text="/群服务", user_id=7):
    message = Message(text)
    return SimpleNamespace(self_id=346241182, group_id=1034063784, user_id=user_id, sender=SimpleNamespace(role="member"), get_message=lambda: message)


class Group:
    def __init__(self):
        self.sent = []
        self.state = {}
        self.db = SimpleNamespace(
            get_service_config=lambda _: {"enabled": True},
            get_service_state_entry=lambda *key: self.state.get(key),
            upsert_service_state_entry=lambda *args: self.state.__setitem__(args[:-1], args[-1]),
        )

    async def send_msg(self, value):
        self.sent.append(value)


class Manager:
    def __init__(self, group, service=None):
        self.group = group
        self.service = service
        self._service_classes = {stype: SimpleNamespace(default_config={"enabled": True}) for stype in SERVICE_CLASS_IMPORTS}

    def get_group(self, group_id, **kwargs):
        return self.group

    async def get_service(self, group_id, stype, **kwargs):
        return self.service


def install_ui(monkeypatch, choices, mode="image", role="member"):
    cards = []
    choices = iter(choices)

    async def render(card):
        cards.append(card)
        return MessageSegment.image("base64://test")

    async def wait(origin, **kwargs):
        text = next(choices, None)
        if text is None:
            return None
        result = event(text)
        result.sender.role = role
        return result

    monkeypatch.setattr(menu, "render_card_message", render)
    monkeypatch.setattr(menu, "wait_menu_event", wait)
    if mode is not None:
        monkeypatch.setattr(menu, "get_menu_output_mode", lambda group: mode)
    return cards


def test_default_text_menu_never_renders_images(monkeypatch):
    group = Group()
    cards = install_ui(monkeypatch, [], mode=None)
    asyncio.run(menu.open_service_navigation(Manager(group), event(), object()))
    assert cards == []
    assert len(group.sent) == 1
    assert isinstance(group.sent[0], str)
    assert '1. 🎵 点歌' in group.sent[0] and '2. 🧩 表情合成' in group.sent[0]
    assert '“放一首晴天”' in group.sent[0]
    assert "Suno" not in group.sent[0]


@pytest.mark.parametrize("role", ["member", "admin", "owner"])
@pytest.mark.parametrize("mode", ["text", "image"])
def test_usage_menu_never_contains_display_settings(monkeypatch, role, mode):
    group = Group()
    cards = install_ui(monkeypatch, ["7", "0"], mode=mode, role=role)
    origin = event()
    origin.sender.role = role
    asyncio.run(menu.open_service_navigation(Manager(group), origin, object()))
    if mode == "image":
        assert len(cards[0]["items"]) == 4
        assert all(item["title"] != "菜单显示" for item in cards[0]["items"])
    else:
        assert "菜单显示" not in group.sent[0]
    assert not group.state


def test_member_cannot_open_admin_display_settings(monkeypatch):
    group = Group()
    install_ui(monkeypatch, ["7", "0"], mode=None)
    asyncio.run(menu.open_service_navigation(Manager(group), event(), object()))
    assert "菜单显示" not in group.sent[0]
    assert not group.state


def test_mode_is_separate_for_each_group():
    first, second = Group(), Group()
    first.db.upsert_service_state_entry(*menu._MODE_STATE, "image")
    assert menu.get_menu_output_mode(first) == "image"
    assert menu.get_menu_output_mode(second) == "text"


def test_mode_survives_database_reopen(tmp_path):
    from src.support.db import GroupDatabase

    db = GroupDatabase(group_id=123, data_root=tmp_path)
    db.upsert_service_state_entry(*menu._MODE_STATE, "image")
    db.conn.close()
    reopened = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        assert menu.get_menu_output_mode(SimpleNamespace(db=reopened)) == "image"
        assert reopened.get_service_config("ai") is None
    finally:
        reopened.conn.close()


def test_admin_permission_is_rechecked_before_changing_mode(monkeypatch):
    group = Group()
    result = menu.set_output_mode(group, event(), 1)
    assert not group.state
    assert "仅群主或管理员" in result


def test_text_format_keeps_items_when_notice_and_pagination_are_present():
    card, _ = menu.build_page("操作", ["音乐创作", "点歌"], [{"title": f"操作{i}"} for i in range(10)], notice="请选择有效序号。")
    text = menu.format_menu_text(card)
    assert "（1/2）" in text
    assert "请选择有效序号" in text and "1. 操作0" in text
    assert "9 下一页" in text


def test_all_27_services_appear_exactly_once_in_six_categories():
    from src.services.feature_catalog import FEATURES, CATEGORIES
    assert len(CATEGORIES) == 6
    assert len({feature.key for feature in FEATURES}) == len(FEATURES)
    assert {feature.service for feature in FEATURES} == set(SERVICE_CLASS_IMPORTS)


def test_group_service_command_sends_only_one_image(monkeypatch):
    from src.services.feature_catalog import register_menu_tool
    from src.support.core import tool_registry
    monkeypatch.setattr(tool_registry, 'tools', dict(tool_registry.tools))
    register_menu_tool()
    group = Group()
    manager = Manager(group)
    cards = install_ui(monkeypatch, [])
    source = ast.parse(Path("src/app.py").read_text(encoding="utf-8"))
    handle = next(node for node in source.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "handle_menu")
    entry = next(node for node in source.body if isinstance(node, ast.AsyncFunctionDef) and any(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and isinstance(d.func.value, ast.Name) and d.func.value.id == "services" and d.func.attr == "handle" for d in node.decorator_list))
    handle.decorator_list = []
    entry.decorator_list = []
    namespace = {"Matcher": object, "GroupMessageEvent": object, "Message": Message, "service_manager": manager, "_parse_service_choice": lambda _: None}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[handle, entry], type_ignores=[])), "app_navigation_entry", "exec"), namespace)
    asyncio.run(namespace["_"](matcher=object(), event=event()))
    assert len(group.sent) == len(cards) == 1
    assert group.sent[0].type == "image"
    assert len(cards[0]["items"]) == 4


@pytest.mark.parametrize("mode", ["text", "image"])
def test_sequential_numbers_execute_leaf_through_existing_dispatch(monkeypatch, mode):
    import src.services.registry as registry

    group = Group()
    command = SimpleNamespace(cmd="点歌", desc="输入歌曲名", handler_name="play", permission=None)
    async def play(arg):
        pass
    service = SimpleNamespace(enabled=True, play=play, _get_visible_service_menu_commands=lambda **_: [command], _should_prompt_for_arg=lambda _: True)
    manager = Manager(group, service)
    cards = install_ui(monkeypatch, ["1", "1", "晴天"], mode=mode)
    calls = []
    async def dispatch(**kwargs):
        calls.append(kwargs)
    monkeypatch.setattr(registry, "run_service", dispatch)
    asyncio.run(menu.open_service_navigation(manager, event(), object()))
    assert len(group.sent) == 3
    if mode == "image":
        assert [card["title"] for card in cards] == ["功能菜单", "点歌", "点歌"]
        assert all(item.type == "image" for item in group.sent)
    else:
        assert not cards
        assert all(isinstance(item, str) for item in group.sent)
        assert "点歌" in group.sent[1] and "输入歌曲名" in group.sent[2]
    assert len(calls) == 1
    assert calls[0]["service_enum"] == Services.Multincm
    assert calls[0]["arg"].extract_plain_text() == "晴天"
    assert calls[0]["event"].get_message().extract_plain_text() == "晴天"


def test_back_and_invalid_choice_refresh_only_one_image(monkeypatch):
    group = Group()
    cards = install_ui(monkeypatch, ["4", "0", "99", "0"])
    asyncio.run(menu.open_service_navigation(Manager(group), event(), object()))
    assert [c["title"] for c in cards] == ["功能菜单", "更多功能", "功能菜单", "功能菜单"]
    assert "有效序号" in cards[-1]["text"]
    assert all(item.type == "image" for item in group.sent)


def test_unloaded_service_is_visible_but_cannot_be_executed(monkeypatch):
    group = Group()
    manager = Manager(group)
    manager._service_classes.pop(Services.Meme)
    cards = install_ui(monkeypatch, ["4", "2", "6", "退出"])
    asyncio.run(menu.open_service_navigation(manager, event(), object()))
    assert cards[2]["items"][5]["status"] == "依赖未就绪"
    assert "依赖未就绪" in cards[3]["text"]
    assert cards[3]["items"] == []


def test_pagination_maps_local_numbers_to_correct_command(monkeypatch):
    import src.services.registry as registry

    group = Group()
    commands = [SimpleNamespace(cmd=f"操作{i}", desc="", handler_name=f"action{i}", permission=None) for i in range(10)]
    service = SimpleNamespace(enabled=True, _get_visible_service_menu_commands=lambda **_: commands)
    for command in commands:
        setattr(service, command.handler_name, lambda: None)
    cards = install_ui(monkeypatch, ["9", "1"])
    calls = []
    async def dispatch(**kwargs):
        calls.append(kwargs)
    monkeypatch.setattr(registry, "run_service", dispatch)
    asyncio.run(menu.open_service_navigation(Manager(group, service), event(), object(), Services.Info))
    assert len(cards[0]["items"]) == 7
    assert cards[1]["items"][0]["title"] == "操作7"
    assert calls[0]["action"] == "action7"


def test_render_failure_never_dumps_full_menu_text(monkeypatch):
    group = Group()
    group.state[menu._MODE_STATE] = "image"
    async def fail(_):
        raise RuntimeError("renderer unavailable")
    monkeypatch.setattr(menu, "render_card_message", fail)
    asyncio.run(menu.open_service_navigation(Manager(group), event(), object()))
    assert group.sent == ["菜单图片生成失败，请稍后重试。"]


def test_permission_guard_prevents_numeric_menu_bypass(monkeypatch):
    import src.services.registry as registry
    from nonebot.permission import Permission

    group = Group()
    async def deny():
        return False
    command = SimpleNamespace(cmd="管理操作", desc="", handler_name="manage", permission=Permission(deny))
    service = SimpleNamespace(enabled=True, manage=lambda: None, _get_visible_service_menu_commands=lambda **_: [command])
    cards = install_ui(monkeypatch, ["1", "退出"])
    async def forbidden(**kwargs):
        pytest.fail("没有权限时不能执行操作")
    monkeypatch.setattr(registry, "run_service", forbidden)
    asyncio.run(menu.open_service_navigation(Manager(group, service), event(), object(), Services.Info))
    assert "没有此操作的权限" in cards[-1]["text"]


def test_new_navigation_replaces_old_session_for_same_user(monkeypatch):
    group = Group()
    started = asyncio.Event()
    calls = []
    async def navigate(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            await asyncio.Future()
    monkeypatch.setattr(menu, "_navigate", navigate)
    async def run():
        manager = Manager(group)
        first = asyncio.create_task(menu.open_service_navigation(manager, event(), object()))
        await started.wait()
        await menu.open_service_navigation(manager, event(), object())
        result = await asyncio.gather(first, return_exceptions=True)
        assert isinstance(result[0], asyncio.CancelledError)
        assert not menu._sessions
    asyncio.run(run())


def test_dynamic_state_is_read_again_when_returning_to_category(monkeypatch):
    group = Group()
    cards = install_ui(monkeypatch, [], mode='image')
    choices = iter(['4', '1', '0', '1', '退出'])
    count = []
    async def wait(*args, **kwargs):
        count.append(1)
        if len(count) == 3:
            group.state[(Services.Multincm.value, 'features', 'music')] = False
        value = next(choices, None)
        return event(value) if value is not None else None
    monkeypatch.setattr(menu, 'wait_menu_event', wait)
    asyncio.run(menu.open_service_navigation(Manager(group), event(), object()))
    assert any(item['title'] == '点歌' for item in cards[2]['items'])
    assert all(item['title'] != '点歌' for item in cards[4]['items'])
