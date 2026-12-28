"""记录当前工具真正成功发送的交付，避免模型再发一遍。"""

import re
from contextlib import contextmanager
from contextvars import ContextVar


_delivery = ContextVar('xuebao_tool_delivery', default=None)
_MEDIA_NAMES = {
    'image': '图片',
    'video': '视频',
    'music': '音乐卡片',
    'record': '语音',
}
_GENERIC_MESSAGES = {
    '',
    '成功',
    '完成',
    '已完成',
    '执行完成',
    '执行成功',
    '处理完成',
    '已处理',
    '已发送',
    '已提交',
    '结果在上面',
}
_UNSAFE_MARKERS = (
    'Traceback',
    'request_id',
    'Error code:',
    '❌',
    'base64://',
)


@contextmanager
def capture_delivery():
    deliveries = []
    token = _delivery.set(deliveries)
    try:
        yield deliveries
    finally:
        _delivery.reset(token)


def current_deliveries():
    deliveries = _delivery.get()
    return list(deliveries) if deliveries is not None else []


def is_progress_text(text):
    value = str(text or '').strip()
    if not value or len(value) > 100:
        return False
    return bool(re.fullmatch(
        r"(?:雪豹)?(?:我)?(?:正在|开始|已开始|请稍等|稍等|请稍候|处理中|生成中|"
        r"已收到请求|已加入队列)[^。！？\n]{0,64}[。！. …]*",
        value,
    ))


def record_delivery(receipt, *, kind='message', message=None):
    deliveries = _delivery.get()
    if deliveries is None:
        return
    if hasattr(receipt, 'msg_ids'):
        for item in receipt.msg_ids:
            record_delivery(item, kind=kind, message=message)
        return
    if isinstance(receipt, dict):
        mid = receipt.get('message_id')
    else:
        mid = getattr(receipt, 'message_id', None)
    entry = {'kind': kind, 'message_id': mid}
    media = [kind] if kind in _MEDIA_NAMES else []
    if message is not None:
        extract = getattr(message, 'extract_plain_text', None)
        text = extract().strip() if callable(extract) else str(message).strip()
        entry['has_text'] = bool(text)
        entry['progress'] = is_progress_text(text)
        with_text_media = {
            part.type for part in message
            if getattr(part, 'type', '') in _MEDIA_NAMES
        } if hasattr(message, '__iter__') else set()
        media = [name for name in _MEDIA_NAMES if name in set(media) | with_text_media]
    else:
        entry['has_text'] = False
        entry['progress'] = False
    entry['media'] = media
    deliveries.append(entry)


def _delivery_rows(result):
    rows = result.get('delivery') if isinstance(result, dict) else None
    return list(rows) if isinstance(rows, (list, tuple)) else []


def _as_result(result):
    return result if isinstance(result, dict) else {}


def _completion_blockers(result):
    result = _as_result(result)
    blockers = {
        key
        for key in (
            'pending',
            'waiting_confirmation',
            'partial',
            'parameter_error',
            'not_submitted',
            'failed',
        )
        if result.get(key)
    }
    if result.get('success') is not True:
        blockers.add('failure')
    if 'delivered' in result and not result.get('delivered'):
        blockers.add('not_delivered')
    if result.get('answered') is False:
        blockers.add('not_answered')
    return blockers


def _row_has_final_text(row):
    return bool(
        isinstance(row, dict)
        and row.get('has_text')
        and not row.get('progress')
    )


def _has_delivered_final_text(rows):
    return any(_row_has_final_text(row) for row in rows)


def _is_safe_text(text, *, max_length=None):
    value = str(text or '').strip()
    if not value or max_length is not None and len(value) > max_length:
        return False
    return not any(marker in value for marker in _UNSAFE_MARKERS)


def _is_meaningful_message(text):
    value = str(text or '').strip()
    return bool(
        _is_safe_text(value)
        and value.rstrip('。！.!') not in _GENERIC_MESSAGES
        and not is_progress_text(value)
    )


def _has_compatible_answer(result):
    rows = _delivery_rows(result)
    if rows:
        return _has_delivered_final_text(rows)
    if result.get('answered') is True:
        message = str(result.get('message') or '').strip()
        return not message or not is_progress_text(message)
    return False


def has_answer(result):
    if not isinstance(result, dict) or _completion_blockers(result):
        return False
    return _has_compatible_answer(result)


def delivery_complete(result):
    return has_answer(result)


def answered_directly(result):
    return delivery_complete(result)


