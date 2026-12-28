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
    return SimpleNamespace(self_id=346241182, group_id=1034063784, user_id=user_id, message_id=1, sender=SimpleNamespace(role="member"), get_message=lambda: message)


class Group:
    group_id = 1034063784
    self_id = 346241182

    def __init__(self):
        self.sent = []
        self.deleted = []
        self.forwarded = []
        self.state = {}
        self.message_id = 1000
        self.db = SimpleNamespace(
            get_service_config=lambda _: {"enabled": True},
            get_service_state_entry=lambda *key: self.state.get(key),
            upsert_service_state_entry=lambda *args: self.state.__setitem__(args[:-1], args[-1]),
        )

    async def send_msg(self, value):
        self.sent.append(value)
        self.message_id += 1
        return {"message_id": self.message_id}

    async def delete_msg(self, message_id):
        self.deleted.append(message_id)

    async def send_forward_msg(self, nodes):
        self.forwarded.append(nodes)

    async def get_group_member_info(self, user_id):
        return {"role": "admin"}


class Manager:
    def __init__(self, group, service=None, commands=None):
        self.group = group
        self.service = service
        self.commands = list(commands or [])
        self._service_classes = {stype: SimpleNamespace(default_config={"enabled": True}) for stype in SERVICE_CLASS_IMPORTS}

    def get_group(self, group_id, **kwargs):
        return self.group

    async def get_service(self, group_id, stype, **kwargs):
        return self.service

    def get_service_commands(self, stype):
        return self.commands


def install_ui(monkeypatch, choices, mode="image", role="member"):
    cards = []
    choices = iter(choices)
    message_ids = iter(range(10, 1000))

    async def render(card):
        cards.append(card)
        return MessageSegment.image("base64://test")

    async def wait(origin, **kwargs):
        text = next(choices, None)
        if text is None:
            return None
        result = event(text)
        result.message_id = next(message_ids)
        result.sender.role = role
        return result

    monkeypatch.setattr(menu, "render_card_message", render)
    monkeypatch.setattr(menu, "wait_menu_event", wait)
    if mode is not None:
        monkeypatch.setattr(menu, "get_menu_output_mode", lambda group: mode)
    return cards


def test_default_menu_renders_graphical_image(monkeypatch):
    group = Group()
    cards = install_ui(monkeypatch, [], mode=None)
    asyncio.run(menu.open_service_navigation(Manager(group), event(), object()))
    assert len(cards) == 1
    assert len(group.sent) == 1
    assert group.sent[0].type == "image"
    assert cards[0]["title"] == "功能菜单"
    assert [item["title"] for item in cards[0]["items"]] == [
        "音乐创作",
        "聊天图像",
        "游戏娱乐",
        "群聊记录",
        "实用订阅",
        "群管理与活动",
    ]
    assert cards[0]["items"][0]["icon"] == "🎼"
    assert cards[0]["items"][0]["accent"]


def test_new_explicit_command_cancels_stale_menu_session_for_same_user():
    async def run():
        key = (99, 123, 7)
        blocker = asyncio.Event()

        async def stale_menu():
            await blocker.wait()

        task = asyncio.create_task(stale_menu())
        menu._sessions[key] = task
        assert menu.cancel_active_menu(
            self_id=99,
            group_id=123,
            user_id=7,
        ) is True
        await asyncio.sleep(0)
        assert task.cancelled()
        assert key not in menu._sessions

    asyncio.run(run())


@pytest.mark.parametrize("role", ["member", "admin", "owner"])
@pytest.mark.parametrize("mode", ["text", "image"])
def test_usage_menu_never_contains_display_settings(monkeypatch, role, mode):
    group = Group()
    cards = install_ui(monkeypatch, ["退出"], mode=mode, role=role)
    origin = event()
    origin.sender.role = role
    asyncio.run(menu.open_service_navigation(Manager(group), origin, object()))
    if mode == "image":
        assert len(cards[0]["items"]) == 6
        assert all(item["title"] != "菜单显示" for item in cards[0]["items"])
    else:
        assert "菜单显示" not in group.sent[0]
    assert not group.state


def test_member_cannot_open_admin_display_settings(monkeypatch):
    group = Group()
    cards = install_ui(monkeypatch, ["7"], mode="image")
    asyncio.run(menu.open_service_navigation(Manager(group), event(), object()))
    assert all(item["title"] != "菜单显示" for card in cards for item in card["items"])
    assert not group.state


