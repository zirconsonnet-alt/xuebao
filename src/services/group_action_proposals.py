"""受控群管理动作目录与议题动作执行器。"""

from dataclasses import asdict, dataclass
import json
import re
from typing import Any, Optional


DEFAULT_MUTE_SECONDS = 60 * 60


@dataclass(frozen=True)
class GroupActionSpec:
    action_type: str
    label: str
    aliases: tuple[str, ...]
    required_permission: str = ""
    target_kind: str = ""
    requires_content: bool = False


ACTION_SPECS = {
    "topic.record": GroupActionSpec(
        action_type="topic.record",
        label="记录议题",
        aliases=("记录议题", "普通议题", "议题记录", "议题"),
    ),
    "group_notice.publish": GroupActionSpec(
        action_type="group_notice.publish",
        label="发布群公告",
        aliases=("发布群公告", "发群公告", "群公告", "公告"),
        required_permission="admin",
        requires_content=True,
    ),
    "essence.set": GroupActionSpec(
        action_type="essence.set",
        label="设置群精华",
        aliases=("设置群精华", "设为精华", "设精华", "精华"),
        required_permission="admin",
        target_kind="message",
    ),
    "member.mute": GroupActionSpec(
        action_type="member.mute",
        label="禁言群成员",
        aliases=("禁言成员", "禁言", "口球"),
        required_permission="admin",
        target_kind="member",
    ),
    "member.kick": GroupActionSpec(
        action_type="member.kick",
        label="放逐群成员",
        aliases=("放逐成员", "放逐", "踢出群聊", "踢出", "踢人"),
        required_permission="admin",
        target_kind="member",
    ),
    "group_admin.grant": GroupActionSpec(
        action_type="group_admin.grant",
        label="设置管理员",
        aliases=("任命管理员", "设置管理员", "给管理员", "上管理"),
        required_permission="owner",
        target_kind="member",
    ),
    "group_admin.revoke": GroupActionSpec(
        action_type="group_admin.revoke",
        label="取消管理员",
        aliases=("撤销管理员", "取消管理员", "撤管理", "下管理"),
        required_permission="owner",
        target_kind="member",
    ),
    "member_title.set": GroupActionSpec(
        action_type="member_title.set",
        label="设置成员头衔",
        aliases=("设置成员头衔", "设置头衔", "改头衔", "头衔"),
        required_permission="admin",
        target_kind="member",
        requires_content=True,
    ),
}


FORBIDDEN_ACTION_ALIASES = {
    "修改群名": "group_name.set",
    "改群名": "group_name.set",
    "换群名": "group_name.set",
    "设置群名": "group_name.set",
    "修改群头像": "group_avatar.set",
    "换群头像": "group_avatar.set",
    "设置群头像": "group_avatar.set",
    "解散群聊": "group.dismiss",
    "解散群": "group.dismiss",
    "转让群主": "group_owner.transfer",
    "机器人退群": "group_bot.leave",
    "雪豹退群": "group_bot.leave",
}


FORBIDDEN_ACTION_TYPES = set(FORBIDDEN_ACTION_ALIASES.values())


@dataclass
class GroupActionProposal:
    action_type: str
    label: str
    summary: str
    target_id: int = 0
    content: str = ""
    reason: str = ""
    duration_seconds: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def parameters_json(self) -> str:
        return json.dumps(
            {
                "target_id": self.target_id,
                "content": self.content,
                "reason": self.reason,
                "duration_seconds": self.duration_seconds,
            },
            ensure_ascii=False,
        )


@dataclass(frozen=True)
class GroupActionResult:
    success: bool
    message: str


def proposal_tool_parameter_descriptions() -> tuple[str, dict[str, str]]:
    actions = "\n".join(
        f"- {spec.action_type}：{spec.label}"
        for spec in ACTION_SPECS.values()
    )
    return (
        (
            "用户的原始自然语言请求，或统一议题文本。必须保留用户意图。"
            f"\n可用动作类型：\n{actions}"
        ),
        {
            "action_type": (
                "动作类型。优先填写受控动作键，例如 "
                "group_notice.publish、member.kick、member.mute、"
                "essence.set、group_admin.grant、group_admin.revoke、"
                "member_title.set、topic.record。"
            ),
            "target": "动作目标。成员动作填写 QQ 号，精华动作填写消息 ID。",
            "content": "公告正文、头衔名称或议题说明。",
            "reason": "放逐、禁言等动作的理由，仅用于议题说明和留痕。",
            "duration_seconds": "禁言秒数；未填写时默认 3600。",
        },
    )


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _extract_target_id(text: str) -> int:
    value = str(text or "")
    at_match = re.search(r"\[CQ:at,qq=(\d+)\]", value)
    if at_match:
        return int(at_match.group(1))
    match = re.search(r"(?:QQ|qq|群友|成员)?\s*[:：=]?\s*(\d{5,12})", value)
    return int(match.group(1)) if match else 0


def _extract_message_id(text: str) -> int:
    match = re.search(r"(?:消息|ID|id|#)?\s*[:：#]?\s*(\d{1,12})", str(text or ""))
    return int(match.group(1)) if match else 0


