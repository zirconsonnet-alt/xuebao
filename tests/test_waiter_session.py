from pathlib import Path
import sys
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.support import waiter_session


def event(message_id=1):
    return SimpleNamespace(
        self_id=99,
        group_id=123,
        user_id=7,
        message_id=message_id,
    )


def test_new_command_session_invalidates_previous_command_waiter():
    waiter_session.reset_waiter_sessions()
    first_event = event(1)
    second_event = event(2)

    key = waiter_session.claim_waiter_session(
        event=first_event,
        owner=first_event,
    )
    assert waiter_session.waiter_session_is_current(key, first_event)

    waiter_session.claim_waiter_session(
        event=second_event,
        owner=second_event,
    )
    assert not waiter_session.waiter_session_is_current(key, first_event)
    assert waiter_session.waiter_session_is_current(
        waiter_session._event_key(second_event),
        second_event,
    )


def test_multiple_waiters_from_same_command_session_remain_valid():
    waiter_session.reset_waiter_sessions()
    command_event = event(3)

    first_key = waiter_session.claim_waiter_session(
        event=command_event,
        owner=command_event,
    )
    second_key = waiter_session.claim_waiter_session(
        event=command_event,
        owner=command_event,
    )

    assert first_key == second_key
    assert waiter_session.waiter_session_is_current(first_key, command_event)
    assert waiter_session.waiter_session_is_current(second_key, command_event)


def test_waiter_sessions_are_isolated_by_group_and_user():
    waiter_session.reset_waiter_sessions()
    first_event = event(4)
    other_group = SimpleNamespace(self_id=99, group_id=456, user_id=7)
    other_user = SimpleNamespace(self_id=99, group_id=123, user_id=8)

    waiter_session.claim_waiter_session(event=first_event, owner=first_event)
    waiter_session.claim_waiter_session(event=other_group, owner=other_group)
    waiter_session.claim_waiter_session(event=other_user, owner=other_user)

    assert waiter_session.waiter_session_is_current(
        waiter_session._event_key(first_event),
        first_event,
    )
    assert waiter_session.waiter_session_is_current(
        waiter_session._event_key(other_group),
        other_group,
    )
    assert waiter_session.waiter_session_is_current(
        waiter_session._event_key(other_user),
        other_user,
    )


def test_quoted_menu_is_routed_and_unfinished_waiter_resumes():
    waiter_session.reset_waiter_sessions()
    first, second, incoming = event(1), event(2), event(3)
    key = waiter_session._event_key(first)
    with waiter_session._waiting_for(key, first, 21) as old:
        with waiter_session._waiting_for(key, second, 22) as new:
            assert not waiter_session._accepts(key, old, incoming)
            assert waiter_session._accepts(key, new, incoming)
            incoming.reply = SimpleNamespace(message_id=21)
            assert waiter_session._accepts(key, old, incoming)
            assert not waiter_session._accepts(key, new, incoming)
            incoming.user_id = 999
            assert not waiter_session._accepts(key, old, incoming)
        assert waiter_session._accepts(key, old, event(4))
    assert not waiter_session._accepts(key, old, event(5))


def test_expired_waiter_is_never_restored():
    waiter_session.reset_waiter_sessions()
    key = waiter_session._event_key(event())
    old = waiter_session._waiting_for(key, event(1), 21)
    first = old.__enter__()
    with waiter_session._waiting_for(key, event(2), 22) as second:
        old.__exit__(None, None, None)
        assert not waiter_session._accepts(key, first, event(3))
        assert waiter_session._accepts(key, second, event(3))
    assert key not in waiter_session._active_owners


def test_waiter_wrapper_releases_on_cancellation_and_routes_real_receipt(monkeypatch):
    import asyncio
    import sys

    def fake_waiter(waits, **kwargs):
        def decorate(func):
            async def wait(**options):
                started.set()
                await finish.wait()
            return SimpleNamespace(wait=wait, rule=kwargs["rule"])
        return decorate

    monkeypatch.setitem(sys.modules, "nonebot_plugin_waiter", SimpleNamespace(waiter=fake_waiter))
    monkeypatch.setattr(waiter_session, "_installed", False)
    waiter_session.reset_waiter_sessions()
    waiter_session.install_waiter_arbitration()
    origin = event(1)
    monkeypatch.setattr(waiter_session, "_current_context", lambda: (origin, object()))
    started, finish = asyncio.Event(), asyncio.Event()

    async def run():
        waiter_session.remember_prompt(origin, {"message_id": 50})
        waiter = sys.modules["nonebot_plugin_waiter"].waiter(["message"])(lambda: None)
        task = asyncio.create_task(waiter.wait())
        await started.wait()
        incoming = event(2)
        incoming.reply = SimpleNamespace(message_id=51)
        assert not await waiter.rule(None, incoming, {})
        incoming.reply.message_id = 50
        assert await waiter.rule(None, incoming, {})
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert not await waiter.rule(None, incoming, {})
        assert not waiter_session._waiting

    asyncio.run(run())
