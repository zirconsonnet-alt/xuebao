"""统一消息时间线、按需检索工具与最小检索目录。

原则：不维护按用户滚动的“最近图片/表情”指针；所有引用通过同一套
消息/附件检索能力按发送人、时间、消息 ID、媒体类型查询，证据仅在调用时返回。
"""

from typing import Any, Literal

from pydantic import BaseModel, Field

from src.support.core import ToolDefinition, tool_registry


def _attachments(item):
    return normalize_attachments(item)


def build_timeline(state, record=None, *, limit=20, include_assistant=True):
    """把收到的消息和雪豹已发送的回复合并为统一时间线；不读写任何新增缓存。"""
    record_time = float((record or {}).get("time") or 0)
    record_order = (record or {}).get("order")
    entries = []
    for item in getattr(state, "recent", ()) or ():
        if not item.get("message_id"):
            continue
        if item.get("effective") is False:
            continue
        if record_order is not None and int(item.get("order") or 0) > int(record_order):
            continue
        if record_time and float(item.get("time") or 0) > record_time + 1:
            continue
        entries.append({
            "role": "user",
            "speaker": str(item.get("name") or item.get("user_id") or ""),
            "user_id": int(item.get("user_id") or 0),
            "time": float(item.get("time") or 0),
            "message_id": int(item.get("message_id") or 0),
            "reply_to_message_id": int(item.get("reply_id") or 0) or None,
            "text": str(item.get("text") or "")[:800],
            "attachments": _attachments(item),
            "sticker": bool(item.get("sticker")),
            "_order": int(item.get("order") or 0),
        })
    if include_assistant:
        for task in getattr(state, "tasks", ()) or ():
            if task.get("kind") == "command" or not task.get("delivered"):
                continue
            reply = str(task.get("reply") or "").strip()
            if not reply or reply.startswith("发送："):
                continue
            if record_time:
                age = record_time - float(task.get("time") or 0)
                if age < -1 or age > 300:
                    continue
            response_id = int(task.get("response_id") or 0) or None
            media_attachments = []
            if response_id and task.get("media_kind") == "绘画":
                media_attachments.append({"type": "image", "count": 1, "handle": f"msg:{response_id}:image"})
            entries.append({
                "role": "assistant",
                "speaker": "雪豹",
                "user_id": int(getattr(state, "self_id", 0) or 0),
                "time": float(task.get("time") or 0),
                "message_id": response_id,
                "reply_to_message_id": int(task.get("message_id") or 0) or None,
                "text": reply[:600],
                "attachments": media_attachments,
                "reply_source": task.get("media_kind") or "assistant_chat",
                "_order": 10**9,
            })
    entries.sort(key=lambda item: (item["time"], item["_order"]))
    for entry in entries:
        entry.pop("_order", None)
    return entries[-max(1, int(limit)):]


def compose_model_turns(records, assistant_replies=None):
    """把已解析的群友消息和雪豹真实回复合成一条按时间排序的时间线。"""
    entries = []
    for index, item in enumerate(records or ()):
        entries.append({
            "role": "user",
            "speaker": str(item.get("name") or item.get("user_id") or ""),
            "user_id": int(item.get("user_id") or 0),
            "time": float(item.get("time") or 0),
            "message_id": int(item.get("message_id") or 0),
            "reply_to_message_id": int(item.get("reply_id") or 0) or None,
            "text": str(item.get("text") or ""),
            "attachments": _attachments(item),
            "image_count": int(item.get("image_count") or len(item.get("images") or []) or 0),
            "sticker": bool(item.get("sticker")),
            "image_ids": list(item.get("image_ids") or []),
            "media_refs": item.get("media_refs", ""),
            "_order": index,
        })
    for index, item in enumerate(assistant_replies or ()):
        entries.append({
            "role": "assistant",
            "speaker": "雪豹",
            "time": float(item.get("time") or 0),
            "message_id": item.get("message_id"),
            "reply_to_message_id": item.get("reply_to_message_id"),
            "text": str(item.get("reply") or item.get("text") or ""),
            "attachments": [],
            "reply_source": item.get("reply_source") or "assistant_chat",
            "_order": 10**6 + index,
        })
    entries.sort(key=lambda item: (item["time"], item["_order"]))
    for entry in entries:
        entry.pop("_order", None)
    return entries