def _parse_duration_seconds(text: str) -> tuple[int, str]:
    value = str(text or "")
    match = re.search(
        r"(\d+)\s*(秒|s|分钟|分|m|小时|时|h|天|d)",
        value,
        re.IGNORECASE,
    )
    if not match:
        return 0, _normalize(value)
    amount = int(match.group(1))
    unit = match.group(2).lower()
    if unit in {"秒", "s"}:
        seconds = amount
    elif unit in {"分钟", "分", "m"}:
        seconds = amount * 60
    elif unit in {"小时", "时", "h"}:
        seconds = amount * 60 * 60
    else:
        seconds = amount * 24 * 60 * 60
    cleaned = value[:match.start()] + value[match.end():]
    return seconds, _normalize(cleaned).strip(" \t\r\n:：,，-")


def _detect_action_type(*values: str) -> str:
    combined = " ".join(_normalize(value) for value in values if value)
    if not combined:
        return ""
    for alias, action_type in FORBIDDEN_ACTION_ALIASES.items():
        if alias in combined:
            return action_type
    matched: list[tuple[int, str]] = []
    combined_lower = combined.lower()
    for spec in ACTION_SPECS.values():
        if spec.action_type.lower() in combined_lower:
            matched.append((len(spec.action_type), spec.action_type))
        for alias in spec.aliases:
            if alias in combined:
                matched.append((len(alias), spec.action_type))
    if not matched:
        return ""
    matched.sort(reverse=True)
    return matched[0][1]


def _strip_action_alias(raw_text: str, action_type: str) -> str:
    spec = ACTION_SPECS.get(action_type)
    text = _normalize(raw_text)
    if not spec:
        return text
    aliases = sorted(spec.aliases, key=len, reverse=True)
    for alias in aliases:
        index = text.find(alias)
        if index >= 0:
            text = text[:index] + text[index + len(alias):]
            break
    return text.strip(" \t\r\n:：,，-")


def build_group_action_proposal(
    *,
    action_type: str = "",
    target: str = "",
    content: str = "",
    reason: str = "",
    duration_seconds: int = 0,
    raw_text: str = "",
) -> tuple[Optional[GroupActionProposal], str]:
    normalized_raw = _normalize(raw_text)
    normalized_action = _normalize(action_type).lower()
    detected = normalized_action or _detect_action_type(
        normalized_raw,
        target,
        content,
        reason,
    )
    if detected in FORBIDDEN_ACTION_TYPES:
        return None, "该群操作永久禁止由雪豹执行，也不能通过投票授权。"

    if detected and detected not in ACTION_SPECS:
        return None, f"不支持的动作类型：{detected}"
    if not detected:
        detected = "topic.record"

    spec = ACTION_SPECS[detected]
    remaining = _strip_action_alias(normalized_raw, detected)
    normalized_target = _normalize(target)
    normalized_content = _normalize(content)
    normalized_reason = _normalize(reason)
    target_id = (
        _extract_message_id(normalized_target)
        if spec.target_kind == "message"
        else _extract_target_id(normalized_target)
    )
    if not target_id and spec.target_kind in {"member", "message"}:
        target_id = (
            _extract_message_id(remaining)
            if spec.target_kind == "message"
            else _extract_target_id(remaining)
        )
        if target_id:
            if spec.target_kind == "message":
                remaining = re.sub(
                    r"(?:消息|ID|id|#)?\s*[:：#]?\s*\d{1,12}",
                    "",
                    remaining,
                    count=1,
                ).strip(" \t\r\n:：,，-")
            else:
                remaining = re.sub(
                    r"(?:\[CQ:at,qq=\d+\]|(?:QQ|qq|群友|成员)?\s*[:：=]?\s*\d{5,12})",
                    "",
                    remaining,
                    count=1,
                ).strip(" \t\r\n:：,，-")
    if spec.target_kind in {"member", "message"} and target_id <= 0:
        label = "成员 QQ 号" if spec.target_kind == "member" else "消息 ID"
        return None, f"缺少动作目标，请提供{label}。"

    if not normalized_content:
        if spec.action_type == "group_notice.publish":
            normalized_content = remaining
        elif spec.action_type == "member_title.set":
            normalized_content = remaining
        elif spec.action_type == "topic.record":
            normalized_content = normalized_content or remaining
    if (
        spec.action_type in {"member.kick", "member.mute"}
        and not normalized_reason
        and remaining
    ):
        normalized_reason = remaining

    if spec.action_type == "topic.record" and not normalized_content:
        return None, "请说明要记录的议题内容。"
    if spec.requires_content and not normalized_content:
        return None, f"{spec.label}缺少必要内容。"
    if len(normalized_content) > 1000:
        return None, "议题内容不能超过 1000 字。"
    if len(normalized_reason) > 500:
        return None, "动作理由不能超过 500 字。"

    try:
        normalized_duration = int(duration_seconds or 0)
    except (TypeError, ValueError):
        return None, "禁言时长必须是整数秒数。"
    if spec.action_type == "member.mute":
        if normalized_duration <= 0 and normalized_reason:
            normalized_duration, normalized_reason = _parse_duration_seconds(
                normalized_reason
            )
        normalized_duration = normalized_duration or DEFAULT_MUTE_SECONDS
        if normalized_duration <= 0:
            return None, "禁言时长必须大于 0 秒。"

    target_prefix = f" QQ {target_id}" if target_id else ""
    content_summary = normalized_content[:80]
    if spec.action_type == "topic.record":
        summary = content_summary
    elif normalized_content and spec.action_type in {
        "group_notice.publish",
        "member_title.set",
    }:
        summary = f"{spec.label}{target_prefix}：{content_summary}"
    else:
        summary = f"{spec.label}{target_prefix}"
    if normalized_reason:
        summary = f"{summary}（理由：{normalized_reason[:60]}）"

    return GroupActionProposal(
        action_type=spec.action_type,
        label=spec.label,
        summary=summary,
        target_id=target_id,
        content=normalized_content,
        reason=normalized_reason,
        duration_seconds=normalized_duration,
    ), ""


