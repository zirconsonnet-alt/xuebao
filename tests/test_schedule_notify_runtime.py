import asyncio
from datetime import datetime, timedelta
from unittest.mock import Mock

from src.services._schedule import policy
from src.support.timezone import BOT_TIMEZONE


class _Clock:
    current = datetime(2026, 12, 27, 12, 0, 20, tzinfo=BOT_TIMEZONE)

    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return cls.current.replace(tzinfo=None)
        return cls.current.astimezone(tz)


class _StateDB:
    def __init__(self):
        self.entries = {}

    def get_service_state_entry(self, service, scope, key):
        return self.entries.get((service, scope, key))

    def upsert_service_state_entry(self, service, scope, key, value):
        self.entries[(service, scope, key)] = dict(value)


class _Group:
    group_id = 123

    def __init__(self):
        self.db = _StateDB()
        self.sent = []

    async def send_msg(self, message, **kwargs):
        self.sent.append((message, kwargs))
        return {"message_id": len(self.sent)}


def test_fourth_notification_waits_for_next_minute_without_replaying_callback(monkeypatch):
    _Clock.current = datetime(2026, 12, 27, 12, 0, 20, tzinfo=BOT_TIMEZONE)
    policy._locks.clear()
    monkeypatch.setattr(policy, "datetime", _Clock)

    real_sleep = asyncio.sleep
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)
        _Clock.current += timedelta(seconds=seconds)
        await real_sleep(0)

    monkeypatch.setattr(policy.asyncio, "sleep", fake_sleep)
    group = _Group()
    business_callback = Mock()

    async def run_job(index):
        business_callback(index)
        await policy.notify(group, f"结果-{index}", at_user_id=index)

    async def run():
        await asyncio.gather(*(run_job(index) for index in range(1, 5)))

    asyncio.run(run())

    assert sleeps == [40]
    assert business_callback.call_count == 4
    assert [message for message, _kwargs in group.sent] == [
        "结果-1",
        "结果-2",
        "结果-3",
        "结果-4",
    ]
    assert [kwargs for _message, kwargs in group.sent] == [
        {"at_user_id": 1},
        {"at_user_id": 2},
        {"at_user_id": 3},
        {"at_user_id": 4},
    ]
    assert group.db.entries[("schedule", "notifications", "current")] == {
        "minute": "202612271201",
        "count": 1,
    }


def test_notification_counter_is_persisted_by_group(monkeypatch):
    _Clock.current = datetime(2026, 12, 27, 12, 0, 5, tzinfo=BOT_TIMEZONE)
    policy._locks.clear()
    monkeypatch.setattr(policy, "datetime", _Clock)
    group = _Group()

    for index in range(3):
        asyncio.run(policy.notify(group, f"第{index + 1}条"))

    assert group.db.entries[("schedule", "notifications", "current")] == {
        "minute": "202612271200",
        "count": 3,
    }
    assert [message for message, _kwargs in group.sent] == ["第1条", "第2条", "第3条"]