def find_messages(state, record=None, *, sender_id=0, media_type="", before_message_id=0,
                  limit=20, include_assistant=True):
    """通用消息过滤：发送人、媒体类型、消息顺序，不依赖任何最近图片缓存。"""
    turns = build_timeline(state, record, limit=200, include_assistant=include_assistant)
    if before_message_id:
        index = next((i for i, item in enumerate(turns)
                      if int(item.get("message_id") or 0) == int(before_message_id)), None)
        if index is None:
            return []
        turns = turns[:index]
    if sender_id:
        turns = [item for item in turns if int(item.get("user_id") or 0) == int(sender_id)]
    if media_type:
        turns = [item for item in turns
                 if any(part.get("type") == media_type and part.get("count") for part in item.get("attachments") or ())]
    return turns[-max(1, min(50, int(limit))):]


def _payload_group(payload):
    from .message_references import _value
    value = _value(payload, "group_id")
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _payload_matches(event, payload, message_id, sender_id=0):
    from .message_references import _value
    if int(_value(payload, "message_id") or 0) != int(message_id):
        return False
    group_id = _payload_group(payload)
    event_group = int(getattr(event, "group_id", 0) or 0)
    if group_id != event_group:
        return False
    if not event_group:
        # 私聊消息只能回查当前对端与机器人的会话，不能借 message_id 读取其他群或其他私聊。
        peer = int(_value(payload, "user_id", 0) or 0)
        sender = int(_value(_value(payload, "sender", {}), "user_id", 0) or 0)
        event_user = int(getattr(event, "user_id", 0) or 0)
        event_self = int(getattr(event, "self_id", 0) or 0)
        if event_user and peer and peer != event_user:
            return False
        if event_user and sender and sender not in {event_user, event_self}:
            return False
    if sender_id:
        sender = _value(_value(payload, "sender", {}), "user_id", 0)
        if sender and int(sender) != int(sender_id):
            return False
    return True


def _media_from_payload(payload, media_type):
    from .message_references import _as_message
    from .message_utils import build_message_record
    raw_message = None
    if isinstance(payload, dict):
        raw_message = payload.get("message")
    else:
        raw_message = getattr(payload, "message", None)
    message = _as_message(raw_message) if raw_message is not None else _as_message(payload)
    record = build_message_record(message)
    kind = "image" if media_type == "image" else "video"
    urls = [str(item) for item in (record.get("image_urls") if kind == "image" else record.get("video_urls")) or [] if item]
    files = []
    for segment in message:
        if getattr(segment, "type", "") == kind:
            file_value = str(getattr(segment, "data", {}).get("file") or "").strip()
            if file_value and file_value not in urls and file_value not in files:
                files.append(file_value)
    return urls, files


async def search_history_messages(bot, event, *, sender_id=0, media_type="", limit=20, pages=3):
    """从平台历史接口按通用条件检索消息，不写本地缓存；只返回元信息和附件句柄。"""
    group_id = int(getattr(event, "group_id", 0) or 0)
    if not group_id or bot is None or not hasattr(bot, "call_api"):
        return []
    from .message_references import _as_message, _value
    from .message_utils import build_message_record
    from .model_requests import current_model_run
    run = current_model_run()
    rows = []
    cursor = None
    try:
        for _ in range(max(1, min(5, int(pages or 1)))):
            if run is not None and not run.reserve_napcat_page():
                break
            params = {"group_id": group_id, "count": 20}
            if cursor:
                params["message_seq"] = cursor
            result = await bot.call_api("get_group_msg_history", **params)
            page = (result or {}).get("messages") or []
            rows.extend(page)
            seqs = [int(item.get("message_seq") or 0) for item in page if item.get("message_seq")]
            next_cursor = min(seqs) if seqs else 0
            if not next_cursor or (cursor and next_cursor >= cursor) or len(page) < 20:
                break
            cursor = next_cursor
    except Exception:
        return []
    seen = set()
    items = []
    for row in rows:
        mid = int(_value(row, "message_id") or 0)
        if not mid or mid in seen:
            continue
        seen.add(mid)
        message = _as_message(_value(row, "message"))
        record = build_message_record(message)
        user_id = int(_value(_value(row, "sender", {}), "user_id", 0) or 0)
        if sender_id and user_id != int(sender_id):
            continue
        images = len(record.get("image_urls") or [])
        videos = len(record.get("video_urls") or [])
        if media_type == "image" and not images:
            continue
        if media_type == "video" and not videos:
            continue
        attachments = []
        if images:
            attachments.append({"type": "image", "count": images, "handle": f"msg:{mid}:image"})
        if videos:
            attachments.append({"type": "video", "count": videos, "handle": f"msg:{mid}:video"})
        items.append({
            "role": "user",
            "speaker": str(_value(_value(row, "sender", {}), "card")
                           or _value(_value(row, "sender", {}), "nickname") or user_id),
            "user_id": user_id,
            "time": float(_value(row, "time") or 0),
            "message_id": mid,
            "reply_to_message_id": None,
            "text": str(record.get("text") or "")[:800],
            "attachments": attachments,
        })
    items.sort(key=lambda item: (item["time"], item["message_id"]))
    return items[-max(1, min(50, int(limit or 20))):]


