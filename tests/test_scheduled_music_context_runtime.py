import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.schedule import ScheduleService
from src.services._ai.tool_execution import ToolExecutionMixin
from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin


def test_scheduling_keeps_explicit_group_and_user_ids_in_preparation_context():
    captured = []
    async def create(**kwargs):
        captured.append(kwargs)
        return {"success": True}
    service = SimpleNamespace(_create_tool_schedule=create)
    result = asyncio.run(ScheduleService.schedule_tool_call(service, user_id=7, group_id=1034063784, tool_name="multincm_get_song_url", tool_arguments={"song_id": 442631}, time="2099-01-01 12:00", self_id=346241182))
    assert result["success"]
    assert captured[0]["context"]["group_id"] == 1034063784
    assert captured[0]["context"]["user_id"] == 7
    assert captured[0]["context"]["self_id"] == 346241182


def test_runtime_time_uses_shanghai_even_when_server_uses_utc(monkeypatch):
    import src.services._ai.api_runtime as api
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            instant = datetime(2026, 11, 15, 20, 13, tzinfo=timezone.utc)
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
    monkeypatch.setattr(api, "datetime", Clock)
    text = AIAssistantApiRuntimeMixin()._build_runtime_time_context()
    assert "2026-11-16 04:13" in text
    assert "+08:00" in text or "Asia/Shanghai" in text


def test_future_validation_and_expiry_use_same_business_timezone(monkeypatch):
    import src.services.schedule as schedule
    from src.support.scheduled_tasks import is_expired_once_schedule
    instant = datetime(2026, 11, 15, 20, 13, tzinfo=timezone.utc)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)
    monkeypatch.setattr(schedule, "datetime", Clock)
    service = object.__new__(ScheduleService)
    assert service._validate_future_once_schedule("once", "2026-11-16 04:15")[0]
    assert not service._validate_future_once_schedule("once", "2026-11-15 20:15")[0]
    assert is_expired_once_schedule("once", "2026-11-16 04:12", now=instant)
    assert not is_expired_once_schedule("once", "2026-11-16 04:15", now=instant)


@pytest.mark.parametrize("song_id", [442631, 99])
def test_actual_id_and_out_of_range_id_are_not_reinterpreted(song_id):
    args = {"tool_name": "multincm_get_song_url", "tool_arguments": {"song_id": song_id}}
    assert ToolExecutionMixin._resolve_scheduled_music_selection(args, {"_music_search_results": [{"id": 442631}]}) is args


@pytest.mark.parametrize("reverse", [False, True])
def test_same_round_search_selection_is_frozen_as_real_song_id(monkeypatch, reverse):
    import src.services._ai.tool_execution as execution
    calls = []
    async def execute(name, args, context):
        calls.append((name, args))
        if name == "multincm_search_song":
            return {"success": True, "data": {"results": [{"id": 442631, "name": "Successful Navigation"}]}}
        assert args["tool_arguments"]["song_id"] == 442631
        return {"success": True, "message": "已创建"}
    monkeypatch.setattr(execution.tool_registry, "execute_tool", execute)
    class Runtime(ToolExecutionMixin):
        def __init__(self): self.msg_list = []
        def add_messages(self, records): self.msg_list.extend(records)
        async def send_text(self, text): pytest.fail(text)
    def call(name, args):
        return SimpleNamespace(id=name, function=SimpleNamespace(name=name, arguments=json.dumps(args)))
    items = [call("multincm_search_song", {"keyword": "倉本裕基 Successful Navigation"}), call("schedule_tool_call", {"tool_name": "multincm_get_song_url", "tool_arguments": {"song_id": 1}})]
    if reverse: items.reverse()
    runtime = Runtime()
    result = asyncio.run(runtime._execute_tool_calls(SimpleNamespace(content="", tool_calls=items), {}))
    assert not result["any_failed"]
    assert [name for name, _ in calls] == ["multincm_search_song", "schedule_tool_call"]
    saved = next(item for item in runtime.msg_list[0]["tool_calls"] if item["function"]["name"] == "schedule_tool_call")
    assert json.loads(saved["function"]["arguments"])["tool_arguments"]["song_id"] == 442631
