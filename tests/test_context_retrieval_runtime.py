"""统一时间线、检索目录与按需媒体查看回归。"""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.services._ai.context_retrieval import (
    build_retrieval_manifest,
    build_timeline,
    find_messages,
    inspect_message_media_tool,
    resolve_message_media_urls,
)
from src.services._ai.conversation_state import ConversationState


class MemoryDB:
    def __init__(self):
        self.values = {}
    def get_service_state_entry(self, *key):
        return self.values.get(key)
    def upsert_service_state_entry(self, *args):
        self.values[args[:-1]] = args[-1]
    def list_service_state_entries(self, *args):
        return []


def _event(mid, text="", *, user=7, group_id=123, message=None):
    message = message if message is not None else Message(text)
    return NS(self_id=99, group_id=group_id, user_id=user, message_id=mid, reply=None,
              sender=NS(user_id=user, nickname=f"群友{user}", card="", role="member"),
              get_message=lambda m=message: m, is_tome=lambda: False)


def test_timeline_and_manifest_do_not_embed_media_or_summary_content():
    clock = [100.0]
    state = ConversationState(MemoryDB(), 99, clock=lambda: clock[0], group_id=123)
    clock[0] = 99.0
    state.observe(_event(10, user=8, message=Message(MessageSegment.image("https://example.invalid/a.png"))))
    clock[0] = 100.0
    first = state.observe(_event(11, "雪豹，刚才说得不对", user=7))
    clock[0] = 101.0
    second = state.observe(_event(12, "请解释", user=7))
    clock[0] = 102.0
    state.complete(second, reply="好的，不算任何意义的福瑞喵。", response_id=21, sent=True)
    clock[0] = 103.0
    state.observe(_event(13, "/签到", user=7), effective=False)
    clock[0] = 104.0
    current = state.observe(_event(14, "你上上条发的图片是什么", user=7))

    turns = build_timeline(state, current, limit=20)
    assert [(item["role"], item["message_id"]) for item in turns] == [
        ("user", 10), ("user", 11), ("user", 12), ("assistant", 21), ("user", 14),
    ]
    assert turns[0]["attachments"][0]["type"] == "image"
    assert turns[-2]["reply_to_message_id"] == 12

    images = find_messages(state, current, media_type="image")
    assert [item["message_id"] for item in images] == [10]
    own_before = find_messages(state, current, sender_id=7, before_message_id=14, include_assistant=False)
    assert [item["message_id"] for item in own_before] == [11, 12]

    manifest = build_retrieval_manifest(state, current)
    assert manifest["recent_media"][0]["message_id"] == 10
    assert manifest["recent_media"][0]["loaded"] is False
    assert "inspect_message_media" in manifest["available_tools"]
    assert "find_messages" in manifest["available_tools"]
    serialized = str(manifest)
    assert "a.png" not in serialized and "好的，不算任何意义的福瑞喵" not in serialized


@pytest.mark.asyncio
async def test_inspect_message_media_reads_on_demand_with_scope_check():
    url = "https://multimedia.nt.qq.com.cn/download?fileid=test"
    payload = {"message_id": 55, "group_id": 123, "sender": {"user_id": 8},
               "message": [{"type": "image", "data": {"url": url}}]}
    bot = NS(get_msg=AsyncMock(return_value=payload))
    event = _event(60, "看看上面那张图", user=7)
    urls, error = await resolve_message_media_urls(bot, event, 55)
    assert urls == [url] and not error
    other = _event(60, "看看上面那张图", user=7, group_id=456)
    assert await resolve_message_media_urls(bot, other, 55) == ([], "消息不存在或不属于当前会话。")

    vision = NS(_describe_image_api=AsyncMock(return_value="一只红色团子"))
    manager = NS(get_service=AsyncMock(return_value=vision))
    context = {"group_id": 123, "self_id": 99, "event": event, "bot": bot, "service_manager": manager}
    result = await inspect_message_media_tool({"message_id": 55, "media_type": "image"}, context)
    assert result["success"] is True and result["message"] == "一只红色团子"
    assert result["data"]["loaded"] is True and result["data"]["source"] == "message_media"
    vision._describe_image_api.assert_awaited_once_with(url, None)

    bad = await inspect_message_media_tool({"message_id": 55, "media_type": "image", "index": 2}, context)
    assert bad["success"] is False and "只有 1 个" in bad["message"]