async def resolve_message_media_urls(bot, event, message_id, *, media_type="image", sender_id=0):
    """通用附件回查：按消息号核对群、发送人后从 NapCat/平台响应取原媒体地址。"""
    if bot is None:
        return [], "当前没有可用的平台连接。"
    errors = []
    try:
        payload = await bot.get_msg(message_id=int(message_id))
        if _payload_matches(event, payload, message_id, sender_id):
            urls, files = _media_from_payload(payload, media_type)
            if urls:
                return urls, ""
            for file_value in files:
                try:
                    info = await bot.call_api("get_image" if media_type == "image" else "get_video",
                                              file=file_value)
                except Exception:
                    continue
                resolved = str((info or {}).get("url") or (info or {}).get("file") or "").strip()
                if resolved:
                    return [resolved], ""
            errors.append("该消息没有可读取的图片或视频。")
        else:
            errors.append("消息不存在或不属于当前会话。")
    except Exception:
        errors.append("平台读取消息失败。")
    group_id = int(getattr(event, "group_id", 0) or 0)
    if group_id and hasattr(bot, "call_api"):
        from .model_requests import current_model_run
        run = current_model_run()
        try:
            cursor = None
            for _ in range(5):
                if run is not None and not run.reserve_napcat_page():
                    break
                params = {"group_id": group_id, "count": 20}
                if cursor:
                    params["message_seq"] = cursor
                result = await bot.call_api("get_group_msg_history", **params)
                rows = result.get("messages") or []
                for row in rows:
                    if not _payload_matches(event, row, message_id, sender_id):
                        continue
                    urls, files = _media_from_payload(row, media_type)
                    if urls:
                        return urls, ""
                seq = min((int(r.get("message_seq") or 0) for r in rows if r.get("message_seq")), default=0)
                if not seq or (cursor and seq >= cursor) or len(rows) < 20:
                    break
                cursor = seq
        except Exception:
            errors.append("历史消息回查失败。")
    return [], next((item for item in errors if item), "未找到该消息的图片或视频。")


def normalize_attachments(record):
    """把不同来源的消息记录统一为未加载附件句柄列表。"""
    if not isinstance(record, dict):
        return []
    images = int(record.get("image_count") or len(record.get("image_urls") or record.get("images") or []) or 0)
    videos = int(record.get("video_count") or len(record.get("video_urls") or record.get("videos") or []) or 0)
    result = []
    if images:
        result.append({"type": "image", "count": images,
                       "handle": f"msg:{record.get('message_id', 0)}:image"})
    if videos:
        result.append({"type": "video", "count": videos,
                       "handle": f"msg:{record.get('message_id', 0)}:video"})
    return result


def peek_scheduled_tasks(db, *, limit=8):
    """只读列出当前群定时任务目录；不实例化服务、不触发调度同步。"""
    if db is None or not hasattr(db, "list_service_state_entries"):
        return []
    items = []
    try:
        for row in db.list_service_state_entries("schedule", "scheduler"):
            value = row.get("value") if isinstance(row, dict) else None
            if not isinstance(value, dict):
                continue
            items.append({
                "task_id": str(value.get("task_id") or row.get("entry_key") or ""),
                "name": str(value.get("task_name") or value.get("description") or "")[:80],
                "task_type": str(value.get("task_type") or ""),
                "schedule": str(value.get("schedule") or ""),
                "enabled": bool(value.get("enabled", True)),
                "task_kind": str(value.get("task_kind") or "message"),
            })
    except Exception:
        return []
    try:
        if hasattr(db, "list_scheduled_tool_jobs"):
            for job in db.list_scheduled_tool_jobs(include_disabled=True):
                if not isinstance(job, dict):
                    continue
                items.append({
                    "task_id": str(job.get("task_id") or job.get("job_id") or ""),
                    "name": str(job.get("task_name") or job.get("description") or "")[:80],
                    "task_type": str(job.get("task_type") or ""),
                    "schedule": str(job.get("schedule") or ""),
                    "enabled": bool(job.get("enabled", True)),
                    "task_kind": "tool",
                    "tool_name": str(job.get("tool_name") or "")[:60],
                })
    except Exception:
        pass
    return items[:max(1, min(12, int(limit or 8)))]


