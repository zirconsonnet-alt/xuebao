"""入群申请群投票：通知、24 小时有效期和投票放行。"""

import asyncio
import time

from arclet.alconna import Alconna
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot_plugin_alconna import on_alconna

from src.vendors.nonebot_plugin_law.manager import VoteManager
from src.vendors.nonebot_plugin_law.runtime import (
    build_vote_handler,
    wait_for_condition,
)
from src.vendors.nonebot_plugin_law.service import build_vote_metadata_facade


JOIN_NOTICE_TTL_SECONDS = 24 * 60 * 60
JOIN_VOTE_SECONDS = 5 * 60
JOIN_VOTE_MIN_VOTERS = 5


def _message_id(receipt):
    if isinstance(receipt, dict):
        return int(receipt.get("message_id") or 0)
    return int(getattr(receipt, "message_id", 0) or 0)


async def send_join_review_notification(
    service,
    event,
    *,
    display_name,
    answer_status,
):
    review = service.group.db.create_join_review_request(
        requester_id=event.user_id,
        request_flag=event.flag,
        sub_type=event.sub_type,
        display_name=display_name,
        comment=event.comment,
        ttl_seconds=JOIN_NOTICE_TTL_SECONDS,
    )
    if review is None or review.get("notification_message_id"):
        return review
    comment = " ".join(str(event.comment or "").split())[:200]
    receipt = await service.group.send_msg(
        f"📥 {display_name} 申请入群\n"
        f"审核状态：{answer_status}\n"
        f"申请说明：{comment or '无'}\n"
        "引用本条消息并发送“处理入群”即可发起群投票。\n"
        "本条通知有效期为 24 小时。"
    )
    message_id = _message_id(receipt)
    if message_id:
        service.group.db.attach_join_review_notification(
            review["request_id"],
            message_id,
        )
        review["notification_message_id"] = message_id
    return review


def _referenced_notification_id(event):
    reply = getattr(event, "reply", None)
    if reply is None:
        return 0
    return int(getattr(reply, "message_id", 0) or 0)


def should_handle_join_review_reply(manager, event: GroupMessageEvent):
    if not getattr(event, "group_id", None):
        return False
    if event.get_message().extract_plain_text().strip() not in {"处理入群", "发起入群投票", "帮我发起这条入群申请的投票", "对这条申请发起表决"}:
        return False
    notification_id = _referenced_notification_id(event)
    if not notification_id:
        return False
    group = manager.get_group(
        event.group_id,
        self_id=event.self_id,
    )
    review = group.db.get_join_review_by_notification(notification_id)
    return bool(
        review
        and review["status"] == "pending"
        and float(review["notification_expires_at"]) > time.time()
    )


async def start_join_review_vote(bot, manager, event: GroupMessageEvent):
    if not getattr(event, "group_id", None):
        return None
    notification_id = _referenced_notification_id(event)
    if not notification_id:
        return None
    group = manager.get_group(
        event.group_id,
        self_id=event.self_id,
    )
    if group.is_voting:
        await group.send_msg("本群已有投票活动正在进行。")
        return None
    review = group.db.claim_join_review_for_vote(
        notification_message_id=notification_id,
        vote_duration_seconds=JOIN_VOTE_SECONDS,
    )
    if review is None:
        return None
    if review["status"] == "expired":
        await group.send_msg("这条入群通知已超过 24 小时，无法再发起投票。")
        return None
    if review["status"] != "voting":
        await group.send_msg("这次入群申请已经在处理或已结束。")
        return None
    group.set_voting(True)
    try:
        asyncio.create_task(
            _run_join_review_vote(
                bot,
                group,
                review,
                initiator_id=event.user_id,
            )
        )
    except Exception as exc:
        group.set_voting(False)
        group.db.finish_join_review_request(
            review["request_id"],
            "rejected",
        )
        print(f"[入群投票] 启动失败: {exc}")
        await group.send_msg("入群投票启动失败，请联系管理员处理。")
        return None
    return review