def test_farm_category_exposes_both_query_and_plan_tools():
    from src.services._ai.tool_catalog import open_tool_category_handler

    context = {"_tool_catalog_available": ["discover_operations", "perform_operation", "plan_farm", "query_farm"]}
    result = asyncio.run(open_tool_category_handler({"category": "farm"}, context))
    assert result["success"] is True
    assert set(result["data"]["opened"]) == {"farm"}
    assert {row["name"] for row in result["data"]["tools"]} == {"plan_farm", "query_farm"}
    assert {"plan_farm", "query_farm"} <= context["_tool_catalog"]["loaded"]


def test_music_category_opens_colloquial_transcribe_tool_by_intent():
    from src.services._ai.tool_catalog import open_tool_category_handler, search_tool_names

    names = ["audio2midi_transcribe", "multincm_search_song", "multincm_get_song_url"]
    context = {
        "_tool_catalog_available": names,
        "_tool_catalog_descriptions": {
            "audio2midi_transcribe": "将音频扒成 MIDI 并上传到群文件。用户说扒谱、转 MIDI、把这首歌/刚才的音乐/钢琴曲扒下来时调用。",
            "multincm_search_song": "用完整作品名搜索歌曲。只搜索，不发送。",
            "multincm_get_song_url": "核对真实搜索结果后发音乐卡片。",
        },
    }
    matched = search_tool_names("雪豹你点一首钢琴曲，随便点一首，然后你把它扒下来", names, context, 6)
    assert matched and matched[0]["name"] == "audio2midi_transcribe"
    opened = asyncio.run(open_tool_category_handler({"category": "music"}, context))
    assert opened["success"] is True
    assert {"audio2midi_transcribe", "multincm_search_song", "multincm_get_song_url"} <= context["_tool_catalog"]["loaded"]


def test_retrieval_tools_are_registered():
    from src.services._ai.context_retrieval import register_retrieval_tools
    from src.support.core import tool_registry
    register_retrieval_tools()
    assert tool_registry.get_tool("find_messages") is not None
    assert tool_registry.get_tool("inspect_message_media") is not None


@pytest.mark.asyncio
async def test_private_turns_persist_restore_and_search_without_cache(tmp_path, monkeypatch):
    from src.services._memory import runtime as memory_runtime
    from src.services._ai.assistant import PrivateAIAssistant
    from src.services._ai.context_retrieval import find_messages_tool

    db = memory_runtime.MemoryDatabase(tmp_path / "memory.db")
    monkeypatch.setattr(memory_runtime, "_memory_db", db)
    monkeypatch.setattr(memory_runtime, "assistant_bot_id", lambda assistant: "99")
    try:
        assistant = object.__new__(PrivateAIAssistant)
        assistant.server_id = 7
        assistant.msg_list = [{"role": "system", "content": "系统"}]
        assistant._persist_private_turn("user", "第一句私聊", 101)
        assistant._persist_private_turn("assistant", "第一句回复", 0)
        assistant.msg_list = [{"role": "system", "content": "系统"}]
        assistant._restore_private_history()
        assert [item["role"] for item in assistant.msg_list] == ["system", "user", "assistant"]
        assert assistant.msg_list[1]["content"] == "第一句私聊"
        found = await find_messages_tool({"limit": 5}, {"group_id": 0, "user_id": 7, "self_id": 99})
        assert [item["role"] for item in found["data"]["messages"]] == ["user", "assistant"]
        before = await find_messages_tool({"before_message_id": 101, "limit": 5},
                                          {"group_id": 0, "user_id": 7, "self_id": 99})
        assert before["data"]["messages"] == []
        assistant._persist_private_turn("user", "", 102, attachments=[
            {"type": "image", "count": 1, "handle": "msg:102:image"}])
        media = await find_messages_tool({"media_type": "image", "limit": 5},
                                         {"group_id": 0, "user_id": 7, "self_id": 99})
        assert [item["message_id"] for item in media["data"]["messages"]] == [102]
        assert media["data"]["messages"][0]["attachments"][0]["handle"] == "msg:102:image"
        from src.services._ai.context_retrieval import build_private_retrieval_manifest
        manifest = build_private_retrieval_manifest(db.recent_turns("99", "private", "7", limit=20))
        assert manifest["recent_media"][0]["message_id"] == 102
        assert manifest["recent_media"][0]["loaded"] is False
        assistant.clear_private_history()
        assert db.recent_turns("99", "private", "7") == []
    finally:
        db.close()