def _available_tools():
    return {
        "find_messages": "在当前会话近期消息中按发送人、媒体类型、消息前后顺序过滤消息；返回消息ID与统一附件句柄。",
        "inspect_message_media": "按消息ID按需查看其中一张图片或视频内容；历史媒体不会预先塞入上下文。",
        "search_chat_history": "按时间、发送人、关键词、游标查询当前群或私聊的较长聊天记录；返回同结构消息ID，可交给 inspect_message_media。",
        "get_game_settlement_record": "按需查询当前群最近 24 小时已结束游戏记录。",
        "search_game_knowledge": "按需查询游戏规则。",
        "search_long_term_memory": "按当前主体和群/私聊范围查询长期记忆。",
        "list_reminders": "按需查看当前群定时提醒和定时工具任务。",
        "manage_reminder": "按任务编号修改或取消定时任务；先查列表。",
        "save_meme": "按目标图片消息ID（target_message_id）或当前/引用图片收藏表情；历史图片先定位消息ID。",
    }


def _manifest_media_parts(items):
    recent_media = []
    for item in reversed(list(items or ())):
        for part in item.get("attachments") or ():
            if isinstance(part, dict) and part.get("count"):
                recent_media.append({
                    "message_id": item.get("message_id", 0),
                    "role": item.get("role", "user"),
                    "time": item.get("time", ""),
                    "type": part["type"],
                    "count": part["count"],
                    "handle": part["handle"],
                    "loaded": False,
                })
        if len(recent_media) >= 5:
            break
    return recent_media[:5]


def build_private_retrieval_manifest(
    turns,
    *,
    pending_confirmations=None,
    awaiting_input=None,
    requirement_states=None,
):
    """私聊检索目录：同样只给工具入口和未加载附件句柄。"""
    items = []
    for item in turns or ():
        if not isinstance(item, dict):
            continue
        items.append({
            "role": item.get("role", "user"),
            "message_id": int(item.get("message_id") or 0),
            "time": item.get("created_at") or "",
            "attachments": item.get("attachments") or [],
        })
    return {
        "available_tools": _available_tools(),
        "recent_media": _manifest_media_parts(items),
        "pending_confirmations": list(pending_confirmations or []),
        "awaiting_input": list(awaiting_input or []),
        "requirement_states": list(requirement_states or []),
        "workflow": "历史图片先 find_messages 定位消息ID，再 inspect_message_media 传 message_id；收藏时 save_meme 传 target_message_id。两工具共用消息ID与附件句柄。",
        "note": "以上仅为检索入口与句柄；未加载内容不代表已看过。需要时先检索再引用证据。",
    }


def build_retrieval_manifest(
    state, record=None, *, image_jobs=None, recent_game_records=None,
    pending_confirmations=None, scheduled_tasks=None, async_tasks=None, awaiting_input=None,
    requirement_states=None,
):
    """只给模型检索目录和未加载附件句柄，不塞摘要、识图结果或媒体内容。"""
    turns = build_timeline(state, record, limit=20)
    return {
        "available_tools": _available_tools(),
        "recent_media": _manifest_media_parts(turns),
        "recent_game_records": list(recent_game_records or []),
        "pending_confirmations": list(pending_confirmations or []),
        "awaiting_input": list(awaiting_input or []),
        "requirement_states": list(requirement_states or []),
        "scheduled_tasks": list(scheduled_tasks or []),
        "async_tasks": list(async_tasks if async_tasks is not None else (image_jobs or [])),
        "image_jobs": list(image_jobs or []),
        "workflow": "历史媒体先 find_messages 或 search_chat_history 定位消息ID，再 inspect_message_media；两工具共用消息ID与附件句柄。",
        "note": "以上仅为检索入口与句柄；未加载内容不代表已看过。需要时先检索再引用证据。",
    }