def test_mode_is_separate_for_each_group():
    first, second = Group(), Group()
    first.db.upsert_service_state_entry(*menu._MODE_STATE, "image")
    assert menu.get_menu_output_mode(first) == "image"
    assert menu.get_menu_output_mode(second) == "image"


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
    assert len(cards[0]["items"]) == 6


@pytest.mark.parametrize("mode", ["text", "image"])
def test_sequential_numbers_execute_leaf_through_existing_dispatch(monkeypatch, mode):
    import src.services.registry as registry

    group = Group()
    command = SimpleNamespace(
        cmd="查询",
        desc="输入查询内容",
        handler_name="play",
        permission=None,
        need_arg=True,
    )
    command.rule = None
    async def play(arg):
        pass
    service = SimpleNamespace(
        enabled=True,
        play=play,
        _should_prompt_for_arg=lambda _: True,
    )
    manager = Manager(group, service, [command])
    cards = install_ui(monkeypatch, ["1", "晴天"], mode=mode)
    calls = []
    async def dispatch(**kwargs):
        calls.append(kwargs)
    monkeypatch.setattr(registry, "run_service", dispatch)
    asyncio.run(
        menu.open_service_navigation(
            manager,
            event(),
            object(),
            Services.Info,
        )
    )
    assert len(group.sent) == 2
    if mode == "image":
        assert [card["title"] for card in cards] == ["群与成员信息", "查询"]
        assert all(item.type == "image" for item in group.sent)
    else:
        assert not cards
        assert all(isinstance(item, str) for item in group.sent)
        assert "查询" in group.sent[0] and "输入查询内容" in group.sent[1]
    assert len(calls) == 1
    assert calls[0]["service_enum"] == Services.Info
    assert calls[0]["arg"].extract_plain_text() == "晴天"
    assert calls[0]["event"].get_message().extract_plain_text() == "晴天"


