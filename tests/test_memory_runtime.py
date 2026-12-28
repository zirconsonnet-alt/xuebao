import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai.model_requests import ModelRun, model_run
from src.services._memory import history_runtime, runtime as memory_runtime
from src.services._memory.sqlite_store import SQLiteLangGraphStore


@pytest.fixture
def memory_runtime_fixture(tmp_path, monkeypatch):
    database = memory_runtime.MemoryDatabase(tmp_path / "memory.db")
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    monkeypatch.setattr(memory_runtime, "_memory_db", database)
    monkeypatch.setattr(memory_runtime, "_memory_store", store)
    yield database, store
    database.close()
    store.close()


def context(*, group_id=123, user_id=7, self_id=99, message_id=100):
    return {
        "group_id": group_id,
        "user_id": user_id,
        "self_id": self_id,
        "message_id": message_id,
    }


def test_langgraph_sqlite_store_put_search_delete_and_namespace(tmp_path):
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    try:
        store.put(("mem", "g1"), "a", {"content": "喜欢咖啡", "kind": "preference"})
        store.put(("mem", "g2"), "b", {"content": "喜欢茶", "kind": "preference"})
        assert store.get(("mem", "g1"), "a").value["content"] == "喜欢咖啡"
        result = store.search(("mem", "g1"), query="咖啡", limit=10)
        assert [item.key for item in result] == ["a"]
        store.delete(("mem", "g1"), "a")
        assert store.get(("mem", "g1"), "a") is None
        assert ("mem", "g2") in store.list_namespaces(prefix=("mem",))
    finally:
        store.close()


def test_long_term_memory_is_isolated_by_scope_and_supports_correct_forget(memory_runtime_fixture):
    group_context = context(group_id=123)
    private_context = context(group_id=0)

    async def run():
        remembered = await memory_runtime.remember_memory(
            "用户喜欢在晚上听钢琴。",
            "preference",
            7,
            group_context,
        )
        searched_group = await memory_runtime.search_memories("钢琴", 5, group_context)
        searched_private = await memory_runtime.search_memories("钢琴", 5, private_context)
        memory_id = remembered["data"]["memory_id"]
        updated = await memory_runtime.update_memory(memory_id, "用户喜欢在晚上听弦乐。", group_context)
        forgotten = await memory_runtime.forget_memory(memory_id, group_context)
        return remembered, searched_group, searched_private, updated, forgotten

    remembered, searched_group, searched_private, updated, forgotten = asyncio.run(run())
    assert remembered["success"]
    assert len(searched_group["data"]["results"]) == 1
    assert searched_private["data"]["results"] == []
    assert "弦乐" in updated["data"]["content"]
    assert forgotten["success"]


def test_game_identity_is_rejected_as_long_term_memory(memory_runtime_fixture):
    result = asyncio.run(memory_runtime.remember_memory(
        "本局我的身份是狼人",
        "fact",
        7,
        context(),
    ))
    assert not result["success"]
    assert "游戏身份" in result["message"]


def test_summary_injection_has_summary_and_memory_marker(memory_runtime_fixture):
    database, _store = memory_runtime_fixture
    database.save_summary("99", "group", "123", "用户之前讨论过钢琴练习。", "10")
    assistant = SimpleNamespace(
        server_type="group",
        server_id=123,
        _runtime_bot_self_id="99",
    )
    msg_list = [{"role": "system", "content": "原系统"}]
    result = memory_runtime.inject_memory_messages(msg_list, assistant, "继续刚才的话题")
    assert result["summary"]
    assert any(str(item["content"]).startswith("[雪豹参与经历摘要") for item in msg_list)


def test_summary_maintenance_budget_counts_failed_attempts(
    memory_runtime_fixture,
    monkeypatch,
):
    database, _store = memory_runtime_fixture
    assistant = SimpleNamespace(
        server_type="group",
        server_id=123,
        _runtime_bot_self_id="99",
        model="deepseek-chat",
    )
    database.save_summary("99", "group", "123", "旧摘要", "9")
    memory_runtime.record_participation(
        assistant,
        text="待保留的参与记录",
        reply="等待压缩",
        message_id=9,
    )
    calls = {"count": 0}

    async def failing(*args, **kwargs):
        calls["count"] += 1
        raise RuntimeError("summary failed")

    monkeypatch.setattr(memory_runtime, "summarize_records", failing)
    records = [{"message_id": 10, "text": "word " * 5999, "reply": ""}]
    for _ in range(5):
        asyncio.run(memory_runtime.maybe_update_summary(
            assistant=assistant,
            db=None,
            records=records,
            current_text="普通文字，不依赖关键词",
            continuity=True,
            background_insufficient=True,
        ))
    assert calls["count"] == 4
    assert database.get_summary("99", "group", "123")["summary"] == "旧摘要"
    assert database.get_summary_inputs("99", "group", "123")[0]["text"] == "待保留的参与记录"


