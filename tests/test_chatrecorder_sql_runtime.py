from datetime import datetime, timezone
import json
import sqlite3

import pytest

from src.services._memory import history_runtime
from src.support.timezone import BOT_TIMEZONE


CHATRECORDER_SCHEMA = """
CREATE TABLE nonebot_plugin_uninfo_botmodel (
    id INTEGER NOT NULL PRIMARY KEY,
    self_id VARCHAR(64) NOT NULL,
    adapter VARCHAR(32) NOT NULL,
    scope VARCHAR(32) NOT NULL,
    CONSTRAINT nonebot_plugin_uninfo_unique_bot UNIQUE (self_id, adapter)
);
CREATE TABLE nonebot_plugin_uninfo_scenemodel (
    id INTEGER NOT NULL PRIMARY KEY,
    bot_persist_id INTEGER NOT NULL,
    parent_scene_persist_id INTEGER,
    scene_id VARCHAR(64) NOT NULL,
    scene_type INTEGER NOT NULL,
    scene_data JSON NOT NULL,
    CONSTRAINT nonebot_plugin_uninfo_unique_scene UNIQUE (bot_persist_id, scene_id, scene_type)
);
CREATE TABLE nonebot_plugin_uninfo_usermodel (
    id INTEGER NOT NULL PRIMARY KEY,
    bot_persist_id INTEGER NOT NULL,
    user_id VARCHAR(64) NOT NULL,
    user_data JSON NOT NULL,
    CONSTRAINT nonebot_plugin_uninfo_unique_user UNIQUE (bot_persist_id, user_id)
);
CREATE TABLE nonebot_plugin_uninfo_sessionmodel (
    id INTEGER NOT NULL PRIMARY KEY,
    bot_persist_id INTEGER NOT NULL,
    scene_persist_id INTEGER NOT NULL,
    user_persist_id INTEGER NOT NULL,
    member_data JSON,
    CONSTRAINT nonebot_plugin_uninfo_unique_session UNIQUE (
        bot_persist_id, scene_persist_id, user_persist_id
    )
);
CREATE TABLE nonebot_plugin_chatrecorder_messagerecord_v2 (
    id INTEGER NOT NULL PRIMARY KEY,
    session_persist_id INTEGER NOT NULL,
    time DATETIME NOT NULL,
    type VARCHAR(32) NOT NULL,
    message_id VARCHAR(255) NOT NULL,
    message JSON NOT NULL,
    plain_text TEXT NOT NULL
);
"""


def _utc_storage_text(day, hour, minute, second=0):
    local = datetime(2026, 12, day, hour, minute, second, tzinfo=BOT_TIMEZONE)
    utc = local.astimezone(timezone.utc).replace(tzinfo=None)
    return utc.strftime("%Y-%m-%d %H:%M:%S.%f")


