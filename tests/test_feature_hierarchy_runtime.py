import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services import feature_hierarchy
from src.services import SERVICE_CLASS_IMPORTS
from src.services.command_arguments import (
    COMMAND_EXAMPLES,
    inspect_argument,
    prepare_argument,
)
from src.services.feature_catalog import FEATURES
from src.support.core import Services
from src.support.db import GroupDatabase


def command(name, handler, *, need_arg=False):
    return SimpleNamespace(
        cmd=name,
        desc=name,
        handler_name=handler,
        need_arg=need_arg,
        permission=None,
        rule=None,
    )


class Manager:
    def __init__(self):
        self._service_classes = {
            service: SimpleNamespace(default_config={"enabled": True})
            for service in SERVICE_CLASS_IMPORTS
        }

    def get_service_commands(self, service):
        if service == Services.Tarot:
            return [
                command("塔罗牌", "draw_tarot", need_arg=True),
                command("塔罗占卜", "tarot_spread"),
            ]
        return []


def test_direct_hierarchy_suffix_and_aliases_resolve():
    manager = Manager()

    target, action = feature_hierarchy.parse_hierarchy_action(
        "/娱乐help"
    )
    entry = feature_hierarchy.resolve_entry(target, manager)
    assert action == "help"
    assert entry.level == "category"
    assert entry.category == "游戏娱乐"

    target, action = feature_hierarchy.parse_hierarchy_action(
        "/狼人杀关闭"
    )
    entry = feature_hierarchy.resolve_entry(target, manager)
    assert action == "disable"
    assert entry.level == "module"
    assert entry.feature.key == "werewolf"

    target, action = feature_hierarchy.parse_hierarchy_action(
        "/塔罗占卜help"
    )
    entry = feature_hierarchy.resolve_entry(target, manager)
    assert action == "help"
    assert entry.level == "function"
    assert entry.command.handler_name == "tarot_spread"


