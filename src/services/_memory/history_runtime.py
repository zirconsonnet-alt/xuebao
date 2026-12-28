"""按需查询现有聊天记录与 NapCat 历史，不另存全文副本。"""

import json
from datetime import datetime, time, timedelta, timezone
from typing import Literal, Optional

from pydantic import BaseModel, Field

from src.support.core import ToolDefinition, tool_registry
from src.support.timezone import BOT_TIMEZONE

from src.services._ai.model_requests import current_model_run
from .runtime import (
    HISTORY_RESULT_TOKEN_LIMIT,
    HISTORY_TURN_TOKEN_LIMIT,
    count_tokens,
    truncate_tokens,
)


class SearchHistoryInput(BaseModel):
    keyword: str = ""
    sender_id: int = 0
    start_time: str = ""
    end_time: str = ""
    cursor_time: str = ""
    cursor_id: int = 0
    direction: Literal["older", "newer"] = "older"
    limit: int = Field(default=20, ge=1, le=20)
    around_message_id: int = 0


def _parse_datetime(value):
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BOT_TIMEZONE)
    return parsed


def _parse_time_bound(value, *, is_end=False):
    text = str(value or "").strip()
    if not text:
        return None
    if len(text) == 10:
        try:
            day = datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=BOT_TIMEZONE)
        except ValueError:
            return None
        return datetime.combine(
            day.date(),
            time.max if is_end else time.min,
            tzinfo=BOT_TIMEZONE,
        )
    return _parse_datetime(text)


def _scene(context):
    group_id = int(context.get("group_id") or 0)
    user_id = int(context.get("user_id") or 0)
    if group_id:
        return "group", str(group_id)
    return "private", str(user_id)