def test_three_level_menu_navigates_category_module_function(monkeypatch):
    import src.services.registry as registry
    from src.services.feature_navigation import MENU_TIMEOUT_SECONDS

    group = Group()
    command = SimpleNamespace(
        cmd="塔罗占卜",
        desc="进行塔罗牌阵占卜",
        handler_name="tarot_spread",
        permission=None,
        need_arg=False,
        rule=None,
    )
    service = SimpleNamespace(
        enabled=True,
        tarot_spread=lambda: None,
    )
    cards = install_ui(monkeypatch, ["3", "2", "1"])
    calls = []

    async def dispatch(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(registry, "run_service", dispatch)
    asyncio.run(
        menu.open_service_navigation(
            Manager(group, service, [command]),
            event(),
            object(),
        )
    )

    assert [card["title"] for card in cards] == [
        "功能菜单",
        "游戏娱乐",
        "塔罗牌",
    ]
    assert calls[0]["service_enum"] == Services.Tarot
    assert calls[0]["action"] == "tarot_spread"
    assert MENU_TIMEOUT_SECONDS == 60


def test_number_help_sends_usage_record_without_executing(monkeypatch):
    import src.services.registry as registry

    group = Group()
    command = SimpleNamespace(
        cmd="塔罗占卜",
        desc="进行塔罗牌阵占卜",
        handler_name="tarot_spread",
        permission=None,
        need_arg=False,
        rule=None,
    )
    service = SimpleNamespace(enabled=True, tarot_spread=lambda: None)
    cards = install_ui(monkeypatch, ["1help"])

    async def forbidden(**kwargs):
        pytest.fail("help 不应执行功能")

    monkeypatch.setattr(registry, "run_service", forbidden)
    asyncio.run(
        menu.open_service_navigation(
            Manager(group, service, [command]),
            event(),
            object(),
            Services.Tarot,
        )
    )

    assert len(cards) == 1
    assert len(group.forwarded) == 1
    content = "\n".join(
        str(node["data"]["content"])
        for node in group.forwarded[0]
    )
    assert "塔罗占卜" in content
    assert "发送：/塔罗占卜" in content


def test_invalid_parameter_opens_module_help_without_executing(monkeypatch):
    import src.services.registry as registry

    group = Group()
    command = SimpleNamespace(
        cmd="设置限频",
        desc="设置每小时聊天次数",
        handler_name="set_rate",
        permission=None,
        need_arg=True,
        rule=None,
    )
    service = SimpleNamespace(
        enabled=True,
        set_rate=lambda arg=None: None,
        _should_prompt_for_arg=lambda _: True,
    )
    service._should_prompt_for_arg = lambda _: True
    cards = install_ui(monkeypatch, ["1", "不是数字"])

    async def forbidden(**kwargs):
        pytest.fail("非法参数不得执行功能")

    monkeypatch.setattr(registry, "run_service", forbidden)
    asyncio.run(
        menu.open_service_navigation(
            Manager(group, service, [command]),
            event(),
            object(),
            Services.Info,
        )
    )

    assert len(cards) == 2
    assert len(group.forwarded) == 1
    content = "\n".join(
        str(node["data"]["content"])
        for node in group.forwarded[0]
    )
    assert "设置限频" in content
    assert "使用模板" in content


@pytest.mark.parametrize(
    ("role", "expected_calls"),
    [
        ("admin", 1),
        ("member", 0),
    ],
)
def test_category_toggle_is_admin_only_and_refreshes_menu(
    monkeypatch,
    role,
    expected_calls,
):
    from src.services import feature_hierarchy

    group = Group()
    cards = install_ui(
        monkeypatch,
        ["1关闭", "退出"],
        role=role,
    )
    calls = []

    async def toggle(manager, group, event, entry, enabled):
        calls.append((entry, enabled))
        return True, "音乐创作已关闭。"

    monkeypatch.setattr(
        feature_hierarchy,
        "set_entry_enabled",
        toggle,
    )
    asyncio.run(
        menu.open_service_navigation(
            Manager(group),
            event(),
            object(),
        )
    )

    assert len(calls) == expected_calls
    if calls:
        assert calls[0][0].level == "category"
        assert calls[0][0].category == "音乐创作"
        assert calls[0][1] is False
        assert cards[1]["text"] == "音乐创作已关闭。"
    else:
        assert "仅群主或管理员" in cards[1]["text"]


def test_back_then_invalid_number_withdraws_without_refresh(monkeypatch):
    group = Group()
    cards = install_ui(monkeypatch, ["1", "0", "99", "0"])
    asyncio.run(menu.open_service_navigation(Manager(group), event(), object()))
    assert [c["title"] for c in cards] == [
        "功能菜单",
        "音乐创作",
        "功能菜单",
    ]
    assert all(item.type == "image" for item in group.sent)
    assert 12 in group.deleted


def test_unloaded_service_is_visible_in_feature_page(monkeypatch):
    group = Group()
    manager = Manager(group)
    manager._service_classes.pop(Services.Meme)
    cards = install_ui(monkeypatch, ["2", "退出"])
    asyncio.run(menu.open_service_navigation(manager, event(), object()))
    assert cards[1]["items"][5]["title"] == "制作表情包"
    assert cards[1]["items"][5]["status"] == "依赖未就绪"


def test_pagination_maps_local_numbers_to_correct_command(monkeypatch):
    import src.services.registry as registry

    group = Group()
    commands = [SimpleNamespace(cmd=f"操作{i}", desc="", handler_name=f"action{i}", permission=None) for i in range(10)]
    service = SimpleNamespace(enabled=True)
    for command in commands:
        command.need_arg = False
        command.rule = None
        setattr(service, command.handler_name, lambda: None)
    cards = install_ui(monkeypatch, ["9", "1"])
    calls = []
    async def dispatch(**kwargs):
        calls.append(kwargs)
    monkeypatch.setattr(registry, "run_service", dispatch)
    asyncio.run(menu.open_service_navigation(Manager(group, service, commands), event(), object(), Services.Info))
    assert len(cards[0]["items"]) == 8
    assert cards[1]["items"][0]["title"] == "操作8"
    assert calls[0]["action"] == "action8"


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
    command = SimpleNamespace(
        cmd="管理操作",
        desc="",
        handler_name="manage",
        permission=Permission(deny),
        need_arg=False,
        rule=None,
    )
    service = SimpleNamespace(enabled=True, manage=lambda: None)
    cards = install_ui(monkeypatch, ["1"])
    async def forbidden(**kwargs):
        pytest.fail("没有权限时不能执行操作")
    monkeypatch.setattr(registry, "run_service", forbidden)
    asyncio.run(menu.open_service_navigation(Manager(group, service, [command]), event(), object(), Services.Info))
    assert len(cards) == 1
    assert "你没有此操作的权限" in group.sent[-1]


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


def test_disabled_feature_remains_visible_with_disabled_status(monkeypatch):
    group = Group()
    group.state[(Services.Multincm.value, 'features', 'music')] = False
    cards = install_ui(monkeypatch, ["1", "退出"], mode='image')
    asyncio.run(menu.open_service_navigation(Manager(group), event(), object()))
    assert any(item['title'] == '点歌' for item in cards[1]['items'])
    assert next(
        item for item in cards[1]['items']
        if item['title'] == '点歌'
    )['status'] == '未开启'