def test_category_toggle_overrides_descendant_states(monkeypatch, tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        group = SimpleNamespace(
            db=db,
            group_id=123,
            self_id=99,
        )
        from unittest.mock import AsyncMock
        monkeypatch.setattr("src.support.authorization.confirm", AsyncMock(return_value=True))
        group.get_group_member_info = AsyncMock(return_value={"role": "admin"})
        event = SimpleNamespace(self_id=99, group_id=123, user_id=7)
        manager = Manager()
        tarot = next(item for item in FEATURES if item.key == "tarot")
        tarot_command = manager.get_service_commands(Services.Tarot)[1]
        feature_hierarchy._set_state(
            group,
            feature_hierarchy.HIERARCHY_SERVICE,
            feature_hierarchy.CATEGORY_STATE_SCOPE,
            "游戏娱乐",
            False,
        )
        db.upsert_service_state_entry(
            "tarot",
            "features",
            "tarot",
            False,
        )
        feature_hierarchy._set_state(
            group,
            feature_hierarchy.HIERARCHY_SERVICE,
            feature_hierarchy.COMMAND_STATE_SCOPE,
            f"tarot:{tarot_command.handler_name}",
            False,
        )

        async def set_feature(group, feature, enabled, manager, *, self_id=None):
            db.upsert_service_state_entry(
                feature.service.value,
                "features",
                feature.key,
                bool(enabled),
            )
            return True, ""

        monkeypatch.setattr(
            feature_hierarchy,
            "set_feature_enabled",
            set_feature,
        )
        entry = feature_hierarchy.HierarchyEntry(
            "category",
            "游戏娱乐",
            "游戏娱乐",
            "游戏娱乐",
        )

        ok, _ = asyncio.run(
            feature_hierarchy.set_entry_enabled(
                manager,
                group,
                event,
                entry,
                True,
            )
        )

        assert ok
        assert feature_hierarchy.category_enabled(group, "游戏娱乐")
        assert db.get_service_state_entry("tarot", "features", "tarot") is True
        assert feature_hierarchy.command_enabled(
            group,
            tarot,
            tarot_command,
        )
    finally:
        db.conn.close()


def test_child_cannot_enable_when_parent_is_disabled(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        group = SimpleNamespace(db=db, group_id=123, self_id=99)
        manager = Manager()
        tarot = next(item for item in FEATURES if item.key == "tarot")
        command_item = manager.get_service_commands(Services.Tarot)[1]
        feature_hierarchy._set_state(
            group,
            feature_hierarchy.HIERARCHY_SERVICE,
            feature_hierarchy.CATEGORY_STATE_SCOPE,
            "游戏娱乐",
            False,
        )
        entry = feature_hierarchy.HierarchyEntry(
            "function",
            "tarot:tarot_spread",
            "塔罗占卜",
            "游戏娱乐",
            feature=tarot,
            command=command_item,
        )

        ok, message = asyncio.run(
            feature_hierarchy.set_entry_enabled(
                manager,
                group,
                SimpleNamespace(self_id=99),
                entry,
                True,
            )
        )

        assert not ok
        assert "请先开启分类" in message
        assert not feature_hierarchy.entry_enabled(
            group,
            manager,
            entry,
        )
    finally:
        db.conn.close()


def test_parameter_argument_shapes_are_checked_before_execution():
    assert inspect_argument(command("设置限频", "x", need_arg=True), "5") == "valid"
    assert inspect_argument(command("设置限频", "x", need_arg=True), "五") == "invalid"
    assert inspect_argument(
        command("购买种子", "x", need_arg=True),
        "牧草 3",
    ) == "valid"
    assert inspect_argument(
        command("购买种子", "x", need_arg=True),
        "牧草",
    ) == "invalid"


def test_all_parameter_examples_are_concrete_commands():
    assert COMMAND_EXAMPLES
    assert all(
        "<参数>" not in example
        and not example.endswith("示例")
        for example in COMMAND_EXAMPLES.values()
    )
    assert inspect_argument(
        command("土地升级", "x", need_arg=True),
        "2 条件",
    ) == "valid"
    assert inspect_argument(
        command("土地升级", "x", need_arg=True),
        "二号 条件",
    ) == "invalid"


def test_invalid_menu_argument_sends_module_help(monkeypatch, tmp_path):
    from src.services import help_navigation

    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        manager = Manager()
        group = SimpleNamespace(
            db=db,
            group_id=123,
            self_id=99,
            send_msg=lambda *_: None,
        )
        service = SimpleNamespace(
            _should_prompt_for_arg=lambda _: False,
        )
        buy = command("购买种子", "buy_seed", need_arg=True)
        sent = []

        async def send_help(manager, group, event, feature, *, command=None):
            sent.append((feature.key, command.handler_name))
            return True

        monkeypatch.setattr(
            help_navigation,
            "send_feature_help_record",
            send_help,
        )
        result = asyncio.run(
            prepare_argument(
                manager,
                group,
                SimpleNamespace(self_id=99),
                service,
                buy,
                Message("牧草"),
                Services.Farm,
            )
        )

        assert result is None
        assert sent == [("farm", "buy_seed")]
    finally:
        db.conn.close()


def test_missing_argument_is_collected_by_followup(monkeypatch, tmp_path):
    from src.services import menu_navigation

    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        manager = Manager()
        prompts = []

        async def send_msg(value):
            prompts.append(str(value))

        group = SimpleNamespace(
            db=db,
            group_id=123,
            self_id=99,
            send_msg=send_msg,
        )
        service = SimpleNamespace(
            _should_prompt_for_arg=lambda _: True,
        )
        buy = command("购买种子", "buy_seed", need_arg=True)
        selected = SimpleNamespace(
            get_message=lambda: Message("牧草 3"),
        )

        async def wait(*args, **kwargs):
            return selected

        monkeypatch.setattr(
            menu_navigation,
            "wait_menu_event",
            wait,
        )
        result = asyncio.run(
            prepare_argument(
                manager,
                group,
                SimpleNamespace(self_id=99),
                service,
                buy,
                Message(""),
                Services.Farm,
            )
        )

        assert result.extract_plain_text() == "牧草 3"
        assert prompts and "购买种子" in prompts[0]
    finally:
        db.conn.close()