async def _query_chatrecorder(args: SearchHistoryInput, context):
    from sqlalchemy import and_, select, tuple_
    from nonebot_plugin_chatrecorder.model import MessageRecord
    from nonebot_plugin_chatrecorder.record import filter_statement
    from nonebot_plugin_orm import get_session
    from nonebot_plugin_uninfo import SceneType
    from nonebot_plugin_uninfo.orm import (
        BotModel,
        SceneModel,
        SessionModel,
        UserModel,
    )

    scene_type, scene_id = _scene(context)
    self_id = str(context.get("self_id") or "")
    scene_kind = SceneType.GROUP if scene_type == "group" else SceneType.PRIVATE
    filters = filter_statement(
        self_ids=[self_id] if self_id else None,
        scene_types=[scene_kind],
        scene_ids=[scene_id],
    )
    if args.sender_id:
        filters.append(UserModel.user_id == str(args.sender_id))
    if args.keyword:
        filters.append(MessageRecord.plain_text.contains(args.keyword))
    if (start := _parse_time_bound(args.start_time)) is not None:
        filters.append(MessageRecord.time >= start.astimezone(timezone.utc).replace(tzinfo=None))
    if (end := _parse_time_bound(args.end_time, is_end=True)) is not None:
        filters.append(MessageRecord.time <= end.astimezone(timezone.utc).replace(tzinfo=None))
    if not args.around_message_id and args.cursor_time and args.cursor_id:
        cursor = _parse_datetime(args.cursor_time)
        if cursor is None:
            raise ValueError("cursor_time_invalid")
        cursor_naive = cursor.astimezone(timezone.utc).replace(tzinfo=None)
        operator = MessageRecord.time.desc() if args.direction == "older" else MessageRecord.time.asc()
        cursor_tuple = tuple_(MessageRecord.time, MessageRecord.id)
        cursor_value = tuple_(cursor_naive, int(args.cursor_id))
        filters.append(cursor_tuple < cursor_value if args.direction == "older" else cursor_tuple > cursor_value)
    else:
        operator = MessageRecord.time.desc() if args.direction == "older" else MessageRecord.time.asc()

    def joined_statement():
        return (
            select(MessageRecord, UserModel.user_id)
            .join(SessionModel, SessionModel.id == MessageRecord.session_persist_id)
            .join(BotModel, BotModel.id == SessionModel.bot_persist_id)
            .join(SceneModel, SceneModel.id == SessionModel.scene_persist_id)
            .join(UserModel, UserModel.id == SessionModel.user_persist_id)
        )

    if args.around_message_id:
        target_statement = (
            joined_statement()
            .where(*filters)
            .where(MessageRecord.message_id == str(args.around_message_id))
            .limit(1)
        )
        async with get_session() as session:
            target_rows = (await session.execute(target_statement)).all()
        if not target_rows:
            return [], False
        target_record, _target_user = target_rows[0]
        half = max(1, args.limit // 2)
        before_statement = (
            joined_statement()
            .where(*filters)
            .where(
                tuple_(MessageRecord.time, MessageRecord.id)
                <= tuple_(target_record.time, target_record.id)
            )
            .order_by(MessageRecord.time.desc(), MessageRecord.id.desc())
            .limit(half + 1)
        )
        after_statement = (
            joined_statement()
            .where(*filters)
            .where(
                tuple_(MessageRecord.time, MessageRecord.id)
                > tuple_(target_record.time, target_record.id)
            )
            .order_by(MessageRecord.time.asc(), MessageRecord.id.asc())
            .limit(max(1, args.limit - half))
        )
        async with get_session() as session:
            before_rows = (await session.execute(before_statement)).all()
            after_rows = (await session.execute(after_statement)).all()
        rows = list(reversed(before_rows)) + after_rows
        records = _rows_to_records(rows, str(context.get("self_id") or ""))
        return records[: args.limit], len(records) > args.limit

    statement = (
        joined_statement()
        .where(*filters)
        .order_by(operator, MessageRecord.id.desc() if args.direction == "older" else MessageRecord.id.asc())
        .limit(args.limit + 1)
    )
    async with get_session() as session:
        rows = (await session.execute(statement)).all()
    records = _rows_to_records(rows, str(context.get("self_id") or ""))
    has_more = len(records) > args.limit
    records = records[: args.limit]
    if args.direction == "older":
        records.reverse()
    return records, has_more


def _rows_to_records(rows, self_id=""):
    from src.services._ai.context_retrieval import normalize_attachments
    from src.services._ai.message_references import _as_message
    from src.services._ai.message_utils import build_message_record

    records = []
    for message_record, user_id in rows:
        sender = str(user_id)
        role = "assistant" if getattr(message_record, "type", "") == "message_sent" or (
            self_id and sender == str(self_id)) else "user"
        try:
            parsed = build_message_record(_as_message(getattr(message_record, "message", None)))
        except Exception:
            parsed = {"text": "", "image_urls": [], "video_urls": [], "markers": []}
        message_id = str(message_record.message_id)
        records.append({
            "role": role,
            "speaker": "雪豹" if role == "assistant" else sender,
            "message_id": message_id,
            "database_id": int(message_record.id),
            "user_id": sender,
            "time": message_record.time.replace(tzinfo=timezone.utc)
            .astimezone(BOT_TIMEZONE)
            .isoformat(),
            "text": str(message_record.plain_text or parsed.get("text") or ""),
            "attachments": normalize_attachments({"message_id": message_id, **parsed}),
            "source": "chatrecorder",
        })
    return records


def _history_payload(records, *, source, complete, coverage, has_more=False, gap=""):
    run = current_model_run()
    if run is not None:
        records = run.filter_history_records(records, mark=False)
    remaining = (
        max(0, HISTORY_RESULT_TOKEN_LIMIT - int(run.history_tool_tokens or 0))
        if run is not None
        else HISTORY_RESULT_TOKEN_LIMIT
    )
    selected = []
    used = 0
    for record in records:
        encoded = json.dumps(record, ensure_ascii=False)
        cost = count_tokens(encoded)
        if selected and used + cost > remaining:
            gap = "工具单次或本轮累计 token 预算已到上限"
            break
        if not selected and cost > remaining:
            record = dict(record)
            record["text"] = truncate_tokens(record.get("text", ""), max(1, remaining - 30))
            cost = count_tokens(json.dumps(record, ensure_ascii=False))
            if cost > remaining:
                gap = "单条消息超过剩余 token 预算"
                break
        selected.append(record)
        used += cost
    if run is not None:
        allowed = run.reserve_history_tokens(used)
        if allowed < used:
            gap = "本轮历史查询累计 token 预算已到上限"
        # 只有真正放进本次返回给模型的结果才标记已读，之后仍可用游标继续翻页。
        run.mark_history_seen(selected)
    cursor_record = None
    if selected:
        cursor_record = selected[0] if coverage.get("direction") == "older" else selected[-1]
    actual_start = selected[0].get("time", "") if selected else ""
    actual_end = selected[-1].get("time", "") if selected else ""
    coverage = dict(coverage)
    coverage["actual_start_time"] = actual_start
    coverage["actual_end_time"] = actual_end
    return {
        "success": True,
        "message": "历史查询完成。" if complete else "历史查询只取得部分覆盖。",
        "data": {
            "source": source,
            "records": selected,
            "returned": len(selected),
            "tokens": used,
            "complete": bool(complete and not gap),
            "has_more": bool(has_more),
            "coverage": coverage,
            "next_cursor": {
                "cursor_time": cursor_record.get("time", ""),
                "cursor_id": cursor_record.get("database_id", 0),
                "direction": coverage.get("direction", "older"),
            } if cursor_record else None,
            "gap": gap,
        },
    }


async def _query_napcat(args, context):
    from src.support.group import GroupManager
    from src.services._ai.context_retrieval import normalize_attachments
    from src.services._ai.message_bridge import _extract_sender_id, _history_sort_key
    from src.services._ai.message_references import _as_message
    from src.services._ai.message_utils import build_message_record

    group_id = int(context.get("group_id") or 0)
    if not group_id:
        return [], False, "NapCat 历史查询仅用于群聊"
    run = current_model_run()
    if run is not None and not run.reserve_napcat_page():
        return [], True, "本轮 NapCat 最多读取 5 页，预算已用尽"
    group = GroupManager.get_group(group_id, self_id=context.get("self_id"))
    cursor_seq = int(args.cursor_id) if args.cursor_id else None
    try:
        payload = await group.get_message_history(
            count=max(args.limit, 20),
            message_seq=cursor_seq,
        )
    except Exception as exc:
        return [], False, f"NapCat 历史接口失败：{type(exc).__name__}"
    messages = payload.get("messages", []) if isinstance(payload, dict) else []
    records = []
    start = _parse_time_bound(args.start_time)
    end = _parse_time_bound(args.end_time, is_end=True)
    for item in sorted(
        (entry for entry in messages if isinstance(entry, dict)),
        key=_history_sort_key,
    ):
        timestamp = item.get("time") or 0
        try:
            dt = datetime.fromtimestamp(int(timestamp), BOT_TIMEZONE)
        except (TypeError, ValueError, OSError):
            dt = None
        if start and (dt is None or dt < start):
            continue
        if end and (dt is None or dt > end):
            continue
        sender_id = _extract_sender_id(item)
        if args.sender_id and sender_id != args.sender_id:
            continue
        try:
            parsed = build_message_record(_as_message(item.get("message"))) if item.get("message") is not None else {
                "text": "", "image_urls": [], "video_urls": [], "markers": []}
        except Exception:
            parsed = {"text": "", "image_urls": [], "video_urls": [], "markers": []}
        text = str(parsed.get("text") or item.get("raw_message") or "")
        if args.keyword and args.keyword not in text:
            continue
        message_id = str(item.get("message_id") or item.get("id") or "")
        role = "assistant" if str(sender_id or "") == str(context.get("self_id") or "") else "user"
        records.append({
            "role": role,
            "speaker": "雪豹" if role == "assistant" else str(sender_id or ""),
            "message_id": message_id,
            "database_id": int(item.get("message_seq") or item.get("real_id") or 0),
            "user_id": str(sender_id or ""),
            "time": dt.isoformat() if dt else "",
            "text": text,
            "attachments": normalize_attachments({"message_id": message_id, **parsed}),
            "source": "napcat",
        })
    records = records[: args.limit]
    if args.direction == "older":
        records.reverse()
    return records, bool(messages), ""


async def search_chat_history(args: SearchHistoryInput, context):
    start_value = _parse_time_bound(args.start_time)
    end_value = _parse_time_bound(args.end_time, is_end=True)
    if args.start_time and start_value is None:
        return {"success": False, "message": "start_time 无法解析，请提供日期或带时区的时间。"}
    if args.end_time and end_value is None:
        return {"success": False, "message": "end_time 无法解析，请提供日期或带时区的时间。"}
    if start_value and end_value and start_value > end_value:
        return {"success": False, "message": "查询开始时间晚于结束时间。"}
    source = "chatrecorder"
    complete = True
    gap = ""
    try:
        records, has_more = await _query_chatrecorder(args, context)
        if not records:
            fallback_records, fallback_more, fallback_gap = await _query_napcat(args, context)
            if fallback_records:
                records, has_more, gap = fallback_records, fallback_more, fallback_gap
                source = "napcat"
                complete = False
            elif fallback_gap:
                gap = fallback_gap
    except Exception as exc:
        records, has_more, gap = await _query_napcat(args, context)
        source = "napcat"
        complete = False
        gap = gap or f"聊天记录插件不可用：{type(exc).__name__}"
    coverage = {
        "scope": _scene(context),
        "start_time": args.start_time or None,
        "end_time": args.end_time or None,
        "sender_id": args.sender_id or None,
        "keyword": args.keyword or None,
        "direction": args.direction,
    }
    return _history_payload(
        records,
        source=source,
        complete=complete,
        coverage=coverage,
        has_more=has_more,
        gap=gap,
    )


_registered = False


def register_history_tools():
    global _registered
    if _registered:
        return

    async def execute(args, context):
        try:
            parsed = SearchHistoryInput(**args)
        except Exception as exc:
            return {
                "success": False,
                "message": f"历史查询参数无效：{exc}",
                "not_submitted": True,
                "parameter_error": True,
            }
        try:
            return await search_chat_history(parsed, context)
        except Exception as exc:
            return {"success": False, "message": f"历史查询失败：{type(exc).__name__}"}

    tool_registry.register(
        ToolDefinition(
            name="search_chat_history",
            description=(
                "按需查询当前群或当前私聊的现有聊天记录。可指定时间、发送者、关键词、"
                "游标方向；返回来源、时间、发送者、消息ID、原文和覆盖范围。"
                "不会悄悄把指定时间或游标失败降级为最近消息。"
            ),
            parameters=SearchHistoryInput.model_json_schema(),
            handler=execute,
            category="history",
        )
    )
    _registered = True


__all__ = [
    "SearchHistoryInput",
    "register_history_tools",
    "search_chat_history",
]
