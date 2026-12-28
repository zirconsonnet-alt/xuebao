import time
import asyncio
from contextvars import ContextVar
from nonebot.matcher import current_event
from typing import Callable, Optional

from nonebot import on_message
from nonebot_plugin_waiter import waiter
from nonebot.adapters.onebot.v11 import MessageEvent, GroupMessageEvent


async def wait_for(wait_time):
    @waiter(waits=["message"], keep_session=True, block=True)
    async def _(event: MessageEvent):
        return event.get_message().extract_plain_text().strip()
    result = await _.wait(timeout=wait_time, default='')
    return result


_latest = ContextVar("learning_input", default=None)


async def confirm_learning_write(action, subject, detail, *, event=None):
    from src.services.registry import service_manager
    from src.services.feature_catalog import feature_for_action, feature_enabled
    from src.services.feature_hierarchy import command_enabled
    from src.support.authorization import confirm
    from src.support.core import Services
    event = event or _latest.get()
    if event is None:
        return False
    service = await service_manager.get_service(event.group_id, Services.Reminder, self_id=event.self_id)
    feature = feature_for_action(Services.Reminder, action)

    def available():
        return (service.enabled and str(service.target_user_id) == str(event.user_id)
                and service.is_feature_enabled(action)
                and (not feature or feature_enabled(service.group, feature, service_manager)
                     and command_enabled(service.group, feature, action)))

    if not available():
        await service.group.send_msg("学习记录绑定或功能状态已变化，未保存。")
        return False
    preview = f"群 {event.group_id} · 用户 {event.user_id}\n{detail}"
    if not await confirm(service.group, event, subject, preview):
        return False
    if not available():
        await service.group.send_msg("学习记录绑定或功能状态已变化，未保存。")
        return False
    return True


async def wait_for_plus(user_id: int, group_id: int, wait_time: float) -> Optional[GroupMessageEvent]:
    user_input: Optional[GroupMessageEvent] = None

    handled = False
    account = getattr(current_event.get(None), "self_id", None)
    async def _checker(event: GroupMessageEvent) -> bool:
        if event.user_id != user_id or event.group_id != group_id or account and event.self_id != account:
            return False
        message = getattr(event, "original_message", None) or event.get_message()
        if any(seg.type == "at" and str(seg.data.get("qq")) != str(event.self_id) for seg in message):
            return False
        return not message.extract_plain_text().strip().startswith(("/", "／", "*"))
    matcher = on_message(rule=_checker)

    async def _handler(e: GroupMessageEvent):
        nonlocal user_input, handled
        if not handled:
            user_input = e
            handled = True
    matcher.append_handler(_handler)
    try:
        timed_out = await wait_for_condition(lambda: handled, wait_time)
        result = None if timed_out else user_input
        _latest.set(result)
        return result
    finally:
        matcher.destroy()


async def wait_for_condition(
    condition_checker: Callable[[], bool],
    max_wait: float
) -> bool:
    start_time = time.time()
    while not condition_checker():
        if time.time() - start_time > max_wait:
            return True
        await asyncio.sleep(0.1)
    return False
