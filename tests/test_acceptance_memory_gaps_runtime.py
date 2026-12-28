import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

from src.services import local_interactions
from src.services._memory import runtime
from src.services._memory.sqlite_store import SQLiteLangGraphStore
from src.services.natural_commands import RequestSubmission
from src.support.db import GroupDatabase
from src.support.timezone import BOT_TIMEZONE


class Assistant:
    server_type = "group"
    server_id = 123
    self_id = 99


def _event(text, *, user_id=7, group_id=123, self_id=99):
    return GroupMessageEvent(
        time=0,
        self_id=self_id,
        post_type="message",
        message_type="group",
        sub_type="normal",
        user_id=user_id,
        group_id=group_id,
        message_id=100,
        message=Message(text),
        raw_message=text,
        font=0,
        sender={
            "user_id": user_id,
            "nickname": "阿白",
            "card": "",
            "role": "member",
        },
    )


def _context(user_id=7, *, group_id=123, self_id=99, group_db=None):
    return {
        "self_id": self_id,
        "group_id": group_id,
        "user_id": user_id,
        "message_id": 100,
        "group_db": group_db,
    }


@pytest.fixture
def memory_env(tmp_path, monkeypatch):
    database = runtime.MemoryDatabase(tmp_path / "memory.db")
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    group_db = GroupDatabase(group_id=123, data_root=tmp_path)
    monkeypatch.setattr(runtime, "_memory_db", database)
    monkeypatch.setattr(runtime, "_memory_store", store)
    assistant = Assistant()
    assistant._conversation_state = SimpleNamespace(db=group_db, group_id=123)
    try:
        yield simple_ns(
            database=database,
            store=store,
            group_db=group_db,
            assistant=assistant,
            tmp_path=tmp_path,
        )
    finally:
        group_db.conn.close()
        store.close()
        database.close()


def simple_ns(**kwargs):
    return SimpleNamespace(**kwargs)


def _request_group(text, *, group, manager=None):
    manager = manager or SimpleNamespace(
        get_group=lambda group_id, **kwargs: group,
    )
    matcher = SimpleNamespace(stop_propagation=Mock())
    handled = asyncio.run(
        local_interactions.group_request(
            manager,
            SimpleNamespace(self_id=99),
            _event(text),
            matcher,
            submission=RequestSubmission(raw=text, text=text),
        )
    )
    return handled, matcher


def test_r58_temporary_preferences_expire_and_never_become_long_term_memory(
    memory_env, monkeypatch
):
    now = datetime(2026, 12, 28, 10, 0, tzinfo=BOT_TIMEZONE)
    monkeypatch.setattr(runtime, "_local_now", lambda: now)
    group = SimpleNamespace(
        group_id=123,
        db=memory_env.group_db,
        send_msg=AsyncMock(),
    )

    handled_once, once_matcher = _request_group("这次简短", group=group)
    handled_today, today_matcher = _request_group("今天别发图", group=group)

    assert handled_once and handled_today
    once_matcher.stop_propagation.assert_called_once()
    today_matcher.stop_propagation.assert_called_once()

    first = runtime.build_memory_context(
        memory_env.assistant, "解释一下刚才的问题", user_id=7
    )
    second = runtime.build_memory_context(
        memory_env.assistant, "继续正常回答", user_id=7
    )
    other_user = runtime.build_memory_context(
        memory_env.assistant, "解释问题", user_id=8
    )

    first_ephemeral = [
        item for item in first["memories"]
        if item.get("kind") == "temporary_preference"
    ]
    second_ephemeral = [
        item for item in second["memories"]
        if item.get("kind") == "temporary_preference"
    ]
    assert any(item["mode"] == "brief" for item in first_ephemeral)
    assert not any(item["mode"] == "brief" for item in second_ephemeral)
    assert any(item["mode"] == "no_image" for item in second_ephemeral)
    assert not any(
        item.get("kind") == "temporary_preference"
        for item in other_user["memories"]
    )

    memory_env.group_db.upsert_service_state_entry(
        "ai", "paused", "99:7", True
    )
    paused_memory = runtime.build_memory_context(
        memory_env.assistant, "继续正常回答", user_id=7
    )
    assert [
        item["mode"]
        for item in paused_memory["memories"]
        if item.get("kind") == "temporary_preference"
    ] == ["no_image"]

    monkeypatch.setattr(
        runtime, "_local_now", lambda: now + timedelta(days=1)
    )
    next_day = runtime.build_memory_context(
        memory_env.assistant, "新的一天", user_id=7
    )
    assert not any(
        item.get("kind") == "temporary_preference"
        for item in next_day["memories"]
    )
    persistent = memory_env.store.search(
        runtime.memory_namespace("99", "group", "123"),
        filter={"subject_user_id": 7},
        limit=100,
    )
    assert persistent == []