def test_summary_maintenance_account_limit_blocks_without_model_call(
    memory_runtime_fixture,
    monkeypatch,
):
    database, _store = memory_runtime_fixture
    for group_id in range(100, 105):
        for _ in range(memory_runtime.SUMMARY_SCOPE_DAILY_LIMIT):
            assert database.reserve_maintenance("99", "group", str(group_id))
    calls = {"count": 0}

    async def summarize(*args, **kwargs):
        calls["count"] += 1
        return {"summary": "不应生成"}, SimpleNamespace(prompt_tokens=1, completion_tokens=1)

    monkeypatch.setattr(memory_runtime, "summarize_records", summarize)
    assistant = SimpleNamespace(
        server_type="group",
        server_id=123,
        _runtime_bot_self_id="99",
        model="deepseek-chat",
    )
    result = asyncio.run(memory_runtime.maybe_update_summary(
        assistant=assistant,
        db=None,
        records=[{"message_id": 1, "text": "word " * 5999, "reply": ""}],
        current_text="普通文字",
        continuity=True,
        background_insufficient=True,
    ))
    assert result is None
    assert calls["count"] == 0


def test_memory_usage_capture_task_is_isolated_by_scope_and_finishes_once(tmp_path, monkeypatch):
    from datetime import datetime

    from src.support.model_cost import BudgetExceeded, CostLedger
    from src.support.timezone import BOT_TIMEZONE

    monkeypatch.setenv("XUEBAO_BUDGET_ENFORCE", "1")
    monkeypatch.setenv("XUEBAO_BUDGET_TASK_MEMORY", ".00004")
    monkeypatch.setenv(
        "XUEBAO_PRICE_HOLIDAYS",
        datetime.now(BOT_TIMEZONE).date().isoformat(),
    )

    class StateDB:
        def get_service_state_entry(self, *_args):
            return None

        def upsert_service_state_entry(self, *_args):
            return None

    ledger = CostLedger(tmp_path)
    state = SimpleNamespace(
        self_id=99,
        group_id=123,
        day=lambda: "2026-12-28",
        db=StateDB(),
    )
    assistant = SimpleNamespace(
        _conversation_state=state,
        server_type="group",
        server_id=123,
        _runtime_bot_self_id="99",
        model="deepseek-flash",
    )
    user_run = ModelRun(None, "normal")
    user_run.ledger = ledger
    with model_run(user_run):
        group = memory_runtime._UsageCapture(
            assistant, scope_type="group", scope_id="123",
        )
        other_group = memory_runtime._UsageCapture(
            assistant, scope_type="group", scope_id="456",
        )
        private = memory_runtime._UsageCapture(
            assistant, scope_type="private", scope_id="7",
        )
    assert len({group.run.task_id, other_group.run.task_id, private.run.task_id}) == 3
    assert "group:123" in group.run.task_id
    assert "group:456" in other_group.run.task_id
    assert "private:7" in private.run.task_id

    group.run.before()
    attempt = ledger.reserve(
        group.run,
        "deepseek-flash",
        "memory",
        (10, 5),
        metrics={"stage": "summary"},
    )
    with pytest.raises(BudgetExceeded):
        ledger.reserve(
            group.run,
            "deepseek-flash",
            "memory",
            (10, 5),
            metrics={"stage": "summary"},
        )
    other_attempt = ledger.reserve(
        other_group.run,
        "deepseek-flash",
        "memory",
        (10, 5),
        metrics={"stage": "summary"},
    )
    assert other_attempt
    ledger.settle(
        attempt,
        SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=5,
            prompt_cache_hit_tokens=None,
        ),
    )
    group.finish(delivered=True)
    group.finish(delivered=False)
    with ledger.connection() as db:
        row = db.execute(
            "SELECT task,delivered FROM attempts WHERE task=?",
            (group.run.task_id,),
        ).fetchone()
    assert tuple(row) == (group.run.task_id, 1)