@pytest.mark.asyncio
async def test_private_reply_injects_manifest_and_persists_media_handle(tmp_path, monkeypatch):
    from src.services._memory import runtime as memory_runtime
    from src.services._memory.sqlite_store import SQLiteLangGraphStore
    from src.services._ai.assistant import PrivateAIAssistant
    db = memory_runtime.MemoryDatabase(tmp_path / "memory.db")
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    monkeypatch.setattr(memory_runtime, "_memory_db", db)
    monkeypatch.setattr(memory_runtime, "_memory_store", store)
    monkeypatch.setattr(memory_runtime, "assistant_bot_id", lambda assistant: "99")
    try:
        assistant = object.__new__(PrivateAIAssistant)
        assistant.server_id = 7
        assistant.server_type = "private"
        assistant.msg_list = [{"role": "system", "content": "系统"}]
        sent_messages = []
        captures = {}

        async def call_api(context):
            captures["context"] = context
            captures["messages"] = list(assistant.msg_list)
            return "私聊回复"

        async def send(text):
            sent_messages.append(text)
            return {"message_id": 1001}

        assistant.call_api = call_api
        assistant.send = send
        assistant._get_runtime_bot = lambda: None
        assistant._get_service_manager = lambda: object()
        event = NS(self_id=99, user_id=7, message_id=103, group_id=None,
                   sender=NS(user_id=7, nickname="用户7", card=""),
                   get_message=lambda: Message(MessageSegment.image("https://example.test/p.png")),
                   reply=None, is_tome=lambda: True)
        await assistant.reply(event)
        assert sent_messages and sent_messages[0] == "私聊回复"
        manifest_msg = next(item["content"] for item in captures["messages"]
                            if str(item.get("content", "")).startswith("[私聊检索目录"))
        assert "msg:103:image" in manifest_msg and "p.png" not in manifest_msg
        assert captures["context"]["service_manager"] is not None
        turns = db.recent_turns("99", "private", "7")
        assert turns[0]["attachments"][0]["handle"] == "msg:103:image"
        assert turns[-1]["role"] == "assistant" and turns[-1]["text"] == "私聊回复"
    finally:
        db.close()
        store.close()


def test_game_record_manifest_uses_metadata_only_and_does_not_create_store(tmp_path):
    from datetime import datetime, timezone
    from src.services.game_records import _GameRecordStore, peek_game_settlements
    path = tmp_path / "records.db"
    assert peek_game_settlements(bot_id="99", group_id=123, path=path) == []
    assert not path.exists()
    store = _GameRecordStore(path)
    try:
        store.save(record_id="g1", bot_id="99", group_id=123, game="werewolf",
                   payload={"result": {"winner": "雪豹阵营"}, "participants": [{"name": "秘密玩家"}],
                            "key_events": ["完整复盘内容"]},
                   now=datetime(2026, 12, 27, 12, tzinfo=timezone.utc).timestamp())
    finally:
        store.close()
    records = peek_game_settlements(bot_id="99", group_id=123, path=path,
                                    now=datetime(2026, 12, 27, 13, tzinfo=timezone.utc).timestamp())
    assert records and set(records[0]) == {"record_id", "game", "created_at"}
    assert "雪豹阵营" not in str(records) and "完整复盘内容" not in str(records)