@pytest.mark.asyncio
async def test_r67_same_nickname_on_two_accounts_stays_isolated(memory_env):
    first = _context(7, group_db=memory_env.group_db)
    second = _context(8, group_db=memory_env.group_db)

    remembered_first = await runtime.remember_memory(
        "阿白这个账号喜欢钢琴", "preference", 7, first
    )
    remembered_second = await runtime.remember_memory(
        "阿白这个账号喜欢架子鼓", "preference", 8, second
    )
    searched_first = await runtime.search_memories("阿白", 10, first)
    searched_second = await runtime.search_memories("阿白", 10, second)

    assert remembered_first["success"] and remembered_second["success"]
    first_contents = [row["content"] for row in searched_first["data"]["results"]]
    second_contents = [row["content"] for row in searched_second["data"]["results"]]
    assert first_contents == ["阿白这个账号喜欢钢琴"]
    assert second_contents == ["阿白这个账号喜欢架子鼓"]
    assert remembered_first["data"]["subject_user_id"] == 7
    assert remembered_second["data"]["subject_user_id"] == 8


@pytest.mark.asyncio
async def test_r71_overview_separates_memory_observation_live_and_inference(
    memory_env, monkeypatch
):
    monkeypatch.setattr(
        runtime.MemoryDatabase,
        "today",
        staticmethod(lambda: "2026-12-28"),
    )
    context = _context(7, group_db=memory_env.group_db)
    await runtime.remember_memory("本人明确喜欢钢琴", "preference", 7, context)
    for index, day in enumerate(("2026-12-20", "2026-12-21", "2026-12-22"), 1):
        runtime.record_use(
            memory_env.group_db,
            99,
            7,
            200 + index,
            "农场",
            today=day,
        )

    result = runtime.build_memory_context(
        memory_env.assistant, "你知道我什么，我最常用什么", user_id=7
    )
    memory_items = [
        item for item in result["memories"]
        if item.get("kind") != "usage"
    ]
    observations = [
        item for item in result["memories"]
        if item.get("kind") == "usage"
    ]
    basis = result["knowledge_basis"]

    assert memory_items and memory_items[0]["content"] == "本人明确喜欢钢琴"
    assert memory_items[0]["confidence"] == "explicit"
    assert observations and observations[0]["source"] == "本群主动使用记录"
    assert "不能据此推断最喜欢" in observations[0]["content"]
    assert basis["long_term_memory"] == [memory_items[0]["memory_id"]]
    assert basis["observations"] == ["农场"]
    assert basis["live_query"] == "not_run"
    assert basis["inference"] == "not_generated"
    assert "rank" not in observations[0] and "favorite" not in observations[0]

    messages = [{"role": "system", "content": "雪豹"}]
    runtime.inject_memory_messages(
        messages, memory_env.assistant, "你知道我什么，我最常用什么", user_id=7
    )
    knowledge_text = next(
        item["content"] for item in messages
        if "知识来源" in item["content"]
    )
    assert "长期记忆" in knowledge_text and "观察统计" in knowledge_text
    assert "现场查询：未执行" in knowledge_text
    assert "推测：未生成" in knowledge_text


