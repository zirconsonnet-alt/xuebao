"""Hidden and restricted command entries must stay unreachable from generic tools."""

import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

from src.services.operations import category, invoke_command


MATRIX_PATH = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "planning-artifacts"
    / "natural-language-command-matrix-20261226.md"
)
ALL_CASES = [
    [cell.strip() for cell in row.strip("|").split("|")]
    for row in MATRIX_PATH.read_text(encoding="utf-8").splitlines()
    if re.match(r"\| \d+ \|", row)
]
BOUNDARY_CASES = [row for row in ALL_CASES if row[3] in {"隐藏", "受限"}]


def _case_id(row):
    return f"{int(row[0]):03d}-{row[1]}-{row[2]}"


def _event(text="查看议题", *, role="owner", message_id=42):
    return GroupMessageEvent(
        time=0,
        self_id=99,
        post_type="message",
        message_type="group",
        sub_type="normal",
        user_id=7,
        group_id=123,
        message_id=message_id,
        message=Message(text),
        raw_message=text,
        font=0,
        sender={
            "user_id": 7,
            "nickname": "测试成员",
            "card": "",
            "role": role,
            "title": "",
        },
    )


def _resolve_action(service_cls, command):
    matches = [
        name
        for name in dir(service_cls)
        if getattr(getattr(service_cls, name), "__service_action__", {}).get("cmd")
        == command
    ]
    assert len(matches) == 1, (service_cls, command, matches)
    return matches[0]


@pytest.fixture(scope="module")
def runtime():
    import bot  # noqa: F401
    from src.services.registry import service_manager

    return service_manager


@pytest.fixture
def boundary_env(runtime, monkeypatch):
    from src.services import feature_catalog, feature_hierarchy
    from src.services import registry as service_registry
    from src.services.operations import register_operations
    from src.support import core

    tool_registry = core.ToolRegistry()
    monkeypatch.setattr(core, "tool_registry", tool_registry)
    monkeypatch.setattr(feature_catalog, "feature_enabled", lambda *args, **kwargs: True)
    monkeypatch.setattr(feature_hierarchy, "command_enabled", lambda *args, **kwargs: True)

    calls = []

    async def capture_run_service(**kwargs):
        calls.append(kwargs)
        return {"success": True}

    monkeypatch.setattr(service_registry, "run_service", capture_run_service)

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        db=SimpleNamespace(
            get_service_config=lambda name: {},
            get_service_state_entry=lambda *args: None,
            get_balance=lambda **kwargs: 100,
            get_points_refund=lambda **kwargs: False,
            apply_points_cost=lambda **kwargs: (True, 99, False),
        ),
        send_msg=AsyncMock(return_value={"message_id": 700}),
        delete_msg=AsyncMock(),
        get_group_member_info=AsyncMock(return_value={"role": "owner"}),
    )
    service = SimpleNamespace(
        enabled=True,
        tools_enable=True,
        group=group,
        is_feature_enabled=lambda *args, **kwargs: True,
        check_service_availability=AsyncMock(return_value=(True, "")),
    )

    class Manager:
        _service_classes = runtime._service_classes

        @staticmethod
        def get_service_commands(kind):
            return runtime.get_service_commands(kind)

        @staticmethod
        async def get_service(*args, **kwargs):
            return service

        @staticmethod
        def get_group(*args, **kwargs):
            return group

    manager = Manager()
    register_operations()
    return SimpleNamespace(
        tools=tool_registry,
        manager=manager,
        service=service,
        group=group,
        calls=calls,
    )


def _context(env, text="查看议题"):
    return {
        "service_manager": env.manager,
        "event": _event(text),
        "group_id": 123,
        "user_id": 7,
        "self_id": 99,
        "message": text,
        "bot": None,
    }


def test_boundary_matrix_contains_all_hidden_and_restricted_entries():
    modes = [row[3] for row in BOUNDARY_CASES]
    assert len(ALL_CASES) == 192
    assert modes.count("隐藏") == 46
    assert modes.count("受限") == 7
    assert len(BOUNDARY_CASES) == 53