def test_summary_finishes_capture_after_persist_and_on_failure(
    memory_runtime_fixture,
    monkeypatch,
):
    _database, _store = memory_runtime_fixture
    finished = {"123": [], "456": []}

    async def summarize(*_args, **kwargs):
        scope_id = kwargs["scope_id"]
        capture = SimpleNamespace(
            prompt_tokens=10,
            completion_tokens=5,
            finish=lambda *, delivered: finished[scope_id].append(delivered),
        )
        summary = "摘要完成" if scope_id == "123" else ""
        return {"summary": summary}, capture

    monkeypatch.setattr(memory_runtime, "summarize_records", summarize)
    for scope_id in ("123", "456"):
        assistant = SimpleNamespace(
            server_type="group",
            server_id=int(scope_id),
            _runtime_bot_self_id="99",
            model="deepseek-flash",
        )
        result = asyncio.run(memory_runtime.maybe_update_summary(
            assistant=assistant,
            db=None,
            records=[{"message_id": int(scope_id), "text": "word " * 6000, "reply": ""}],
            current_text="普通文字",
            continuity=True,
            background_insufficient=True,
        ))
        assert bool(result) is (scope_id == "123")
    assert finished == {"123": [True], "456": [False]}


def test_summary_input_and_output_limits_keep_newest_records(
    memory_runtime_fixture,
    monkeypatch,
):
    database, _store = memory_runtime_fixture
    database.save_summary("99", "group", "123", "summary " * 200, "9")
    assistant = SimpleNamespace(
        server_type="group",
        server_id=123,
        _runtime_bot_self_id="99",
        model="deepseek-chat",
    )
    captured = {}

    async def summarize(existing_summary, messages, assistant, *, scope_type="private"):
        captured["messages"] = messages
        captured["existing_summary"] = existing_summary
        return {"summary": "新" * 1800}, SimpleNamespace(prompt_tokens=100, completion_tokens=20)

    monkeypatch.setattr(memory_runtime, "summarize_records", summarize)
    records = [
        {"message_id": index, "text": "word " * 3000, "reply": ""}
        for index in range(100, 110)
    ]
    result = asyncio.run(memory_runtime.maybe_update_summary(
        assistant=assistant,
        db=None,
        records=records,
        current_text="普通文字",
        continuity=True,
        background_insufficient=True,
    ))
    assert result and memory_runtime.count_tokens(result) <= memory_runtime.SUMMARY_TOKEN_LIMIT
    assert len(captured["messages"]) < len(records)
    estimated = (
        memory_runtime.count_tokens(
            memory_runtime._summary_instructions("group", captured["existing_summary"]),
        )
        + sum(
            memory_runtime.count_tokens(message.content) + 8
            for message in captured["messages"]
        )
        + memory_runtime.SUMMARY_EXTRACTOR_OVERHEAD_TOKENS
    )
    assert estimated <= memory_runtime.SUMMARY_INPUT_TOKEN_LIMIT


def test_summary_success_keeps_input_appended_while_model_is_running(
    memory_runtime_fixture,
    monkeypatch,
):
    database, _store = memory_runtime_fixture
    for message_id in range(1, 9):
        database.append_summary_input(
            "99", "group", "123", "word " * 850, "", message_id,
        )
    assistant = SimpleNamespace(
        server_type="group",
        server_id=123,
        _runtime_bot_self_id="99",
        model="deepseek-chat",
    )

    async def summarize(*args, **kwargs):
        database.append_summary_input(
            "99", "group", "123", "并发新增", "尚未压缩", 99,
        )
        return {"summary": "已合并旧记录"}, SimpleNamespace(prompt_tokens=100, completion_tokens=20)

    monkeypatch.setattr(memory_runtime, "summarize_records", summarize)
    result = asyncio.run(memory_runtime.maybe_update_summary(
        assistant=assistant,
        db=None,
        records=[],
        current_text="普通文字",
        continuity=True,
        background_insufficient=True,
    ))
    assert result == "已合并旧记录"
    rows = database.get_summary_inputs("99", "group", "123")
    assert [(row["message_id"], row["text"], row["reply"]) for row in rows] == [
        ("99", "并发新增", "尚未压缩"),
    ]


def test_history_search_returns_source_coverage_and_budget(monkeypatch):
    async def records(*args, **kwargs):
        return ([{
            "message_id": "10",
            "database_id": 10,
            "user_id": "7",
            "time": "2026-11-18T10:00:00+08:00",
            "text": "上午讨论过钢琴。",
            "source": "chatrecorder",
        }], False)

    monkeypatch.setattr(history_runtime, "_query_chatrecorder", records)
    state = SimpleNamespace(self_id=99)
    run = ModelRun(state, "normal")
    async def execute():
        with model_run(run):
            return await history_runtime.search_chat_history(
                history_runtime.SearchHistoryInput(keyword="钢琴"),
                context(),
            )
    result = asyncio.run(execute())
    assert result["success"]
    assert result["data"]["source"] == "chatrecorder"
    assert result["data"]["coverage"]["keyword"] == "钢琴"
    assert result["data"]["tokens"] <= history_runtime.HISTORY_RESULT_TOKEN_LIMIT


