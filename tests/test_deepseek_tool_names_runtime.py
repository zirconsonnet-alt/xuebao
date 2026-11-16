import asyncio
from datetime import datetime
from pathlib import Path
import re
import sys
from types import ModuleType, SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.dialectlist import DialectlistService, RANK_TOOL_PERIODS, _get_time_range_by_type
from src.support.core import ServiceBridge, Services, tool_registry


@pytest.mark.parametrize("period,suffix", list(RANK_TOOL_PERIODS.items()))
def test_ascii_rank_tool_dispatches_original_period_and_preserves_command(monkeypatch, period, suffix):
    monkeypatch.setattr(tool_registry, "tools", {})
    now = datetime(2026, 11, 16, 2, 0)
    time_module = ModuleType("src.vendors.nonebot_plugin_dialectlist.time")
    time_module.get_datetime_now_with_timezone = lambda: now
    time_module.get_datetime_fromisoformat_with_timezone = datetime.fromisoformat
    monkeypatch.setitem(sys.modules, time_module.__name__, time_module)
    calls = []
    service = DialectlistService.__new__(DialectlistService)
    service._config = {"enabled": True}

    async def send_rank(**kwargs):
        calls.append(kwargs)

    service._send_rank = send_rank

    async def get_service(*_args):
        return service

    bridge = ServiceBridge()
    bridge.set_service_manager(SimpleNamespace(get_service=get_service))
    bridge._scan_service_class(DialectlistService, Services.Dialectlist)
    name = f"dialectlist_rank_{suffix}"
    assert re.fullmatch(r"[a-zA-Z0-9_-]+", name)
    assert bridge._service_tools[name].method_name == f"{period}B话榜"
    assert bridge._service_tools[name].cmd == f"{period}B话榜"
    result = asyncio.run(tool_registry.execute_tool(
        name, {"arg_text": "-k 测试"}, {"group_id": 123, "user_id": 456},
    ))
    assert result["success"], result
    assert len(calls) == 1
    assert calls[0]["keyword"] == "测试"
    assert (calls[0]["start"], calls[0]["stop"]) == _get_time_range_by_type(now, period)


def test_entire_registered_tool_schema_has_valid_unique_names():
    from src.services import load_internal_services
    from src.services._ai.tool_schema import ToolSchemaMixin
    from src.support.core import service_bridge

    load_internal_services()
    service_bridge.init_service_tools()
    schemas = ToolSchemaMixin()._get_openai_tools_schema(exclude_categories=[], tools_enable=True, context={})
    names = [item["function"]["name"] for item in schemas]
    assert len(names) >= 62
    assert len(names) == len(set(names))
    assert all(re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) for name in names)
    for suffix in RANK_TOOL_PERIODS.values():
        assert f"dialectlist_rank_{suffix}" in names
