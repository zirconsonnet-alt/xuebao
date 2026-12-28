import asyncio
import ast
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services import help_navigation
from src.services.feature_catalog import CATEGORIES, FEATURES
from src.support.core import Services


class HelpGroup:
    self_id = 99
    group_id = 123

    def __init__(self):
        self.sent = []
        self.forwarded = []
        self.state = {}
        self.db = SimpleNamespace(
            get_service_config=lambda _: {"enabled": True},
            get_service_state_entry=lambda *key: self.state.get(key),
            upsert_service_state_entry=lambda *args: self.state.__setitem__(
                args[:-1], args[-1]
            ),
        )

    async def send_msg(self, value):
        self.sent.append(value)
        return {"message_id": len(self.sent)}

    async def send_forward_msg(self, nodes):
        self.forwarded.append(nodes)


class HelpManager:
    def __init__(self, group):
        self.group = group
        self._service_classes = {}

    def get_group(self, group_id, **kwargs):
        return self.group

    def get_service_commands(self, service):
        if service != Services.Tarot:
            return []
        return [
            SimpleNamespace(
                cmd="塔罗牌",
                desc="抽一张塔罗牌",
                handler_name="draw_tarot",
                need_arg=True,
                permission=None,
            ),
            SimpleNamespace(
                cmd="今日运势",
                desc="查看今日塔罗牌运势",
                handler_name="daily_fortune",
                need_arg=False,
                permission=None,
            ),
            SimpleNamespace(
                cmd="塔罗牌解读",
                desc="解读指定塔罗牌",
                handler_name="tarot_reading",
                need_arg=True,
                permission=None,
            ),
            SimpleNamespace(
                cmd="塔罗占卜",
                desc="进行塔罗牌阵占卜",
                handler_name="tarot_spread",
                need_arg=False,
                permission=None,
            ),
        ]


class HelpCleanup:
    def __init__(self, group, event):
        self.group = group
        self.event = event
        self.ready = None
        self.consumed = []

    async def consume(self, event, **kwargs):
        self.consumed.append(event)

    def track(self, receipt):
        return None

    async def finish(self):
        return None


def event(text="/帮助", user_id=7):
    message = Message(text)
    return SimpleNamespace(
        self_id=99,
        group_id=123,
        user_id=user_id,
        sender=SimpleNamespace(role="member"),
        get_message=lambda: message,
    )


def test_help_root_lists_all_categories_with_visual_entries():
    group = HelpGroup()
    manager = HelpManager(group)
    card, page, pages, choices = help_navigation.build_help_card(
        manager,
        group,
        level="categories",
    )

    assert card["template"] == "service_tree"
    assert len(card["items"]) == len(CATEGORIES)
    assert choices == list(CATEGORIES)
    assert pages == 1
    assert page == 0
    assert all(item["icon"] and item["accent"] for item in card["items"])
    assert all("个功能" in item["description"] for item in card["items"])


def test_feature_level_contains_all_features_and_action_level_uses_real_commands():
    group = HelpGroup()
    manager = HelpManager(group)
    resolved = []
    for category in CATEGORIES:
        card, _, _, choices = help_navigation.build_help_card(
            manager,
            group,
            level="features",
            category=category,
        )
        assert all(item["icon"] and item["accent"] for item in card["items"])
        resolved.extend(choices)
    assert resolved == list(FEATURES)

    tarot = next(item for item in FEATURES if item.key == "tarot")
    card, _, _, choices = help_navigation.build_help_card(
        manager,
        group,
        level="actions",
        category=tarot.category,
        feature=tarot,
    )
    assert [item.cmd for item in choices] == [
        "塔罗牌",
        "今日运势",
        "塔罗牌解读",
        "塔罗占卜",
    ]
    assert [item["title"] for item in card["items"]] == [
        "塔罗牌",
        "今日运势",
        "塔罗牌解读",
        "塔罗占卜",
    ]


def test_single_feature_service_exposes_all_registered_commands():
    group = HelpGroup()
    farm = next(item for item in FEATURES if item.key == "farm")
    assert farm.example == "/我的农场"
    commands = [
        SimpleNamespace(
            cmd=name,
            desc=name,
            handler_name=handler,
            need_arg=False,
            permission=None,
        )
        for name, handler in (
            ("农场", "farm_menu"),
            ("我的农场", "my_farm"),
            ("播种", "sow"),
            ("收获", "harvest"),
        )
    ]
    manager = HelpManager(group)
    manager.get_service_commands = lambda _service: commands

    resolved = help_navigation.feature_commands(manager, farm)

    assert [item.handler_name for item in resolved] == [
        "farm_menu",
        "my_farm",
        "sow",
        "harvest",
    ]


def test_command_usage_can_be_resolved_across_the_full_catalog():
    group = HelpGroup()
    manager = HelpManager(group)

    feature, command = help_navigation.resolve_command(
        manager,
        "塔罗占卜",
    )

    assert feature.key == "tarot"
    assert command.handler_name == "tarot_spread"