def _seed_chatrecorder_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(CHATRECORDER_SCHEMA)
    conn.executemany(
        "INSERT INTO nonebot_plugin_uninfo_botmodel VALUES (?, ?, ?, ?)",
        [
            (1, "99", "OneBot V11", "QQ"),
            (2, "100", "OneBot V11", "QQ"),
        ],
    )
    conn.executemany(
        "INSERT INTO nonebot_plugin_uninfo_scenemodel VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, 1, None, "123", 1, "{}"),
            (2, 1, None, "456", 1, "{}"),
            (3, 1, None, "7", 0, "{}"),
            (4, 1, None, "8", 0, "{}"),
            (5, 2, None, "123", 1, "{}"),
            (6, 2, None, "7", 0, "{}"),
        ],
    )
    conn.executemany(
        "INSERT INTO nonebot_plugin_uninfo_usermodel VALUES (?, ?, ?, ?)",
        [
            (1, 1, "7", "{}"),
            (2, 1, "8", "{}"),
            (3, 1, "99", "{}"),
            (4, 2, "7", "{}"),
        ],
    )
    conn.executemany(
        "INSERT INTO nonebot_plugin_uninfo_sessionmodel VALUES (?, ?, ?, ?, ?)",
        [
            (1, 1, 1, 1, None),
            (2, 1, 1, 2, None),
            (3, 1, 1, 3, None),
            (4, 1, 2, 1, None),
            (5, 1, 3, 1, None),
            (6, 1, 4, 2, None),
            (7, 2, 5, 4, None),
            (8, 2, 6, 4, None),
        ],
    )

    def message(parts):
        return json.dumps(parts, ensure_ascii=False)

    def text(value):
        return [{"type": "text", "data": {"text": value}}]

    rows = [
        (1, 1, _utc_storage_text(20, 9, 0), "message", "g1", message(text("早上钢琴讨论")), "早上钢琴讨论"),
        (2, 2, _utc_storage_text(20, 9, 1), "message", "g2", message(text("下午喝咖啡")), "下午喝咖啡"),
        (3, 3, _utc_storage_text(20, 9, 2), "message_sent", "g3", message(text("我来帮你找钢琴谱")), "我来帮你找钢琴谱"),
        (
            4,
            1,
            _utc_storage_text(20, 9, 3),
            "message",
            "g4",
            message([
                {"type": "image", "data": {"url": "https://example.invalid/score.png"}},
                *text("钢琴谱找到了吗"),
            ]),
            "钢琴谱找到了吗",
        ),
        (5, 2, _utc_storage_text(20, 9, 3), "message", "g5", message(text("同时间咖啡")), "同时间咖啡"),
        (6, 1, _utc_storage_text(20, 9, 4), "message", "g6", message(text("结尾钢琴总结")), "结尾钢琴总结"),
        (7, 4, _utc_storage_text(20, 9, 3), "message", "h1", message(text("别的群钢琴")), "别的群钢琴"),
        (8, 5, _utc_storage_text(20, 8, 0), "message", "p1", message(text("私聊钢琴")), "私聊钢琴"),
        (9, 5, _utc_storage_text(20, 8, 1), "message_sent", "p2", message(text("私聊回复")), "私聊回复"),
        (10, 6, _utc_storage_text(20, 8, 2), "message", "p3", message(text("另一个私聊")), "另一个私聊"),
        (11, 7, _utc_storage_text(20, 9, 3), "message", "b2g1", message(text("另一个机器人钢琴")), "另一个机器人钢琴"),
        (12, 8, _utc_storage_text(20, 8, 3), "message", "b2p1", message(text("另一个机器人私聊")), "另一个机器人私聊"),
    ]
    conn.executemany(
        "INSERT INTO nonebot_plugin_chatrecorder_messagerecord_v2 "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        rows,
    )
    conn.commit()
    conn.close()


def _ids(records):
    return [record["message_id"] for record in records]


