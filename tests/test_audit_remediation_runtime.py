"""审计发现的跨层回归：参数保护、私聊范围、确认状态、命令结果与结果契约。"""

import asyncio
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_list_reminders_only_returns_task_summary_fields():
    from src.services.schedule import ScheduleService

    service = object.__new__(ScheduleService)
    service._config = {"enabled": True}
    service._list_scheduler_tasks = lambda: {
        "job1": {
            "task_id": "job1",
            "task_type": "daily",
            "schedule": "08:00",
            "description": "喝水提醒",
            "enabled": True,
            "tool_name": "wordcloud_wordcloud_today",
            "tool_args": {"secret": "do-not-leak"},
            "context_snapshot": {"token": "secret-token"},
            "last_result": {"raw": "secret-result"},
        }
    }
    result = asyncio.run(ScheduleService.list_reminders(service, user_id=7, group_id=123))
    assert result["success"] is True
    assert result["data"]["tasks"] == [{
        "task_id": "job1",
        "task_name": "喝水提醒",
        "task_type": "daily",
        "schedule": "08:00",
        "enabled": True,
        "kind": "tool",
        "tool_name": "wordcloud_wordcloud_today",
    }]
    assert "do-not-leak" not in str(result) and "secret-token" not in str(result)


def test_bilibili_search_cache_is_scoped_per_member(monkeypatch):
    from src.services import resolver as resolver_module

    resolver_module._BILIBILI_SEARCH_CACHE.clear()
    try:
        resolver_module._BILIBILI_SEARCH_CACHE[resolver_module._bilibili_cache_key(123, 7)] = (
            resolver_module.time.time() + 60,
            ({"bvid": "BVmember7"},),
        )
        resolver_module._BILIBILI_SEARCH_CACHE[resolver_module._bilibili_cache_key(123, 8)] = (
            resolver_module.time.time() + 60,
            ({"bvid": "BVmember8"},),
        )
        assert resolver_module._cached_bilibili_search(123, 7)[0]["bvid"] == "BVmember7"
        assert resolver_module._cached_bilibili_search(123, 8)[0]["bvid"] == "BVmember8"
    finally:
        resolver_module._BILIBILI_SEARCH_CACHE.clear()


def test_suno_upload_success_is_not_reverted_when_notification_fails(tmp_path):
    import bot  # noqa: F401

    suno_module = importlib.import_module("src.services.suno")
    service = suno_module.SunoService.__new__(suno_module.SunoService)

    async def failing_send(message):
        raise RuntimeError("notification send failed")

    service.group = SimpleNamespace(send_msg=failing_send)
    service._config = {"enabled": True}

    async def fake_download(item):
        path = tmp_path / "x.mp3"
        path.write_bytes(b"fake")
        return path, "夜色钢琴曲.mp3"

    service._download_ready_audio_file = fake_download
    service._write_mp3_artist_metadata = lambda path, item: None
    service._upload_generated_audio_file = lambda path, name: asyncio.sleep(0)
    result = asyncio.run(service._send_generation_result([{
        "id": "clip-1",
        "title": "夜色钢琴曲",
        "audio_url": "https://example.com/clip-1.mp3",
        "status": "complete",
        "model_name": "chirp-v3-5",
        "duration": 180,
    }]))
    assert result["uploaded"] is True
    assert result["notified"] is False
    assert result["file_name"] == "夜色钢琴曲.mp3"


def test_progress_tool_does_not_inject_current_message_id_into_target(monkeypatch):
    from src.support.core import ServiceBridge, ServiceToolMeta

    bridge = ServiceBridge()
    recorded = []

    class FakeVision:
        enabled = True

        async def progress(self, user_id, group_id, **kwargs):
            recorded.append(dict(kwargs))
            return {"success": True, "message": "ok"}

    bridge._service_manager = SimpleNamespace(get_service=lambda *args, **kwargs: _async_value(FakeVision()))
    bridge._service_tools["get_image_generation_progress"] = ServiceToolMeta(
        service_type="vision",
        method_name="progress",
        cmd="get_image_generation_progress",
        desc="progress",
        require_admin=False,
        require_owner=False,
        parameters={"type": "object", "properties": {}, "required": []},
    )
    context = {"group_id": 123, "user_id": 7, "self_id": 99, "message_id": 888}
    asyncio.run(bridge._execute_ai_tool_method("get_image_generation_progress", {}, context))
    assert "message_id" not in recorded[0]
    asyncio.run(bridge._execute_ai_tool_method("get_image_generation_progress", {"message_id": 55}, context))
    assert recorded[1]["message_id"] == 55


async def _async_value(value):
    return value


def test_memory_usage_capture_uses_independent_run_and_budget():
    from src.services._ai.model_requests import ModelRun, model_run
    from src.services._memory.runtime import _UsageCapture

    state = SimpleNamespace(day=lambda: "2026-12-28", self_id=99, group_id=123)
    user_run = ModelRun(state, "normal", "提问")
    user_run.ledger = SimpleNamespace()
    assistant = SimpleNamespace(_conversation_state=state, self_id=99, model="deepseek-flash")
    with model_run(user_run):
        capture = _UsageCapture(assistant)
        assert capture.run is not user_run
        assert capture.run.task_id.startswith("memory:")
        assert capture.run.execution is not user_run.execution
        capture.run.before()
        assert user_run.requests == 0
        assert capture.run.requests == 1


def test_media_cache_prunes_by_disk_count_after_restart(tmp_path, monkeypatch):
    from src.services._ai import group_state as group_state_module

    monkeypatch.setattr(group_state_module, "ensure_optional_write_allowed",
                        lambda *args, **kwargs: SimpleNamespace(allowed=True, message=""))
    monkeypatch.setattr(group_state_module, "cleanup_ai_media_cache", lambda **kwargs: None)

    class Cache(group_state_module.GroupStateMixin):
        MEDIA_CACHE_MAX_FILES = 3

        def __init__(self, path):
            self._media_cache_dir = path
            self._media_cache_files = []
            path.mkdir(parents=True, exist_ok=True)

        @staticmethod
        def _coerce_media_bytes(value):
            return bytes(value)

    cache_dir = tmp_path / "media_cache"
    cache = Cache(cache_dir)
    for index in range(5):
        cache.cache_media_bytes(bytes([index]), "image", suffix=".png")
    assert len(list(cache_dir.iterdir())) == 3
    # 模拟进程重启后内存列表为空，仍按磁盘实际文件数保持上限。
    restarted = Cache(cache_dir)
    restarted.cache_media_bytes(b"after-restart", "image", suffix=".png")
    assert len(list(cache_dir.iterdir())) == 3


def test_farm_pending_directory_survives_restart():
    import time
    from src.services.farm import peek_pending

    class DB:
        @staticmethod
        def list_service_state_entries(service, scope):
            assert (service, scope) == ("farm", "pending")
            return [{
                "entry_key": "99:123:7",
                "value": {
                    "saved_until": time.time() + 120,
                    "request_id": 55,
                    "proposal_id": 77,
                    "plan": {"steps": [{"action": "sell", "scope": "all", "count": 102}]},
                },
            }]

    rows = peek_pending(DB(), self_id=99, group_id=123, user_id=7)
    assert len(rows) == 1
    assert rows[0]["subject"] == "农场方案"
    assert rows[0]["receipt"] == 77 and rows[0]["request_message_id"] == 55
    assert "sell" in rows[0]["preview"] and rows[0]["expires_in"] > 0