def test_parameterized_help_contains_copyable_concrete_example():
    group = HelpGroup()
    farm = next(item for item in FEATURES if item.key == "farm")
    buy = SimpleNamespace(
        cmd="购买种子",
        desc="购买种子，格式：作物名或#编号 数量",
        handler_name="buy_seed",
        need_arg=True,
        permission=None,
    )
    manager = HelpManager(group)
    manager.get_service_commands = lambda _service: [buy]

    nodes = help_navigation.build_help_record(
        manager,
        group,
        farm,
        self_id=99,
        command=buy,
    )
    content = "\n".join(
        str(node["data"]["content"])
        for node in nodes
    )

    assert "使用示例\n/购买种子 牧草 3" in content
    assert "使用示例\n/购买种子 <参数>" not in content


def test_three_level_selection_sends_action_help_chat_record(monkeypatch):
    group = HelpGroup()
    manager = HelpManager(group)
    rendered = []
    choices = iter(["3", "2", "4"])

    async def render(card):
        rendered.append(card)
        return "[图片]"

    async def wait(*args, **kwargs):
        value = next(choices, None)
        return event(value) if value is not None else None

    monkeypatch.setattr(help_navigation, "render_card_message", render)
    monkeypatch.setattr(help_navigation, "InteractionCleanup", HelpCleanup)
    monkeypatch.setattr(
        "src.services.menu_navigation.wait_menu_event",
        wait,
    )

    sent = asyncio.run(
        help_navigation.open_feature_help(
            manager,
            event(),
            object(),
        )
    )

    assert sent is True
    assert len(rendered) == 3
    assert [card["title"] for card in rendered] == [
        "功能帮助",
        "游戏娱乐",
        "塔罗牌",
    ]
    assert rendered[-1]["subtitle"] == "功能帮助 / 游戏娱乐 / 塔罗牌"
    assert group.sent == ["[图片]", "[图片]", "[图片]"]
    assert len(group.forwarded) == 1
    content = "\n".join(
        str(node["data"]["content"])
        for node in group.forwarded[0]
    )
    assert "塔罗占卜" in content
    assert "发送：/塔罗占卜" in content


@pytest.mark.parametrize(
    ("topic", "expected_key"),
    [
        ("塔罗牌", "tarot"),
        ("狼人杀帮助", "werewolf"),
        ("谁是卧底", "who_is_spy"),
        ("24 点", "math_game"),
    ],
)
def test_feature_topic_aliases_resolve(topic, expected_key):
    assert help_navigation.resolve_feature(topic).key == expected_key


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("塔罗牌帮助", "塔罗牌"),
        ("狼人杀怎么用", "狼人杀"),
        ("谁是卧底使用说明", "谁是卧底"),
        ("/帮助 塔罗牌", ""),
        ("我需要帮助", ""),
    ],
)
def test_explicit_feature_help_question(text, expected):
    assert help_navigation.explicit_help_topic(text) == expected


def test_direct_topic_opens_action_menu_before_sending_record(monkeypatch):
    group = HelpGroup()
    manager = HelpManager(group)
    rendered = []

    async def render(card):
        rendered.append(card)
        return "[图片]"

    async def wait(*args, **kwargs):
        return event("4")

    monkeypatch.setattr(help_navigation, "render_card_message", render)
    monkeypatch.setattr(help_navigation, "InteractionCleanup", HelpCleanup)
    monkeypatch.setattr(
        "src.services.menu_navigation.wait_menu_event",
        wait,
    )

    sent = asyncio.run(
        help_navigation.open_feature_help(
            manager,
            event("/帮助 塔罗牌"),
            object(),
            "塔罗牌",
        )
    )

    assert sent is True
    assert len(rendered) == 1
    assert rendered[0]["title"] == "塔罗牌"
    assert rendered[0]["subtitle"] == "功能帮助 / 游戏娱乐 / 塔罗牌"
    assert group.sent == ["[图片]"]
    assert len(group.forwarded) == 1
    assert "发送：/塔罗占卜" in str(group.forwarded[0][1]["data"]["content"])


def test_menu_and_help_commands_are_registered_at_new_entrypoints():
    source = ast.parse(Path("src/app.py").read_text(encoding="utf-8"))
    calls = {}
    for node in source.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        target = node.targets[0]
        if not isinstance(target, ast.Name) or not isinstance(node.value, ast.Call):
            continue
        if target.id in {"menu_entry", "help_entry"}:
            calls[target.id] = node.value

    menu_call = calls["menu_entry"]
    assert isinstance(menu_call.func, ast.Name)
    assert menu_call.func.id == "on_command"
    assert menu_call.args[0].value == "菜单"
    menu_aliases = next(
        keyword.value
        for keyword in menu_call.keywords
        if keyword.arg == "aliases"
    )
    assert {"功能", "功能菜单", "服务"} <= {
        item.value for item in menu_aliases.elts
    }

    help_call = calls["help_entry"]
    assert isinstance(help_call.func, ast.Name)
    assert help_call.func.id == "on_command"
    assert help_call.args[0].value == "帮助"
