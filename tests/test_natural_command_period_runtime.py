import asyncio
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

import bot  # noqa: F401
import src.services.wordcloud as wordcloud_module
from src.services.registry import _check_action_permissions, _resolve_service_action_meta
from src.services.wordcloud import WordcloudService
from src.support.timezone import BOT_TIMEZONE


NOW = datetime(2026, 1, 2, 15, 30, 45, 123456, tzinfo=BOT_TIMEZONE)


def _event(text):
    return GroupMessageEvent(
        time=0,
        self_id=99,
        post_type="message",
        message_type="group",
        sub_type="normal",
        user_id=7,
        group_id=123,
        message_id=42,
        message=Message(text),
        raw_message=text,
        font=0,
        sender={
            "user_id": 7,
            "nickname": "测试成员",
            "card": "",
            "role": "member",
        },
    )


def _at(month, day, hour=0, minute=0, second=0, microsecond=0, year=2026):
    return datetime(
        year, month, day, hour, minute, second, microsecond, tzinfo=BOT_TIMEZONE
    )


RANGES = {
    "今日词云": (_at(1, 2), NOW),
    "昨日词云": (_at(1, 1), _at(1, 2)),
    "本周词云": (_at(12, 29, year=2025), NOW),
    "上周词云": (_at(12, 22, year=2025), _at(12, 29, year=2025)),
    "本月词云": (_at(1, 1), NOW),
    "上月词云": (_at(12, 1, year=2025), _at(1, 1)),
    "年度词云": (_at(1, 1), NOW),
    "历史词云": (datetime.fromtimestamp(0, tz=BOT_TIMEZONE), NOW),
}


CASES = (
    ("今日词云", "wordcloud_today", "看看今天的词云"),
    ("昨日词云", "wordcloud_yesterday", "麻烦看看昨天的词云"),
    ("本周词云", "wordcloud_this_week", "看看这周的词云"),
    ("上周词云", "wordcloud_last_week", "雪豹，帮我看看上星期的词云"),
    ("本月词云", "wordcloud_this_month", "看看这个月的词云"),
    ("上月词云", "wordcloud_last_month", "帮我看看上个月的词云"),
    ("年度词云", "wordcloud_year", "看看今年的词云"),
    ("历史词云", "wordcloud_history", "雪豹，看看历史的词云"),
)


class _Group:
    group_id = 123

    def __init__(self):
        self.sent = []

    async def send_msg(self, message, **kwargs):
        self.sent.append((message, kwargs))


@pytest.mark.parametrize(("command", "action", "raw"), CASES, ids=[row[0] for row in CASES])
def test_wordcloud_periods_use_exact_range_once_and_allow_members(
    command,
    action,
    raw,
    monkeypatch,
):
    service = object.__new__(WordcloudService)
    service.group = _Group()
    service._config = {"enabled": True}
    sent = AsyncMock()
    service._send_wordcloud = sent
    event = _event(raw)

    monkeypatch.setattr(wordcloud_module, "get_datetime_now_with_timezone", lambda: NOW)
    monkeypatch.setattr(
        wordcloud_module.plugin_config,
        "wordcloud_default_personal",
        False,
        raising=False,
    )

    method = getattr(WordcloudService, action)
    meta = _resolve_service_action_meta(WordcloudService, action, method)
    assert meta and meta["cmd"] == command
    allowed, reason = asyncio.run(
        _check_action_permissions(
            service,
            action_meta=meta,
            event=event,
        )
    )
    assert (allowed, reason) == (True, "")

    if action == "wordcloud_history":
        asyncio.run(method(service, event, Message("")))
    else:
        asyncio.run(method(service, event))

    assert sent.await_count == 1
    start, stop = RANGES[command]
    assert sent.await_args.kwargs == {
        "event": event,
        "start": start,
        "stop": stop,
        "scope": "group",
    }
    assert service.group.sent == []