def test_summary_updates_only_at_6000_tokens_with_resolved_continuity():
    from src.services._memory import runtime as memory_runtime
    short = [{"text": "短消息", "reply": "短回复"}]
    assert not memory_runtime.needs_summary_update("普通聊天", short)
    below = [{"text": "word " * 5900, "reply": ""}]
    assert not memory_runtime.needs_summary_update(
        "继续之前的话题", below, continuity=True, background_insufficient=True,
    )
    at_budget = [{"text": "word " * 5999, "reply": ""}]
    assert not memory_runtime.needs_summary_update("继续之前的话题", at_budget)
    assert not memory_runtime.needs_summary_update(
        "继续之前的话题", at_budget, continuity=True, background_insufficient=False,
    )
    assert memory_runtime.needs_summary_update(
        "普通聊天", at_budget, continuity=True, background_insufficient=True,
    )
    many_short = [{"text": "短", "reply": ""} for _ in range(24)]
    assert not memory_runtime.needs_summary_update(
        "继续之前的话题", many_short, continuity=True, background_insufficient=True,
    )


def test_summary_flags_follow_resolved_task_and_missing_background():
    from src.services._ai.conversation_runtime import _summary_update_flags

    source = {
        "message_id": 10,
        "order": 1,
        "time": 100,
        "user_id": 7,
        "text": "先记住这个条件",
        "effective": True,
    }
    current = {
        "message_id": 12,
        "order": 3,
        "time": 102,
        "user_id": 7,
        "text": "继续刚才的",
        "effective": True,
    }
    state = NS(recent=[source, current])
    record = dict(current)
    task = {"source": 10, "request": "继续刚才的条件"}

    assert _summary_update_flags(state, record, [], {}) == (False, False)
    assert _summary_update_flags(
        state, record, [source], task, request_source_ids={12},
    ) == (True, False)
    omitted_state = NS(recent=[source, {
        "message_id": 11, "order": 2, "effective": True,
    }, current])
    assert _summary_update_flags(
        omitted_state, record, [], task, request_source_ids={12},
    ) == (True, True)


@pytest.mark.asyncio
async def test_find_messages_tool_falls_back_to_platform_history_for_older_media(monkeypatch):
    from src.services._ai import context_retrieval
    from src.services._ai.context_retrieval import find_messages_tool
    rows = {"messages": [
        {"message_id": 70, "time": 1000, "sender": {"user_id": 8, "nickname": "群友8"},
         "message": [{"type": "image", "data": {"url": "https://example.invalid/old.png"}}]},
        {"message_id": 71, "time": 1001, "sender": {"user_id": 7, "nickname": "群友7"},
         "message": [{"type": "text", "data": {"text": "普通文字"}}]},
    ]}
    bot = NS(call_api=AsyncMock(return_value=rows))
    empty_state = NS(recent=[], tasks=[], self_id=99)
    monkeypatch.setattr(context_retrieval, "_tool_state", AsyncMock(return_value=(empty_state, None)))
    event = _event(90, "看看前面发的图片")
    result = await find_messages_tool(
        {"media_type": "image", "limit": 5},
        {"group_id": 123, "self_id": 99, "message_id": 90, "user_id": 7,
         "event": event, "bot": bot},
    )
    assert result["success"] is True
    item = result["data"]["messages"][0]
    assert item["message_id"] == 70 and item["attachments"][0]["type"] == "image"
    assert "old.png" not in str(result)