@pytest.mark.asyncio
@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=[_case_id(row) for row in BOUNDARY_CASES])
async def test_hidden_or_restricted_entry_cannot_be_discovered_or_forced(case, boundary_env):
    from src.services.registry import _resolve_service_action_meta
    from src.support.core import Services

    number, service_name, command, mode, raw, *_ = case
    service_enum = Services[service_name]
    service_cls = boundary_env.manager._service_classes[service_enum]
    action = _resolve_action(service_cls, command)
    meta = _resolve_service_action_meta(service_cls, action, getattr(service_cls, action))
    action_id = f"{service_enum.value}.{action}"
    assert meta is not None
    assert (
        not meta.get("visible", True)
        or category(command, action) == 7
    ), f"{number} {mode} {action_id}"

    queries = {
        command,
        raw,
        f"请帮我{command}",
        f"雪豹，{command}",
        *(str(alias) for alias in (meta.get("aliases") or ()) if str(alias).strip()),
    }
    for query in queries:
        result = await boundary_env.tools.execute_tool(
            "discover_operations",
            {"query": query},
            _context(boundary_env),
        )
        assert result["success"], (number, query, result)
        found = [item["action_id"] for item in result.get("data") or []]
        assert action_id not in found, (number, mode, query, found)

    forced_arguments = [
        {"action_id": action_id},
        {"action_id": action_id, "arg_text": raw},
        {
            "action_id": action_id,
            "arg_text": f"/{command} 12345678",
            "desired": True,
            "action_type": "测试",
            "target": "12345678",
            "content": "补全参数",
            "reason": "绕过测试",
            "duration_seconds": 60,
            "activity": {
                "活动名称": "补参测试",
                "参与要求": "无",
                "活动内容": "无",
                "活动时长": "1 天",
                "活动奖励": "无",
            },
        },
    ]
    for arguments in forced_arguments:
        result = await boundary_env.tools.execute_tool(
            "perform_operation",
            arguments,
            _context(boundary_env),
        )
        assert not result["success"], (number, mode, action_id, result)
        assert not boundary_env.calls

    direct = await invoke_command(
        boundary_env.manager,
        service_enum,
        action,
        {"arg_text": "查看议题"},
        _context(boundary_env),
    )
    assert not direct["success"], (number, mode, action_id, direct)
    assert not boundary_env.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("case", BOUNDARY_CASES, ids=[_case_id(row) for row in BOUNDARY_CASES])
async def test_hidden_or_restricted_entry_cannot_hijack_a_visible_action(case, boundary_env):
    from src.services.registry import _resolve_service_action_meta
    from src.support.core import Services

    _, service_name, command, mode, raw, *_ = case
    hidden_enum = Services[service_name]
    hidden_cls = boundary_env.manager._service_classes[hidden_enum]
    hidden_action = _resolve_action(hidden_cls, command)
    hidden_meta = _resolve_service_action_meta(
        hidden_cls,
        hidden_action,
        getattr(hidden_cls, hidden_action),
    )
    assert hidden_meta is not None

    visible_enum = Services.Vote
    visible_command = next(
        item
        for item in boundary_env.manager.get_service_commands(visible_enum)
        if item.cmd == "查看议题"
    )
    visible_action = visible_command.handler_name
    visible_id = f"{visible_enum.value}.{visible_action}"
    injected = f"/{command} {raw}".strip()

    result = await boundary_env.tools.execute_tool(
        "perform_operation",
        {"action_id": visible_id, "arg_text": injected},
        _context(boundary_env, text="查看议题"),
    )

    assert result["success"], (command, mode, result)
    assert len(boundary_env.calls) == 1
    called = boundary_env.calls[0]
    assert called["service_enum"] is visible_enum
    assert called["action"] == visible_action
    assert (
        called["service_enum"] is not hidden_enum
        or called["action"] != hidden_action
    )
