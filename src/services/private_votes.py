"""群内表决的私聊投票运行时。"""

from dataclasses import dataclass
import re
import time
from types import SimpleNamespace
from typing import Any, Callable, Optional

from nonebot.adapters.onebot.v11 import PrivateMessageEvent


@dataclass
class ActivePrivateVote:
    vote_id: str
    group_id: int
    title: str
    options: dict[int, str]
    vote_manager: Any
    on_vote_success: Optional[Callable[[int, int], bool]] = None

    def cast(self, user_id: int, choice: int) -> tuple[bool, str]:
        if choice not in self.options:
            return False, "该选项不存在。"
        if not self.vote_manager.vote(int(user_id), int(choice)):
            return False, "你已经投过票了。"
        if self.on_vote_success:
            try:
                self.on_vote_success(int(user_id), int(choice))
            except Exception:
                pass
        return True, f"已记录你的选择：{self.options[choice]}"


_ACTIVE_PRIVATE_VOTES: dict[str, ActivePrivateVote] = {}


def register_private_vote(vote: ActivePrivateVote) -> None:
    _ACTIVE_PRIVATE_VOTES[vote.vote_id] = vote


def unregister_private_vote(vote_id: str) -> None:
    _ACTIVE_PRIVATE_VOTES.pop(str(vote_id), None)


def clear_private_votes() -> None:
    _ACTIVE_PRIVATE_VOTES.clear()


def active_private_votes() -> list[ActivePrivateVote]:
    return list(_ACTIVE_PRIVATE_VOTES.values())


def has_active_private_vote() -> bool:
    return bool(_ACTIVE_PRIVATE_VOTES)


def parse_private_vote_message(text: str) -> tuple[int, int] | None:
    value = str(text or "").strip()
    direct = re.fullmatch(r"(\d+)", value)
    if direct:
        return 0, int(direct.group(1))
    command = re.fullmatch(
        r"(?:投票|表决|我投票给|我投)\s*(?:(\d{5,12})\s+)?(\d+)",
        value,
    )
    if not command:
        return None
    group_id = int(command.group(1) or 0)
    choice = int(command.group(2))
    return group_id, choice


async def is_group_member(bot, group_id: int, user_id: int) -> bool:
    try:
        await bot.get_group_member_info(
            group_id=int(group_id),
            user_id=int(user_id),
        )
        return True
    except Exception:
        return False


async def handle_private_vote(
    bot,
    event: PrivateMessageEvent,
) -> bool:
    parsed = parse_private_vote_message(
        event.get_message().extract_plain_text()
    )
    if parsed is None:
        return False
    requested_group_id, choice = parsed
    candidates = [
        vote
        for vote in active_private_votes()
        if not requested_group_id or vote.group_id == requested_group_id
    ]
    if not candidates:
        return False

    member_candidates = []
    for vote in candidates:
        from .community_governance import bot_is_group_owner

        group = SimpleNamespace(
            group_id=vote.group_id,
            self_id=getattr(bot, "self_id", 0),
        )
        if not await bot_is_group_owner(bot, group):
            continue
        if await is_group_member(
            bot,
            vote.group_id,
            event.user_id,
        ):
            member_candidates.append(vote)
    if not member_candidates:
        return False
    if len(member_candidates) > 1:
        lines = ["你有多个群正在表决，请发送“投票 群号 选项”："]
        lines.extend(
            f"- {vote.group_id}：{vote.title}"
            for vote in member_candidates
        )
        await bot.send_private_msg(
            user_id=event.user_id,
            message="\n".join(lines),
        )
        return True

    vote = member_candidates[0]
    if choice not in vote.options:
        await bot.send_private_msg(user_id=event.user_id, message="该选项不存在。")
        return True
    from src.support.authorization import offer
    option = vote.options[choice]

    async def cast():
        if (_ACTIVE_PRIVATE_VOTES.get(vote.vote_id) is not vote or vote.options.get(choice) != option
                or not await is_group_member(bot, vote.group_id, event.user_id)
                or not await bot_is_group_owner(bot, SimpleNamespace(group_id=vote.group_id, self_id=event.self_id))):
            return {"message": "表决已结束或资格变化，未投票。"}
        ok, message = vote.cast(event.user_id, choice)
        return {"success": ok, "message": f"【{vote.group_id}】{vote.title}\n{message}"}

    await offer(bot, event, f"群 {vote.group_id} 表决 · {vote.title}", f"选择 {choice} · {option}", cast)
    return True


async def group_has_active_mutes(group) -> bool:
    try:
        members = await group.get_group_member_list()
    except Exception:
        return False
    now = int(time.time())
    for member in members or []:
        try:
            until = int(
                member.get("shut_up_timestamp")
                or member.get("mute_end_time")
                or 0
            )
        except Exception:
            until = 0
        if until > now:
            return True
    return False


__all__ = [
    "ActivePrivateVote",
    "active_private_votes",
    "clear_private_votes",
    "group_has_active_mutes",
    "handle_private_vote",
    "has_active_private_vote",
    "parse_private_vote_message",
    "register_private_vote",
    "unregister_private_vote",
]