def test_context_and_game_categories_expose_history_media_and_game_tools():
    from src.services._ai.tool_catalog import open_tool_category_handler

    context = {"_tool_catalog_available": [
        "discover_operations", "perform_operation", "find_messages", "inspect_message_media",
        "search_chat_history", "get_game_settlement_record", "search_game_knowledge",
        "describe_image",
    ]}
    asyncio.run(open_tool_category_handler({"category": "context"}, context))
    assert {"find_messages", "inspect_message_media", "search_chat_history"} <= context["_tool_catalog"]["loaded"]
    asyncio.run(open_tool_category_handler({"category": "games"}, context))
    assert {"get_game_settlement_record", "search_game_knowledge"} <= context["_tool_catalog"]["loaded"]


def test_manifest_lists_pending_confirmations_scheduled_and_async_tasks_only_as_directory(tmp_path):
    from src.services._ai.context_retrieval import peek_scheduled_tasks
    from src.support.db import GroupDatabase
    db = GroupDatabase(123, tmp_path)
    try:
        db.upsert_service_state_entry("schedule", "scheduler", "schedule_msg_123_a", {
            "task_id": "schedule_msg_123_a", "task_name": "喝水提醒", "task_type": "daily",
            "schedule": "09:00", "enabled": True, "description": "提醒喝水", "message": "该喝水了",
        })
        tasks = peek_scheduled_tasks(db)
        assert tasks and tasks[0]["task_id"] == "schedule_msg_123_a"
        assert tasks[0]["schedule"] == "09:00" and "该喝水了" not in str(tasks)
        state = ConversationState(MemoryDB(), 99, group_id=123)
        manifest = build_retrieval_manifest(
            state, None,
            pending_confirmations=[{"subject": "收藏表情", "preview": "预览", "expires_in": 60}],
            scheduled_tasks=tasks,
            async_tasks=[{"kind": "image_job", "job_id": "j1", "status": "running"}],
        )
        assert manifest["pending_confirmations"][0]["subject"] == "收藏表情"
        assert manifest["scheduled_tasks"][0]["task_id"] == "schedule_msg_123_a"
        assert manifest["async_tasks"][0]["job_id"] == "j1"
        assert "list_reminders" in manifest["available_tools"]
    finally:
        db.conn.close()


def test_pending_confirmations_directory_is_scoped_to_current_user():
    from src.support import authorization
    e7 = NS(self_id=99, group_id=123, user_id=7, message_id=1)
    e8 = NS(self_id=99, group_id=123, user_id=8, message_id=2)
    plan = NS(subject="收藏表情", preview="把图片加入本群共享表情库",
              expires=authorization.monotonic() + 60, receipt=55)
    key = (authorization.scope(e7), "收藏表情")
    authorization._pending[key] = plan
    try:
        got = authorization.pending_for_scope(e7)
        assert len(got) == 1 and got[0]["subject"] == "收藏表情" and got[0]["receipt"] == 55
        assert authorization.pending_for_scope(e8) == []
    finally:
        authorization._pending.pop(key, None)