@pytest.mark.asyncio
async def test_r78_reported_speech_and_rumors_never_become_subject_facts(
    memory_env
):
    context = _context(7, group_db=memory_env.group_db)
    namespace = runtime.memory_namespace("99", "group", "123")
    before = memory_env.store.search(namespace, limit=100)

    rejected = [
        ("群里有人说我喜欢偷东西", "preference"),
        ("朋友转述我喜欢画画", "preference"),
        ("小明造谣小红拿了他的钱", "relationship"),
        ("小红说我是笨蛋", "fact"),
        ("听说我是某人的亲戚", "relationship"),
    ]
    for content, kind in rejected:
        result = await runtime.remember_memory(content, kind, 7, context)
        assert result["success"] is False, content

    assert memory_env.store.search(namespace, limit=100) == before
    accepted = await runtime.remember_memory(
        "我喜欢晚上听钢琴", "preference", 7, context
    )
    assert accepted["success"] is True

    memory_id = accepted["data"]["memory_id"]
    updated = await runtime.update_memory(
        memory_id, "据说我是某人的亲戚", context
    )
    assert updated["success"] is False
    remaining = memory_env.store.get(namespace, memory_id)
    assert remaining is not None
    assert remaining.value["content"] == "我喜欢晚上听钢琴"


@pytest.mark.asyncio
async def test_r80_refresh_uses_self_scoped_sources_with_budget_and_gaps(
    memory_env, monkeypatch
):
    monkeypatch.setattr(
        runtime.MemoryDatabase,
        "today",
        staticmethod(lambda: "2026-12-28"),
    )
    context = _context(7, group_db=memory_env.group_db)
    remembered = await runtime.remember_memory(
        "本人明确喜欢钢琴", "preference", 7, context
    )
    runtime.record_use(
        memory_env.group_db, 99, 7, 301, "农场", today="2026-12-27"
    )
    runtime.record_use(
        memory_env.group_db, 99, 7, 302, "农场", today="2026-12-28"
    )
    memory_env.database.save_summary(
        "99",
        "group",
        "123",
        "模型旧答：用户是一名医生",
        "300",
    )
    namespace = runtime.memory_namespace("99", "group", "123")
    before_count = len(memory_env.store.search(namespace, limit=100))

    result = runtime.build_memory_context(
        memory_env.assistant,
        "重新了解一下我",
        user_id=7,
        token_limit=160,
    )
    refresh = result["refresh_profile"]

    assert refresh["requested"] is True
    assert refresh["permission"] == "self_only"
    assert refresh["budget_tokens"] == 160
    assert result["memory_tokens"] <= 160
    assert refresh["coverage"]["explicit_memory"] == 1
    assert refresh["coverage"]["usage_features"] == ["农场"]
    assert remember_memory_id_in(result, remembered["data"]["memory_id"])
    assert "模型旧答" not in str(result)
    assert "用户是一名医生" not in str(result)
    assert "group_summary_and_model_replies_excluded" in refresh["gaps"]
    assert "no_live_business_query" in refresh["gaps"]
    assert len(memory_env.store.search(namespace, limit=100)) == before_count

    messages = [{"role": "system", "content": "雪豹"}]
    runtime.inject_memory_messages(
        messages,
        memory_env.assistant,
        "重新了解一下我",
        user_id=7,
    )
    refresh_message = next(
        item["content"] for item in messages
        if "重新了解资料覆盖" in item["content"]
    )
    assert "不代表完整画像" in refresh_message
    assert "用户是一名医生" not in refresh_message


def remember_memory_id_in(result, memory_id):
    return any(
        item.get("memory_id") == memory_id
        for item in result["memories"]
    )


def test_r81_opinion_and_plain_history_do_not_rebuild_profile(
    memory_env, monkeypatch
):
    monkeypatch.setattr(
        runtime.MemoryDatabase,
        "today",
        staticmethod(lambda: "2026-12-28"),
    )
    namespace = runtime.memory_namespace("99", "group", "123")
    before_memories = memory_env.store.search(namespace, limit=100)
    before_usage = memory_env.group_db.list_service_state_entries(
        "ai", "feature_usage"
    )

    for query in ("你觉得我怎么样", "我们以前聊过什么"):
        result = runtime.build_memory_context(
            memory_env.assistant, query, user_id=7
        )
        assert "refresh_profile" not in result

    assert memory_env.store.search(namespace, limit=100) == before_memories
    assert memory_env.group_db.list_service_state_entries(
        "ai", "feature_usage"
    ) == before_usage
    assert memory_env.database.get_summary("99", "group", "123") == {}