def test_cursor_failure_is_not_silently_downgraded_to_recent_messages(monkeypatch):
    async def failing_recorder(*args, **kwargs):
        raise RuntimeError("cursor invalid")

    async def napcat(*args, **kwargs):
        return [], False, "NapCat cursor invalid"

    monkeypatch.setattr(history_runtime, "_query_chatrecorder", failing_recorder)
    monkeypatch.setattr(history_runtime, "_query_napcat", napcat)
    result = asyncio.run(history_runtime.search_chat_history(
        history_runtime.SearchHistoryInput(cursor_time="2026-11-18T10:00:00+08:00", cursor_id=10),
        context(),
    ))
    assert result["data"]["source"] == "napcat"
    assert result["data"]["complete"] is False
    assert "cursor" in result["data"]["gap"]


def test_participation_ledger_is_cleared_only_after_successful_summary(
    memory_runtime_fixture,
    monkeypatch,
):
    database, _store = memory_runtime_fixture
    assistant = SimpleNamespace(
        server_type="group",
        server_id=123,
        _runtime_bot_self_id="99",
        model="deepseek-chat",
    )
    long_text = "参与记录" * 1200
    memory_runtime.record_participation(
        assistant,
        text=long_text,
        reply=long_text,
        message_id=88,
    )
    assert database.get_summary_inputs("99", "group", "123")

    async def summarize(*args, **kwargs):
        capture = SimpleNamespace(prompt_tokens=100, completion_tokens=20)
        return {"summary": "保留的参与经历摘要"}, capture

    monkeypatch.setattr(memory_runtime, "summarize_records", summarize)
    result = asyncio.run(memory_runtime.maybe_update_summary(
        assistant=assistant,
        db=None,
        records=[],
        current_text="普通文字",
        continuity=True,
        background_insufficient=True,
    ))
    assert result == "保留的参与经历摘要"
    assert database.get_summary("99", "group", "123")["summary"] == result
    assert database.get_summary_inputs("99", "group", "123") == []


def test_native_command_success_is_recorded_but_failed_command_is_not(
    memory_runtime_fixture,
):
    from nonebot.adapters.onebot.v11 import Message

    database, _store = memory_runtime_fixture

    class DB:
        @staticmethod
        def get_service_state_entry(*args):
            return None

    service = SimpleNamespace(group=SimpleNamespace(db=DB()))
    event = SimpleNamespace(
        self_id=99,
        group_id=123,
        user_id=7,
        message_id=91,
        get_message=lambda: Message("签到"),
    )
    memory_runtime.record_native_participation(
        service,
        event,
        "sign_in",
        {"status": True, "message": "签到成功。"},
        label="签到",
    )
    memory_runtime.record_native_participation(
        service,
        event,
        "sign_in",
        {"status": False, "error": "权限不足"},
        label="签到",
    )
    rows = database.get_summary_inputs("99", "group", "123")
    assert len(rows) == 1
    assert rows[0]["text"] == "签到"
    assert rows[0]["reply"] == "签到成功。"


def test_history_cursor_is_returned_and_duplicate_results_are_removed(monkeypatch):
    record = {
        "message_id": "10",
        "database_id": 10,
        "user_id": "7",
        "time": "2026-11-18T10:00:00+08:00",
        "text": "上午讨论过钢琴。",
        "source": "chatrecorder",
    }

    async def records(*args, **kwargs):
        return ([dict(record)], False)

    monkeypatch.setattr(history_runtime, "_query_chatrecorder", records)
    state = SimpleNamespace(self_id=99)
    run = ModelRun(state, "normal")

    async def execute():
        with model_run(run):
            first = await history_runtime.search_chat_history(
                history_runtime.SearchHistoryInput(keyword="钢琴"),
                context(),
            )
            second = await history_runtime.search_chat_history(
                history_runtime.SearchHistoryInput(keyword="钢琴"),
                context(),
            )
            return first, second

    first, second = asyncio.run(execute())
    assert first["data"]["records"]
    assert first["data"]["next_cursor"]["cursor_id"] == 10
    assert second["data"]["records"] == []


def test_invalid_history_time_is_not_silently_treated_as_recent():
    result = asyncio.run(history_runtime.search_chat_history(
        history_runtime.SearchHistoryInput(start_time="昨天下午"),
        context(),
    ))
    assert result["success"] is False
    assert "start_time" in result["message"]