@pytest.mark.asyncio
async def test_group_summary_is_shared_while_personal_memories_stay_isolated(tmp_path, monkeypatch):
    from src.services._memory import runtime as memory_runtime
    from src.services._memory.sqlite_store import SQLiteLangGraphStore
    database = memory_runtime.MemoryDatabase(tmp_path / "memory.db")
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    monkeypatch.setattr(memory_runtime, "_memory_db", database)
    monkeypatch.setattr(memory_runtime, "_memory_store", store)
    assistant = NS(server_type="group", server_id=123, _runtime_bot_self_id="99",
                   model="deepseek-chat", _conversation_state=None)
    assistant._conversation_state = NS(db=None, group_id=123)
    try:
        memory_runtime.record_participation(
            assistant, text="群友7讨论周末爬山", reply="记得带水", message_id=1, user_id=7,
        )
        assert database.get_summary_inputs("99", "group", "123")
        assert database.get_summary_inputs("99", "group", "123:7") == []

        async def summarize(existing, messages, assistant, *, scope_type="private"):
            capture = NS(prompt_tokens=10, completion_tokens=5)
            return {"summary": f"[{scope_type}]群共享回顾摘要"}, capture

        monkeypatch.setattr(memory_runtime, "summarize_records", summarize)
        monkeypatch.setattr(memory_runtime, "needs_summary_update", lambda *args: True)
        result = await memory_runtime.maybe_update_summary(
            assistant=assistant, db=None, records=[], current_text="继续之前的话题", user_id=7,
        )
        assert result == "[group]群共享回顾摘要"
        assert database.get_summary("99", "group", "123")["summary"] == result
        ctx = {"group_id": 123, "user_id": 7, "self_id": 99, "message_id": 3}
        await memory_runtime.remember_memory("用户7喜欢喝乌龙茶", "preference", 7, ctx)
        ctx7 = memory_runtime.build_memory_context(assistant, "继续 乌龙茶", user_id=7)
        ctx8 = memory_runtime.build_memory_context(assistant, "继续 乌龙茶", user_id=8)
        assert ctx7["summary"] == result and ctx8["summary"] == result
        assert any("乌龙茶" in item["content"] for item in ctx7["memories"])
        assert not any("乌龙茶" in item["content"] for item in ctx8["memories"])
    finally:
        database.close()
        store.close()


def test_paused_member_participation_is_not_added_to_shared_summary(tmp_path, monkeypatch):
    from src.services._memory import runtime as memory_runtime
    database = memory_runtime.MemoryDatabase(tmp_path / "memory.db")
    monkeypatch.setattr(memory_runtime, "_memory_db", database)

    class DB:
        def get_service_state_entry(self, service, scope, key):
            return True if key == "99:7" else None
        def list_service_state_entries(self, *args):
            return []

    class State:
        db = DB()
        group_id = 123

    assistant = NS(server_type="group", server_id=123, _runtime_bot_self_id="99",
                   _conversation_state=State())
    try:
        memory_runtime.record_participation(
            assistant, text="暂停成员的内容", reply="回复", message_id=5, user_id=7,
        )
        memory_runtime.record_participation(
            assistant, text="公开讨论", reply="回复", message_id=6, user_id=8,
        )
        inputs = database.get_summary_inputs("99", "group", "123")
        assert [item["text"] for item in inputs] == ["公开讨论"]
    finally:
        database.close()


@pytest.mark.asyncio
async def test_retrieval_gateway_unifies_history_records_and_media_inspection(monkeypatch):
    from src.services._ai.context_retrieval import RetrievalGateway
    from src.services._memory import history_runtime
    url = "https://multimedia.nt.qq.com.cn/download?fileid=hist"
    payload = {"message_id": 501, "group_id": 123, "sender": {"user_id": 8},
               "message": [{"type": "image", "data": {"url": url}}]}
    bot = NS(get_msg=AsyncMock(return_value=payload))

    async def records(*args, **kwargs):
        return ([{
            "role": "user", "speaker": "8", "message_id": "501", "database_id": 501, "user_id": "8",
            "time": "2026-12-27T10:00:00+08:00", "text": "", "attachments": [
                {"type": "image", "count": 1, "handle": "msg:501:image"}], "source": "chatrecorder",
        }], False)

    monkeypatch.setattr(history_runtime, "_query_chatrecorder", records)
    event = _event(510, "看之前的图")
    vision = NS(_describe_image_api=AsyncMock(return_value="历史图里的内容"))
    manager = NS(get_service=AsyncMock(return_value=vision))
    gateway = RetrievalGateway({"group_id": 123, "self_id": 99, "event": event, "bot": bot,
                                "user_id": 7, "message_id": 510, "service_manager": manager})
    found = await gateway.history({"keyword": "图"})
    assert found["success"] and found["data"]["records"][0]["attachments"][0]["handle"] == "msg:501:image"
    message_id = int(found["data"]["records"][0]["message_id"])
    opened = await gateway.inspect(message_id=message_id, media_type="image")
    assert opened["success"] and opened["message"] == "历史图里的内容"