@pytest.fixture
async def chatrecorder_sql(tmp_path, monkeypatch):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    import nonebot

    if nonebot.get_plugin("nonebot_plugin_chatrecorder") is None:
        try:
            assert nonebot.load_plugin("nonebot_plugin_chatrecorder") is not None
        except RuntimeError as exc:
            # 其他测试可能先导入了模块但未注册插件；模型与 filter_statement 已可用。
            if "Plugin already exists" not in str(exc):
                raise
    import nonebot_plugin_orm

    path = tmp_path / "chatrecorder.sqlite3"
    _seed_chatrecorder_db(path)
    engine = create_async_engine(f"sqlite+aiosqlite:///{path.as_posix()}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(nonebot_plugin_orm, "get_session", sessions)
    try:
        yield path
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_sqlite_tables_match_chatrecorder_v2_and_uninfo_columns(chatrecorder_sql):
    conn = sqlite3.connect(chatrecorder_sql)
    try:
        columns = {
            table: [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
            for table in (
                "nonebot_plugin_chatrecorder_messagerecord_v2",
                "nonebot_plugin_uninfo_botmodel",
                "nonebot_plugin_uninfo_scenemodel",
                "nonebot_plugin_uninfo_usermodel",
                "nonebot_plugin_uninfo_sessionmodel",
            )
        }
    finally:
        conn.close()
    assert columns["nonebot_plugin_chatrecorder_messagerecord_v2"] == [
        "id", "session_persist_id", "time", "type", "message_id", "message", "plain_text",
    ]
    assert columns["nonebot_plugin_uninfo_botmodel"] == ["id", "self_id", "adapter", "scope"]
    assert columns["nonebot_plugin_uninfo_scenemodel"] == [
        "id", "bot_persist_id", "parent_scene_persist_id", "scene_id", "scene_type", "scene_data",
    ]
    assert columns["nonebot_plugin_uninfo_usermodel"] == [
        "id", "bot_persist_id", "user_id", "user_data",
    ]
    assert columns["nonebot_plugin_uninfo_sessionmodel"] == [
        "id", "bot_persist_id", "scene_persist_id", "user_persist_id", "member_data",
    ]


@pytest.mark.asyncio
async def test_query_chatrecorder_group_filters_scope_time_sender_keyword(chatrecorder_sql):
    group_context = {"group_id": 123, "user_id": 7, "self_id": 99}

    records, has_more = await history_runtime._query_chatrecorder(
        history_runtime.SearchHistoryInput(limit=2), group_context,
    )
    assert _ids(records) == ["g5", "g6"]
    assert has_more is True
    assert records[0]["source"] == "chatrecorder"
    assert records[0]["time"] == "2026-12-20T09:03:00+08:00"

    keyword, _ = await history_runtime._query_chatrecorder(
        history_runtime.SearchHistoryInput(keyword="钢琴", limit=10), group_context,
    )
    assert _ids(keyword) == ["g1", "g3", "g4", "g6"]
    assert keyword[1]["role"] == "assistant" and keyword[1]["speaker"] == "雪豹"
    assert keyword[2]["attachments"] == [
        {"type": "image", "count": 1, "handle": "msg:g4:image"},
    ]

    sender, _ = await history_runtime._query_chatrecorder(
        history_runtime.SearchHistoryInput(sender_id=8, limit=10), group_context,
    )
    assert _ids(sender) == ["g2", "g5"]

    start = datetime(2026, 12, 20, 9, 1, tzinfo=BOT_TIMEZONE).isoformat()
    end = datetime(2026, 12, 20, 9, 3, tzinfo=BOT_TIMEZONE).isoformat()
    timed, _ = await history_runtime._query_chatrecorder(
        history_runtime.SearchHistoryInput(start_time=start, end_time=end, limit=10),
        group_context,
    )
    assert _ids(timed) == ["g2", "g3", "g4", "g5"]

    other_group, _ = await history_runtime._query_chatrecorder(
        history_runtime.SearchHistoryInput(limit=10),
        {"group_id": 456, "user_id": 7, "self_id": 99},
    )
    other_bot, _ = await history_runtime._query_chatrecorder(
        history_runtime.SearchHistoryInput(limit=10),
        {"group_id": 123, "user_id": 7, "self_id": 100},
    )
    assert _ids(other_group) == ["h1"]
    assert _ids(other_bot) == ["b2g1"]


@pytest.mark.asyncio
async def test_query_chatrecorder_private_scope_and_cursor_paths(chatrecorder_sql):
    private_records, private_more = await history_runtime._query_chatrecorder(
        history_runtime.SearchHistoryInput(limit=10),
        {"group_id": 0, "user_id": 7, "self_id": 99},
    )
    assert _ids(private_records) == ["p1", "p2"]
    assert private_more is False
    assert private_records[0]["role"] == "user"
    assert private_records[1]["role"] == "assistant" and private_records[1]["speaker"] == "雪豹"

    group_context = {"group_id": 123, "user_id": 7, "self_id": 99}
    first, more = await history_runtime._query_chatrecorder(
        history_runtime.SearchHistoryInput(limit=2), group_context,
    )
    assert _ids(first) == ["g5", "g6"] and more is True
    older, older_more = await history_runtime._query_chatrecorder(
        history_runtime.SearchHistoryInput(
            cursor_time=first[0]["time"],
            cursor_id=first[0]["database_id"],
            direction="older",
            limit=2,
        ),
        group_context,
    )
    assert _ids(older) == ["g3", "g4"] and older_more is True

    newer, newer_more = await history_runtime._query_chatrecorder(
        history_runtime.SearchHistoryInput(
            cursor_time=older[0]["time"],
            cursor_id=older[0]["database_id"],
            direction="newer",
            limit=2,
        ),
        group_context,
    )
    assert _ids(newer) == ["g4", "g5"] and newer_more is True

@pytest.mark.asyncio
async def test_search_chat_history_exposes_sqlite_next_cursor_and_invalid_cursor_error(chatrecorder_sql):
    context = {"group_id": 123, "user_id": 7, "self_id": 99}
    first = await history_runtime.search_chat_history(
        history_runtime.SearchHistoryInput(limit=2), context,
    )
    assert first["success"] is True
    assert first["data"]["source"] == "chatrecorder"
    assert _ids(first["data"]["records"]) == ["g5", "g6"]
    next_cursor = first["data"]["next_cursor"]
    assert next_cursor["cursor_id"] == 5
    assert next_cursor["direction"] == "older"

    second = await history_runtime.search_chat_history(
        history_runtime.SearchHistoryInput(
            limit=2,
            direction="older",
            cursor_time=next_cursor["cursor_time"],
            cursor_id=next_cursor["cursor_id"],
        ),
        context,
    )
    assert _ids(second["data"]["records"]) == ["g3", "g4"]
    assert second["data"]["next_cursor"]["cursor_id"] == 3

    with pytest.raises(ValueError, match="cursor_time_invalid"):
        await history_runtime._query_chatrecorder(
            history_runtime.SearchHistoryInput(cursor_time="not-a-time", cursor_id=3),
            context,
        )