class FindMessagesInput(BaseModel):
    sender_id: int = 0
    media_type: Literal["", "image", "video"] = ""
    before_message_id: int = 0
    limit: int = Field(default=20, ge=1, le=50)
    include_assistant: bool = True


class InspectMessageMediaInput(BaseModel):
    message_id: int = Field(ge=1)
    media_type: Literal["image", "video"] = "image"
    index: int = Field(default=0, ge=0, le=8)
    prompt: str = Field(default="", max_length=300)


async def _tool_state(context):
    from .conversation_state import get_conversation_state
    manager = context.get("service_manager")
    group_id = int(context.get("group_id") or 0)
    self_id = int(context.get("self_id") or 0)
    if manager is None or not group_id:
        return None, None
    group = manager.get_group(group_id, self_id=self_id)
    state = get_conversation_state(group, self_id)
    return state, group


def _current_record(state, context):
    message_id = int(context.get("message_id") or 0)
    return next((item for item in state.recent if int(item.get("message_id") or 0) == message_id),
                state.recent[-1] if state.recent else None)


async def find_messages_tool(args, context):
    try:
        value = FindMessagesInput(**args)
    except Exception as exc:
        return {
            "success": False,
            "message": f"消息检索参数无效：{exc}",
            "not_submitted": True,
            "parameter_error": True,
        }
    try:
        group_id = int(context.get("group_id") or 0)
        if not group_id:
            from src.services._memory.runtime import get_memory_db
            user_id = int(context.get("user_id") or 0)
            self_id = int(context.get("self_id") or 0)
            if not user_id:
                return {"success": False, "message": "当前会话不支持消息检索。"}
            turns = get_memory_db().recent_turns(str(self_id), "private", str(user_id), limit=40)
            items = []
            for item in turns:
                attachments = list(item.get("attachments") or [])
                if value.media_type and not any(
                    part.get("type") == value.media_type and part.get("count") for part in attachments
                ):
                    continue
                if value.sender_id and (item["role"] != "user" or value.sender_id != user_id):
                    continue
                items.append({
                    "role": item["role"],
                    "speaker": "雪豹" if item["role"] == "assistant" else str(user_id),
                    "user_id": self_id if item["role"] == "assistant" else user_id,
                    "time": item.get("created_at") or "",
                    "message_id": int(item.get("message_id") or 0),
                    "reply_to_message_id": None,
                    "text": str(item.get("text") or "")[:800],
                    "attachments": attachments,
                })
            if value.before_message_id:
                anchor_index = next((i for i, item in enumerate(items)
                                     if item["message_id"] == int(value.before_message_id)), None)
                items = items[:anchor_index] if anchor_index is not None else []
            items = items[-value.limit:]
            return {"success": True, "message": f"找到 {len(items)} 条近期私聊消息。",
                    "data": {"messages": items, "loaded_media": False}}
        state, _group = await _tool_state(context)
        if state is None:
            return {"success": False, "message": "当前会话不支持消息检索。"}
        record = _current_record(state, context)
        items = find_messages(state, record, sender_id=value.sender_id, media_type=value.media_type,
                              limit=50, include_assistant=value.include_assistant)
        combined = list(items)
        if value.media_type or value.before_message_id:
            event = context.get("event")
            if event is None:
                event = type("Event", (), {"group_id": group_id, "self_id": int(context.get("self_id") or 0)})()
            history = await search_history_messages(
                context.get("bot"), event,
                sender_id=value.sender_id, media_type=value.media_type, limit=value.limit * 2,
            )
            merged = {int(item.get("message_id") or 0): item for item in combined if item.get("message_id")}
            for item in history:
                mid = int(item.get("message_id") or 0)
                if mid and mid not in merged:
                    merged[mid] = item
            combined = sorted(merged.values(),
                              key=lambda item: (float(item.get("time") or 0), int(item.get("message_id") or 0)))
        if value.before_message_id:
            anchor_id = int(value.before_message_id)
            index = next((i for i, item in enumerate(combined)
                          if int(item.get("message_id") or 0) == anchor_id), None)
            if index is not None:
                combined = combined[:index]
            else:
                anchor_time = (float((record or {}).get("time") or 0)
                               if int(context.get("message_id") or 0) == anchor_id else 0.0)
                combined = ([item for item in combined if float(item.get("time") or 0) < anchor_time]
                            if anchor_time else [])
        items = combined[-value.limit:]
        return {
            "success": True,
            "message": f"找到 {len(items)} 条近期消息。",
            "data": {"messages": items, "loaded_media": False},
        }
    except Exception as exc:
        return {"success": False, "message": f"消息检索失败：{type(exc).__name__}"}