@pytest.mark.asyncio
async def test_history_runtime_converts_chatrecorder_segments_to_attachment_handles(monkeypatch):
    from src.services._memory import history_runtime
    from datetime import datetime, timezone

    class Row:
        message_id = "777"
        id = 777
        time = datetime(2026, 12, 27, 2, 0, tzinfo=timezone.utc)
        type = "message"
        plain_text = "看这张"
        message = [{"type": "image", "data": {"url": "https://example.invalid/x.png"}},
                   {"type": "text", "data": {"text": "看这张"}}]

    records = history_runtime._rows_to_records([(Row(), 8)], "99")
    assert records[0]["role"] == "user"
    assert records[0]["attachments"] == [{"type": "image", "count": 1, "handle": "msg:777:image"}]
    assert "x.png" not in str(records[0]["attachments"])
    Row.type = "message_sent"
    sent = history_runtime._rows_to_records([(Row(), 99)], "99")
    assert sent[0]["role"] == "assistant" and sent[0]["speaker"] == "雪豹"


@pytest.mark.asyncio
async def test_private_media_lookup_rejects_group_and_other_peer_messages():
    url = "https://multimedia.nt.qq.com.cn/download?fileid=private"
    private_event = NS(self_id=99, user_id=7, group_id=0, message_id=60, reply=None)
    group_payload = {"message_id": 55, "group_id": 123, "sender": {"user_id": 7},
                     "message": [{"type": "image", "data": {"url": url}}]}
    bot = NS(get_msg=AsyncMock(return_value=group_payload))
    urls, error = await resolve_message_media_urls(bot, private_event, 55)
    assert urls == [] and error == "消息不存在或不属于当前会话。"
    other_payload = {"message_id": 55, "group_id": 0, "user_id": 8, "sender": {"user_id": 8},
                     "message": [{"type": "image", "data": {"url": url}}]}
    bot.get_msg = AsyncMock(return_value=other_payload)
    urls, error = await resolve_message_media_urls(bot, private_event, 55)
    assert urls == [] and error == "消息不存在或不属于当前会话。"
    own_payload = {"message_id": 55, "group_id": 0, "user_id": 7, "sender": {"user_id": 7},
                   "message": [{"type": "image", "data": {"url": url}}]}
    bot.get_msg = AsyncMock(return_value=own_payload)
    urls, error = await resolve_message_media_urls(bot, private_event, 55)
    assert urls == [url] and not error


def test_projection_preserves_history_navigation_metadata():
    import json
    from src.services._ai.task_policy import model_projection

    rows = [{"message_id": str(i), "text": "很长的聊天记录" * 120, "time": "2026-12-28T00:00:00+08:00"} for i in range(20)]
    result = {
        "success": True,
        "message": "历史查询完成。",
        "data": {
            "source": "chatrecorder", "records": rows, "returned": 20, "tokens": 4000,
            "complete": False, "has_more": True,
            "coverage": {"scope": "group", "direction": "older"},
            "next_cursor": {"cursor_time": "2026-12-28T00:00:00+08:00", "cursor_id": 20, "direction": "older"},
            "gap": "工具单次或本轮累计 token 预算已到上限",
        },
    }
    projected = json.loads(model_projection(result))
    assert projected["partial"] is True
    assert projected["data_page"]["next_cursor"]["cursor_id"] == 20
    assert projected["data_page"]["has_more"] is True
    assert projected["data_page"]["gap"]


def test_history_seen_only_marks_records_actually_returned():
    from src.services._ai.model_requests import ModelRun

    run = ModelRun(None, 'normal', '查询历史')
    rows = [{"source": "chatrecorder", "message_id": str(i), "database_id": i} for i in range(4)]
    candidates = run.filter_history_records(rows, mark=False)
    assert len(candidates) == 4
    run.mark_history_seen(candidates[:2])
    remaining = run.filter_history_records(rows, mark=False)
    assert [row["message_id"] for row in remaining] == ["2", "3"]