async def _member_info(group, user_id: int) -> dict[str, Any]:
    try:
        info = await group.get_group_member_info(int(user_id))
        return info if isinstance(info, dict) else {}
    except Exception:
        return {}


async def validate_group_action_proposal(
    group,
    proposal: GroupActionProposal,
) -> str:
    if proposal.action_type in FORBIDDEN_ACTION_TYPES:
        return "该群操作永久禁止由雪豹执行。"
    spec = ACTION_SPECS.get(proposal.action_type)
    if spec is None:
        return "动作类型不在允许目录中。"
    if not spec.required_permission:
        return ""

    bot_id = int(getattr(group, "self_id", 0) or 0)
    bot_info = await _member_info(group, bot_id)
    bot_role = str(bot_info.get("role") or "").lower()
    if spec.required_permission == "owner" and bot_role != "owner":
        return "机器人当前不是群主，不能提议或执行该操作。"
    if spec.required_permission == "admin" and bot_role not in {"owner", "admin"}:
        return "机器人当前不是管理员或群主，不能提议或执行该操作。"

    if spec.target_kind == "member":
        target_info = await _member_info(group, proposal.target_id)
        if not target_info:
            return "目标成员当前不在群内，无法创建该议题。"
    if proposal.action_type == "member.kick":
        from .community_governance import get_current_community_term

        term = get_current_community_term(group)
        if term and term["status"] == "election":
            return "管理员换届投票期间不能踢人。"
    return ""


async def execute_group_action_proposal(
    group,
    proposal: GroupActionProposal,
) -> GroupActionResult:
    validation_error = await validate_group_action_proposal(group, proposal)
    if validation_error:
        return GroupActionResult(False, validation_error)

    try:
        if proposal.action_type == "topic.record":
            return GroupActionResult(True, "议题已记录")
        if proposal.action_type == "group_notice.publish":
            await group.send_notice(proposal.content)
            return GroupActionResult(True, "群公告已发布")
        if proposal.action_type == "essence.set":
            await group.set_msg(proposal.target_id)
            return GroupActionResult(
                True,
                f"消息 {proposal.target_id} 已设为精华",
            )
        if proposal.action_type == "member.mute":
            await group.ban(
                proposal.target_id,
                proposal.duration_seconds,
            )
            return GroupActionResult(
                True,
                f"已禁言 QQ {proposal.target_id} "
                f"{proposal.duration_seconds} 秒",
            )
        if proposal.action_type == "member.kick":
            await group.kick(proposal.target_id)
            return GroupActionResult(True, f"已将 QQ {proposal.target_id} 放逐")
        if proposal.action_type == "group_admin.grant":
            await group.set_group_admin(proposal.target_id, True)
            return GroupActionResult(
                True,
                f"已设置 QQ {proposal.target_id} 为管理员",
            )
        if proposal.action_type == "group_admin.revoke":
            await group.set_group_admin(proposal.target_id, False)
            return GroupActionResult(
                True,
                f"已取消 QQ {proposal.target_id} 的管理员身份",
            )
        if proposal.action_type == "member_title.set":
            await group.set_special_title(
                proposal.target_id,
                proposal.content,
            )
            return GroupActionResult(
                True,
                f"已为 QQ {proposal.target_id} 设置头衔",
            )
    except Exception as exc:
        print(f"[群议题执行] {proposal.action_type} 失败: {exc}")
        return GroupActionResult(False, "动作执行失败，请联系管理员检查权限")
    return GroupActionResult(False, "动作执行器不存在")


__all__ = [
    "ACTION_SPECS",
    "DEFAULT_MUTE_SECONDS",
    "FORBIDDEN_ACTION_TYPES",
    "GroupActionProposal",
    "GroupActionResult",
    "build_group_action_proposal",
    "execute_group_action_proposal",
    "proposal_tool_parameter_descriptions",
    "validate_group_action_proposal",
]
