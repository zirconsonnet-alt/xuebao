"""邀请声望奖励与声望头衔。"""

from datetime import datetime, timedelta
import time

from nonebot.adapters.onebot.v11 import GroupIncreaseNoticeEvent

from src.support.reputation import (
    DAILY_INVITE_REPUTATION_LIMIT,
    REPUTATION_MAX,
    format_reputation,
    reputation_title,
)
from src.support.timezone import BOT_TIMEZONE


INVITE_REPUTATION_RETENTION_SECONDS = 24 * 60 * 60


def queue_invite_reputation(
    group,
    event: GroupIncreaseNoticeEvent,
) -> bool:
    if str(getattr(event, "sub_type", "")) != "invite":
        return False
    inviter_id = int(getattr(event, "operator_id", 0) or 0)
    invitee_id = int(getattr(event, "user_id", 0) or 0)
    bot_id = int(getattr(event, "self_id", 0) or 0)
    if (
        inviter_id <= 0
        or invitee_id <= 0
        or inviter_id == invitee_id
        or inviter_id == bot_id
        or invitee_id == bot_id
    ):
        return False
    current = float(getattr(event, "time", 0) or time.time())
    return group.db.create_reputation_invite_reward(
        inviter_id=inviter_id,
        invitee_id=invitee_id,
        due_at=current + INVITE_REPUTATION_RETENTION_SECONDS,
    )


async def settle_due_invite_reputation(
    bot,
    group,
    *,
    now: float | None = None,
) -> int:
    current = time.time() if now is None else float(now)
    rewards = group.db.list_due_reputation_invite_rewards(
        now=current,
    )
    awarded = 0
    local_date = datetime.now(BOT_TIMEZONE).date().isoformat()
    for reward in rewards:
        try:
            await bot.get_group_member_info(
                group_id=group.group_id,
                user_id=int(reward["invitee_id"]),
            )
        except Exception:
            group.db.finish_reputation_invite_reward(
                reward_id=int(reward["reward_id"]),
                status="invalid",
                reason="invitee_not_in_group",
            )
            continue

        inviter_id = int(reward["inviter_id"])
        daily_count = group.db.count_daily_reputation_invite_rewards(
            inviter_id=inviter_id,
            local_date=local_date,
        )
        if daily_count >= DAILY_INVITE_REPUTATION_LIMIT:
            group.db.finish_reputation_invite_reward(
                reward_id=int(reward["reward_id"]),
                status="capped",
                reason="daily_limit",
            )
            continue

        inserted, balance = group.db.grant_reputation(
            user_id=inviter_id,
            amount=1,
            reason="invite_reputation",
            ref_type="invite_reward",
            ref_id=str(reward["reward_id"]),
            idempotency_key=(
                f"reputation:invite:{group.group_id}:"
                f"{reward['reward_id']}"
            ),
        )
        if not inserted:
            existing = group.db.get_ledger_entry(
                idempotency_key=(
                    f"reputation:invite:{group.group_id}:"
                    f"{reward['reward_id']}"
                )
            )
            if existing is None and balance >= REPUTATION_MAX:
                group.db.finish_reputation_invite_reward(
                    reward_id=int(reward["reward_id"]),
                    status="capped",
                    reason="reputation_max",
                )
                continue
            if existing is None:
                group.db.finish_reputation_invite_reward(
                    reward_id=int(reward["reward_id"]),
                    status="failed",
                    reason="ledger_write_failed",
                )
                continue
        group.db.finish_reputation_invite_reward(
            reward_id=int(reward["reward_id"]),
            status="rewarded",
        )
        awarded += 1
    return awarded


def reputation_summary(group, user_id: int) -> str:
    score = group.db.get_balance(
        user_id=int(user_id),
        currency="honor",
    )
    title = reputation_title(score)
    return f"声望：{format_reputation(score)}\n当前头衔：{title}"


async def apply_reputation_group_title(
    group,
    user_id: int,
) -> tuple[bool, str]:
    score = group.db.get_balance(
        user_id=int(user_id),
        currency="honor",
    )
    title = reputation_title(score)
    if score < 5:
        return False, "声望不足 5，暂时没有可佩戴的声望头衔。"
    try:
        await group.set_special_title(int(user_id), title)
    except Exception:
        return False, "声望头衔同步失败，请确认雪豹拥有设置群头衔的权限。"
    return True, f"已佩戴声望头衔：{title}"


__all__ = [
    "INVITE_REPUTATION_RETENTION_SECONDS",
    "apply_reputation_group_title",
    "queue_invite_reputation",
    "reputation_summary",
    "settle_due_invite_reputation",
]
