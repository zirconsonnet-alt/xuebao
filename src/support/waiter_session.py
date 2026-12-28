"""按群聊用户和功能会话隔离 waiter 的消息消费权。"""

import inspect
import asyncio
from contextvars import ContextVar
from contextlib import contextmanager

from nonebot.internal.matcher import current_event, current_matcher


_active_owners = {}
_waiting = {}
_next_prompt = ContextVar("waiter_prompt", default=None)


def remember_prompt(event, receipt):
    message_id = receipt.get("message_id") if isinstance(receipt, dict) else getattr(receipt, "message_id", receipt)
    _next_prompt.set((_event_key(event), message_id))


@contextmanager
def _waiting_for(key, owner, prompt=None):
    """只在等待期间占用输入。旧等待的原始超时不会被暂停或重置。"""
    token = object()
    entries = _waiting.setdefault(key, [])
    entry = (token, owner, prompt)
    entries.append(entry)
    _active_owners[key] = owner
    try:
        yield token
    finally:
        entries.remove(entry)
        if entries:
            _active_owners[key] = entries[-1][1]
        else:
            _waiting.pop(key, None)
            _active_owners.pop(key, None)


def _accepts(key, token, event):
    entries = _waiting.get(key, ())
    if not entries:
        return False
    reply_id = getattr(getattr(event, "reply", None), "message_id", None)
    if reply_id:
        for candidate, _, prompt in reversed(entries):
            if prompt and str(prompt) == str(reply_id):
                return candidate is token and _event_key(event) == key
        if entries[-1][2]:
            return False
    return entries[-1][0] is token



_installed = False


def _event_key(event):
    if event is None:
        return None
    self_id = getattr(event, "self_id", None)
    user_id = getattr(event, "user_id", None)
    if self_id in (None, "") or user_id in (None, ""):
        return None
    group_id = getattr(event, "group_id", None)
    return (
        str(self_id),
        int(group_id or 0),
        int(user_id),
    )


def _current_context():
    try:
        event = current_event.get()
    except LookupError:
        event = None
    try:
        matcher = current_matcher.get()
    except LookupError:
        matcher = None
    return event, matcher


def claim_waiter_session(*, event, owner):
    key = _event_key(event)
    if key is None or owner is None:
        return None
    _active_owners[key] = owner
    return key


def waiter_session_is_current(key, owner):
    return key is not None and owner is not None and _active_owners.get(key) is owner


def reset_waiter_sessions():
    _active_owners.clear()
    _waiting.clear()
    _next_prompt.set(None)


async def _rule_result(rule, bot, event, state):
    if rule is None:
        return True
    result = rule(bot, event, state)
    if inspect.isawaitable(result):
        result = await result
    return bool(result)


def install_waiter_arbitration():
    global _installed
    if _installed:
        return
    import nonebot_plugin_waiter as waiter_plugin

    original_waiter = waiter_plugin.waiter

    def arbitrated_waiter(
        waits,
        matcher=None,
        parameterless=None,
        keep_session=False,
        rule=None,
        permission=None,
        block=True,
    ):
        origin_event, origin_matcher = _current_context()

        def decorate(func):
            owner = origin_event or (
                asyncio.current_task(),
                origin_matcher,
                func.__module__,
                func.__qualname__,
            )
            key = _event_key(origin_event)
            token = None

            async def current_session_rule(bot, event, state):
                if key is not None and not _accepts(key, token, event):
                    return False
                return await _rule_result(rule, bot, event, state)

            session = original_waiter(
                waits,
                matcher=matcher,
                parameterless=parameterless,
                keep_session=keep_session,
                rule=current_session_rule if key is not None else rule,
                permission=permission,
                block=block,
            )(func)
            if key is not None:
                wait = session.wait

                async def scoped_wait(*args, **kwargs):
                    nonlocal token
                    pending = _next_prompt.get()
                    _next_prompt.set(None)
                    prompt = pending[1] if pending and pending[0] == key else None
                    with _waiting_for(key, owner, prompt) as token:
                        return await wait(*args, **kwargs)

                session.wait = scoped_wait
            return session

        return decorate

    waiter_plugin.waiter = arbitrated_waiter
    _installed = True


__all__ = [
    "claim_waiter_session",
    "install_waiter_arbitration",
    "reset_waiter_sessions",
    "waiter_session_is_current",
]
