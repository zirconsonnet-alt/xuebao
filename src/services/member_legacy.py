"""群成员退群积分遗产通知与首名领取。"""

from nonebot.adapters.onebot.v11 import GroupDecreaseNoticeEvent, GroupMessageEvent

from src.support.group import get_group_member_info_cached


def _event_key(event):
    return (
        f"{int(event.group_id)}:{int(event.user_id)}:"
        f"{int(getattr(event, 'time', 0) or 0)}:"
        f"{str(getattr(event, 'sub_type', '') or '')}"
    )


async def _display_name(bot, group, user_id):
    cached = group.db.get_member_profile_name(user_id)
    if cached:
        return cached
    try:
        member = await get_group_member_info_cached(
            bot,
            group_id=group.group_id,
            user_id=user_id,
        )
        return str(
            member.get("card")
            or member.get("nickname")
            or f"QQ {user_id}"
        )
    except Exception:
        return f"QQ {user_id}"


async def notify_member_legacy(bot, manager, event: GroupDecreaseNoticeEvent):
    if not getattr(event, "group_id", None):
        return None
    if int(event.user_id) == int(event.self_id):
        return None
    group = manager.get_group(
        event.group_id,
        self_id=event.self_id,
    )
    display_name = await _display_name(bot, group, event.user_id)
    legacy = group.db.create_member_legacy(
        user_id=event.user_id,
        display_name=display_name,
        event_key=_event_key(event),
    )
    if legacy is None:
        return None
    await group.send_msg(
        f"😿 {legacy['display_name']}离开了群聊。\n"
        f"💎 积分遗产：{legacy['points']} 分\n"
        "第一个说“我要继承积分”或发送“扣1”的群友将继承全部积分。"
    )
    return legacy


def _is_claim(event):
    message = getattr(event, "original_message", None) or event.get_message()
    if any(s.type != "text" and not (s.type == "at" and str(s.data.get("qq")) == str(event.self_id)) for s in message):
        return False
    return message.extract_plain_text().strip().removeprefix("雪豹").lstrip("，, ").rstrip("。！!") in {
        "扣1", "我要继承积分", "我来继承积分", "我要领取积分遗产", "我来领取这笔积分", "领这笔积分",
    }


def should_handle_legacy_claim(manager, event: GroupMessageEvent) -> bool:
    if not getattr(event, "group_id", None):
        return False
    if not _is_claim(event):
        return False
    group = manager.get_group(
        event.group_id,
        self_id=event.self_id,
    )
    return group.db.has_pending_member_legacy()


async def claim_member_legacy(manager, event: GroupMessageEvent):
    if not getattr(event, "group_id", None):
        return None
    if not _is_claim(event):
        return None
    group = manager.get_group(
        event.group_id,
        self_id=event.self_id,
    )
    result = group.db.claim_member_legacy(
        claimant_id=event.user_id,
    )
    if result is None:
        return None
    sender = getattr(event, "sender", None)
    claimant_name = str(
        getattr(sender, "card", "")
        or getattr(sender, "nickname", "")
        or event.user_id
    )
    action = "成功扣1" if event.get_message().extract_plain_text().strip() == "扣1" else "领取成功"
    await group.send_msg(
        f"🎉 {claimant_name} {action}，"
        f"继承了 {result['display_name']} 留下的 "
        f"{result['points']} 积分。"
    )
    return result


__all__ = [
    "claim_member_legacy",
    "notify_member_legacy",
    "should_handle_legacy_claim",
]