def _safe_reason(text, default="其余步骤未完成"):
    reason = str(text or "").strip()
    if (not _is_safe_text(reason, max_length=120)
            or reason.rstrip("。！.!") in _GENERIC_MESSAGES
            or is_progress_text(reason)):
        return default
    return reason.rstrip("。！")


def _delivered_media(rows):
    seen = {
        kind
        for row in rows if isinstance(row, dict)
        for kind in (row.get("media") or ())
    }
    return [key for key in _MEDIA_NAMES if key in seen]


def _delivered_fact_prefix(rows, label):
    media = _delivered_media(rows)
    has_text = _has_delivered_final_text(rows)
    if media and has_text:
        return f"{label}{'、'.join(_MEDIA_NAMES[key] for key in media)}已发出，文字也已发出"
    if media:
        return f"{label}{'、'.join(_MEDIA_NAMES[key] for key in media)}已发出"
    if has_text:
        return f"{label}文字已发出"
    return ""


def outstanding_answer(result, label=""):
    result = _as_result(result)
    if has_answer(result):
        return ""
    rows = _delivery_rows(result)
    delivered = _delivered_fact_prefix(rows, label)
    media = _delivered_media(rows)
    text = str(result.get("message") or "").strip()
    progress = bool(
        any(item.get("progress") for item in rows if isinstance(item, dict))
        or is_progress_text(text)
    )
    if not result:
        return f"{label}目前没有可核实的结果。"

    blockers = _completion_blockers(result)
    if "pending" in blockers:
        if delivered:
            return f"{delivered}，但仍在处理中，尚未完成。"
        return f"{label}仍在处理中，尚未完成。"
    if "waiting_confirmation" in blockers:
        if delivered:
            return f"{delivered}，但仍在等待确认，尚未完成。"
        return f"{label}仍在等待确认，尚未完成。"
    if "partial" in blockers:
        reason = _safe_reason(text)
        if delivered:
            return f"{delivered}，但目前只完成了一部分：{reason}。"
        return f"{label}目前只完成了一部分：{reason}。"
    if "parameter_error" in blockers:
        reason = _safe_reason(text, "请修正参数后重试")
        if delivered:
            return f"{delivered}，但参数有误，未执行：{reason}。"
        return f"{label}参数有误，未执行：{reason}。"
    if "not_submitted" in blockers:
        reason = _safe_reason(text, "请确认条件后重试")
        if delivered:
            return f"{delivered}，但尚未提交执行：{reason}。"
        return f"{label}尚未提交执行：{reason}。"
    if "failure" in blockers or "failed" in blockers:
        reason = _safe_reason(text)
        if delivered:
            if _has_delivered_final_text(rows):
                return f"{delivered}，但未完成：{reason}。"
            return f"{delivered}，但{reason}。"
        return f"{label}未完成：{reason}。"
    if "not_answered" in blockers:
        if delivered:
            return f"{delivered}，但尚未完成最终答复，仍需补充结论。"
        return f"{label}尚未完成最终答复。"
    if "not_delivered" in blockers:
        if delivered:
            return f"{delivered}，但整体交付尚未确认，任务未完成。"
        return f"{label}交付尚未确认，任务未完成。"

    meaningful_message = _is_meaningful_message(text)
    if delivered and meaningful_message:
        return f"{delivered}，但最终文字尚未发送：{text}。"
    if meaningful_message:
        return text
    if media:
        return (
            f"{label}{'、'.join(_MEDIA_NAMES[key] for key in media)}已发出，"
            "但没有可核实的最终文字结果，任务尚未完成。"
        )
    if progress:
        return f"{label}目前只能确认收到请求，还没能核实最终结果。"
    if result.get("success") is True:
        return f"{label}目前只能确认操作返回成功，但还没有可核实的最终文字结果。"
    return f"{label}尚未完成，目前没有可核实的最终文字结果。"


def quoted_message(message):
    from src.services._ai.model_requests import current_model_run
    from nonebot.adapters.onebot.v11 import Message, MessageSegment
    run = current_model_run()
    message_id = getattr(run, 'quote_message_id', None)
    if message_id:
        return Message(MessageSegment.reply(int(message_id))) + Message(message)
    return message


def quote_unimessage(message):
    from src.services._ai.model_requests import current_model_run
    from nonebot_plugin_alconna import UniMessage
    run = current_model_run()
    message_id = getattr(run, 'quote_message_id', None)
    return UniMessage.reply(str(message_id)) + message if message_id else message