async def inspect_message_media_tool(args, context):
    try:
        value = InspectMessageMediaInput(**args)
    except Exception as exc:
        return {
            "success": False,
            "message": f"媒体参数无效：{exc}",
            "not_submitted": True,
            "parameter_error": True,
        }
    event = context.get("event")
    bot = context.get("bot")
    if event is None or bot is None:
        return {"success": False, "message": "缺少当前消息或平台连接，无法读取媒体。"}
    urls, error = await resolve_message_media_urls(bot, event, value.message_id, media_type=value.media_type)
    if not urls:
        return {"success": False, "message": error or "没有找到该消息的媒体。"}
    if value.index >= len(urls):
        return {"success": False, "message": f"该消息只有 {len(urls)} 个{value.media_type}，没有第 {value.index + 1} 个。"}
    url = urls[value.index]
    manager = context.get("service_manager")
    if manager is None:
        return {"success": False, "message": "当前无法调用媒体理解服务。"}
    from src.support.core import Services
    try:
        vision = await manager.get_service(int(context.get("group_id") or 0), Services.Vision,
                                           self_id=context.get("self_id"))
        if value.media_type == "image":
            text = await vision._describe_image_api(url, value.prompt or None)
        else:
            text = await vision._describe_video_api(url, value.prompt or None)
    except Exception as exc:
        return {"success": False, "message": f"媒体内容读取失败：{type(exc).__name__}"}
    text = str(text or "").strip()
    failed_prefixes = ("图片识别失败", "视频识别失败", "未找到", "❌")
    if not text or text.startswith(failed_prefixes):
        return {"success": False, "message": text or "媒体内容读取失败。"}
    return {
        "success": True,
        "message": text[:1800],
        "data": {
            "message_id": value.message_id,
            "media_type": value.media_type,
            "index": value.index,
            "source": "message_media",
            "loaded": True,
        },
    }


_registered = False


def register_retrieval_tools():
    global _registered
    if _registered:
        return
    tool_registry.register(ToolDefinition(
        name="find_messages",
        description=(
            "按需检索当前群/私聊近期消息。支持按发送人、媒体类型（图片/视频）、消息前后顺序过滤，"
            "返回消息ID、文本和未加载附件句柄；不会预先读取图片或视频内容。"
        ),
        parameters=FindMessagesInput.model_json_schema(),
        handler=find_messages_tool,
        category="history",
    ))
    tool_registry.register(ToolDefinition(
        name="inspect_message_media",
        description=(
            "按消息ID与序号按需查看该消息中的一张图片或视频的实际内容。"
            "只在需要核实历史图片/视频时调用，不用于读取普通聊天背景中未指定的媒体。"
        ),
        parameters=InspectMessageMediaInput.model_json_schema(),
        handler=inspect_message_media_tool,
        category="vision",
    ))
    _registered = True


class RetrievalGateway:
    """统一检索入口：近期消息、长历史和按需附件查看共用同一消息结构与权限校验。"""

    def __init__(self, context):
        self.context = dict(context or {})

    async def find(self, **kwargs):
        return await find_messages_tool(kwargs, self.context)

    async def history(self, args=None, **kwargs):
        from src.services._memory.history_runtime import SearchHistoryInput, search_chat_history
        payload = args if isinstance(args, SearchHistoryInput) else SearchHistoryInput(**(args or kwargs))
        return await search_chat_history(payload, self.context)

    async def inspect(self, **kwargs):
        return await inspect_message_media_tool(kwargs, self.context)

    async def resolve_media(self, message_id, media_type="image", sender_id=0):
        event = self.context.get("event")
        return await resolve_message_media_urls(
            self.context.get("bot"), event, message_id, media_type=media_type, sender_id=sender_id,
        )


__all__ = [
    "RetrievalGateway",
    "build_timeline",
    "compose_model_turns",
    "find_messages",
    "normalize_attachments",
    "peek_scheduled_tasks",
    "resolve_message_media_urls",
    "search_history_messages",
    "build_retrieval_manifest",
    "build_private_retrieval_manifest",
    "find_messages_tool",
    "inspect_message_media_tool",
    "register_retrieval_tools",
]