def _vote_passed(vote_manager):
    if len(vote_manager.voted_users) < JOIN_VOTE_MIN_VOTERS:
        return False
    agree = vote_manager.options[1]["votes"]
    disagree = vote_manager.options[2]["votes"]
    return agree > disagree


async def _run_join_review_vote(bot, group, review, *, initiator_id):
    metadata = build_vote_metadata_facade(group)
    session_key = (
        f"join_review:{group.group_id}:{review['request_id']}"
    )
    vote_manager = VoteManager()
    vote_manager.configure_session(
        vote_repo=metadata.vote_repo,
        session_key=session_key,
    )
    vote_manager.set_option(1, "同意")
    vote_manager.set_option(2, "不同意")
    matcher = None
    final_status = None
    try:
        started = metadata.start_vote_session(
            actor_id=initiator_id,
            session_key=session_key,
            flow="join_review_vote",
            ttl_seconds=JOIN_VOTE_SECONDS + 300,
            idempotency_key=(
                f"join_review:{group.group_id}:"
                f"{review['request_id']}:{initiator_id}"
            ),
            initial_data={"request_id": review["request_id"]},
            audit_context={
                "requester_id": review["requester_id"],
                "request_flag": review["request_flag"],
            },
        )
        if not started:
            group.db.finish_join_review_request(
                review["request_id"],
                "rejected",
            )
            final_status = "rejected"
            await group.send_msg("无法创建入群投票，可能已经发起过。")
            return
        matcher = on_alconna(Alconna(r"re:^[12]$"))
        matcher.append_handler(
            build_vote_handler(vote_manager, group)
        )
        await group.send_msg(
            f"🗳️ 关于是否允许 {review['display_name']} 入群的投票已开始。\n"
            "1. 同意；2. 不同意。\n"
            f"投票持续 {JOIN_VOTE_SECONDS // 60} 分钟，"
            f"至少 {JOIN_VOTE_MIN_VOTERS} 人参与才有效。"
        )
        await wait_for_condition(
            lambda: len(vote_manager.voted_users) < JOIN_VOTE_MIN_VOTERS,
            JOIN_VOTE_SECONDS,
        )
        if _vote_passed(vote_manager):
            try:
                await bot.set_group_add_request(
                    flag=review["request_flag"],
                    sub_type=review["sub_type"],
                    approve=True,
                )
            except Exception as exc:
                print(f"[入群投票] 平台审批失败: {exc}")
                group.db.finish_join_review_request(
                    review["request_id"],
                    "rejected",
                )
                final_status = "rejected"
                await group.send_msg(
                    "入群投票已通过，但平台审批失败，请联系管理员处理。"
                )
                return
            group.db.finish_join_review_request(
                review["request_id"],
                "approved",
            )
            final_status = "approved"
            await group.send_msg(
                f"✅ 入群投票通过，{review['display_name']} 已获准入群。"
            )
        else:
            group.db.finish_join_review_request(
                review["request_id"],
                "rejected",
            )
            final_status = "rejected"
            await group.send_msg(
                f"❌ 入群投票未通过，{review['display_name']} 暂未获准入群。"
            )
    except Exception as exc:
        if final_status is None:
            group.db.finish_join_review_request(
                review["request_id"],
                "rejected",
            )
        print(f"[入群投票] 执行失败: {exc}")
        try:
            await group.send_msg("入群投票执行失败，请联系管理员处理。")
        except Exception:
            pass
    finally:
        group.set_voting(False)
        try:
            metadata.finish_vote_session(
                actor_id=initiator_id,
                session_key=session_key,
            )
        except Exception as exc:
            print(f"[入群投票] 结束投票会话失败: {exc}")
        if matcher is not None:
            try:
                matcher.destroy()
            except Exception:
                pass


__all__ = [
    "JOIN_NOTICE_TTL_SECONDS",
    "JOIN_VOTE_MIN_VOTERS",
    "JOIN_VOTE_SECONDS",
    "send_join_review_notification",
    "should_handle_join_review_reply",
    "start_join_review_vote",
]
