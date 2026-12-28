from pathlib import Path
import asyncio
import sys
from types import SimpleNamespace


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import bot  # noqa: F401
import src.app as app_module


def test_iter_daily_release_group_ids_reads_env(monkeypatch) -> None:
    monkeypatch.setenv("DAILY_RELEASE_GROUP_IDS", "766072328, 123456, invalid, 766072328")

    assert app_module._iter_daily_release_group_ids() == [766072328, 123456]


def test_should_run_auto_organize_fallback_only_when_runtime_task_missing() -> None:
    enabled_service = SimpleNamespace(enabled=True, auto_organize_enabled=True)
    disabled_service = SimpleNamespace(enabled=True, auto_organize_enabled=False)

    assert app_module._should_run_auto_organize_fallback(enabled_service, None) is True
    assert (
        app_module._should_run_auto_organize_fallback(
            enabled_service,
            {"enabled": True},
        )
        is False
    )
    assert app_module._should_run_auto_organize_fallback(disabled_service, None) is False


def test_send_law_forward_chunks_retries_failed_batch(monkeypatch) -> None:
    sleeps = []
    calls = []
    failed_once = False

    async def fake_sleep(delay):
        sleeps.append(delay)

    async def send_chunk(chunk):
        nonlocal failed_once
        calls.append(chunk)
        if chunk == ["b"] and not failed_once:
            failed_once = True
            raise RuntimeError("temporary failure")

    monkeypatch.setattr(app_module.asyncio, "sleep", fake_sleep)

    asyncio.run(app_module._send_law_forward_chunks([["a"], ["b"]], send_chunk))

    assert calls == [["a"], ["b"], ["b"]]
    assert sleeps == [
        app_module.LAW_ORIGINAL_FORWARD_BATCH_DELAY_SECONDS,
        app_module.LAW_ORIGINAL_FORWARD_BATCH_DELAY_SECONDS,
    ]


def test_send_law_forward_chunks_reports_failed_batch(monkeypatch) -> None:
    async def fake_sleep(delay):
        pass

    async def send_chunk(chunk):
        raise RuntimeError("permanent failure")

    monkeypatch.setattr(app_module.asyncio, "sleep", fake_sleep)

    try:
        asyncio.run(app_module._send_law_forward_chunks([["a"], ["b"]], send_chunk))
    except app_module.LawOriginalForwardSendError as exc:
        assert exc.index == 1
        assert exc.total == 2
        assert isinstance(exc.original, RuntimeError)
    else:
        raise AssertionError("expected LawOriginalForwardSendError")


def test_account_groups_enumerates_cold_start_and_skips_invalid_groups(monkeypatch):
    class Bot:
        self_id = "20002"

        async def get_group_list(self):
            return [
                {"group_id": "123"},
                {"group_id": 0},
                {"group_id": "bad"},
                {},
                {"group_id": 456},
                {"group_id": 789},
            ]

    created = []

    def get_group(group_id, *, self_id=None):
        created.append((group_id, self_id))
        if group_id == 456:
            raise RuntimeError("损坏的群数据")
        return SimpleNamespace(group_id=group_id, self_id=self_id)

    monkeypatch.setattr(app_module.service_manager, "get_group", get_group)
    groups = asyncio.run(app_module._account_groups(Bot()))

    assert [(group.group_id, group.self_id) for group in groups] == [
        (123, "20002"),
        (789, "20002"),
    ]
    assert created == [(123, "20002"), (456, "20002"), (789, "20002")]


def test_periodic_group_scan_deduplicates_accounts_and_isolates_errors(monkeypatch):
    class Bot:
        def __init__(self, self_id, group_ids, *, fail_list=False):
            self.self_id = self_id
            self.group_ids = group_ids
            self.fail_list = fail_list

        async def get_group_list(self):
            if self.fail_list:
                raise RuntimeError("平台暂时不可用")
            return [{"group_id": group_id} for group_id in self.group_ids]

    bots = {
        "broken": Bot("10000", [], fail_list=True),
        "first": Bot("10001", [123, 456, 555]),
        "second": Bot("20002", [123, 456, 789]),
    }
    groups = {}

    def get_group(group_id, *, self_id=None):
        group = SimpleNamespace(group_id=group_id, self_id=self_id)
        groups[(group_id, self_id)] = group
        return group

    async def is_owner(bot, group):
        if bot.self_id == "10001" and group.group_id == 555:
            return False
        return True

    calls = []

    async def callback(bot, group):
        calls.append((bot.self_id, group.group_id))
        if bot.self_id == "10001" and group.group_id == 123:
            raise RuntimeError("单群巡检失败")

    monkeypatch.setattr(app_module, "get_bots", lambda: bots)
    monkeypatch.setattr(app_module.service_manager, "get_group", get_group)
    monkeypatch.setattr(app_module, "bot_is_group_owner", is_owner)

    asyncio.run(app_module._visit_groups(callback))

    assert calls == [
        ("10001", 123),
        ("10001", 456),
        ("20002", 123),
        ("20002", 789),
    ]
    assert set(groups) == {
        (123, "10001"),
        (456, "10001"),
        (555, "10001"),
        (123, "20002"),
        (456, "20002"),
        (789, "20002"),
    }
