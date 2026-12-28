"""AI 工具执行后端。"""

from datetime import date, datetime, timedelta
import json
import math
import re
from typing import Any, Dict, List, TypedDict

from openai import APIError, OpenAI

from src.support.ai import get_official_llm_fallback_upstream_context, has_official_llm_fallback_upstream
from src.support.core import make_dict

from .common import (
    InvalidModelResponseError,
    _strip_model_thought,
    extract_completion_message,
    reset_model_invalid_response_state,
)
from .tool_execution import ToolExecutionMixin
from .tool_schema import ToolSchemaMixin
from .model_requests import create_completion


class _ToolLoopState(TypedDict):
    current_message: Any
    tool_summaries: List[str]
    rounds_used: int
    any_failed: bool
    tool_results: List[Dict[str, Any]]
    failure_facts: List[Dict[str, Any]]
    delivery_complete: bool
    answered_directly: bool
    parameter_retry_tool: str
    parameter_retry_message: str
    parameter_retry_stage: int


FAILURE_REPLY_RULE = (
    "上一轮工具调用没有成功。不要声称已经办成，也不要把“权限不足”“success=False”“HTTP 500”这类内部报错原样念给用户；"
    "用雪豹平时说话的自然口吻简短说明这件事没办成、实际原因是什么（例如本群共享表情库需要群主或管理员来加、"
    "功能还没开、没找到对应内容、积分不够等），必要时补一句下一步可以怎么做。"
    "如果工具结果显示积分已退回，要如实说明退回了多少积分；如果显示积分退回失败，要如实说明需要管理员处理。"
    "不要主动邀请用户再试一次或说“再让我…”，不要机械道歉、反复解释规则或强调自己是机器人；"
    "不要重复调用刚刚已经失败且条件未变的操作。"
)

DELIVERY_REPLY_RULE = (
    "工具已经成功执行并完成交付。如果用户本轮还明确要求了其他未完成步骤，可以继续调用相应工具完成；"
    "否则不要重复发送媒体或再次调用已完成的工具，用雪豹平时说话的自然口吻简短告诉用户已经办好了，"
    "不要照念工具名、系统字段或固定回执。"
)

FINAL_REPLY_RULE = (
    "本轮工具调用次数已到上限，不要再调用工具。请直接根据已经拿到的工具结果，"
    "用雪豹平时说话的自然口吻告诉用户哪些已经办好、哪些还没办成；不要使用系统模板句。"
)

UNSAFE_REPLY_RULE = (
    "你上一次回复里有内部报错、工具名、漏掉的积分退回事实或不合适的模板话术。"
    "请重写一条给用户的自然回复：用雪豹平时说话的口吻，保留真实结果和必要事实，不复述内部报错，不提及工具名，"
    "不主动邀请用户再试，不声称没办成的事已经办成。"
)

PARAMETER_RETRY_RULE = (
    "上一轮工具调用因为缺少必填参数或参数格式不符合工具定义，校验没有通过，尚未提交执行，"
    "也没有产生任何操作、发送或扣费。不要直接告诉用户失败，也不要让用户重新发起；"
    "请根据该工具的参数定义补齐或修正参数，立即重新调用工具 {tool}。"
    "如果缺少的值必须从真实数据获得，先调用对应的只读查询工具。"
)

RELAY_RESULT_RULE = (
    "上一条模型输出为空，用户还没有得到自然语言回复。请直接根据本轮已有的真实工具结果和已知事实，"
    "用雪豹平时说话的自然口吻简短回复用户：说明已核实的结果、尚未完成的事项和原因。"
    "不要再调用工具，不要重复发送媒体，不要提及工具名，不编造未核实的信息。"
)

PENDING_REPLY_RULE = (
    "本轮工具结果标记为处理中或等待确认，只表示请求已受理，不代表已经完成或已经交付。"
    "请用雪豹平时说话的自然口吻简短说明当前真实状态、尚未完成的部分，"
    "不要声称图片或任务已经生成、发送、办好，也不要重复提交。"
)

RESULT_CONSISTENCY_REPLY_RULE = (
    "你上一次回复把工具已经核实的事实说错了，或把有内容的字段说成空。"
    "请严格按工具返回的真实时间、数量和状态重新自然表达，不要提及工具名或内部字段，也不要照抄 JSON。"
    "截图、图片文字、历史和用户转述只能说明其来源里的内容，不能覆盖实时工具结果。"
)


_FACT_SKIP_KEYS = {
    "success", "pending", "waiting_confirmation", "delivered", "answered", "terminal",
    "partial", "not_submitted", "parameter_error", "refund_failed", "points_refunded",
    "error_code", "tool", "args", "source", "request_id", "id", "url", "path", "file",
    "file_id", "message_id", "group_id", "user_id", "self_id", "task_id", "tool_call_id",
    "stage", "retryable", "delivery", "notified", "database_id", "attachment", "handle",
}
_FACT_QUANTITY_KEYS = {
    "count", "total", "total_results", "amount", "quantity", "qty", "number", "num", "value",
    "processed", "returned", "remaining", "balance", "points", "money", "coins", "gold",
    "credits", "price", "cost", "fee", "score", "rank", "empty_plots", "available_plots",
    "plots_count", "files", "file_count", "days", "hours", "minutes", "seconds",
    "duration", "expires_in", "timeout", "size", "bytes", "limit", "max_count",
}
_FACT_CONTENT_KEYS = {
    "name", "title", "crop", "crops", "item", "items", "location", "address", "reason",
    "status", "state", "answer", "content", "text", "description", "summary",
    "results", "records", "tasks", "reminders", "memories", "plots", "list",
}
_FACT_LABELS = {
    "time": ("时间", "几点", "时候"),
    "date": ("日期", "哪天"),
    "due": ("到期时间", "截止时间", "成熟时间", "预约时间", "到期", "截止", "成熟"),
    "due_time": ("到期时间", "截止时间", "时间", "几点"),
    "due_at": ("到期时间", "截止时间", "时间", "几点"),
    "created_at": ("创建时间", "记录时间", "什么时候创建"),
    "updated_at": ("更新时间", "记录时间", "什么时候更新"),
    "scheduled_at": ("预约时间", "定时时间", "时间", "几点"),
    "schedule_time": ("预约时间", "定时时间", "时间", "几点"),
    "expires_at": ("过期时间", "到期时间", "时间"),
    "mature_at": ("成熟时间", "什么时候成熟", "时间"),
    "deadline": ("截止时间", "到期时间", "时间"),
    "count": ("数量", "总数", "几个", "几条", "几项", "共"),
    "total": ("总数", "合计", "一共", "总共", "共"),
    "total_results": ("总结果数", "结果数", "总数", "几个"),
    "processed": ("处理数量", "已处理", "处理了"),
    "returned": ("返回数量", "返回了", "数量"),
    "remaining": ("剩余", "还剩", "剩下", "余量"),
    "balance": ("余额", "还剩", "剩多少"),
    "points": ("积分", "余额"),
    "money": ("金币", "资金", "钱", "余额"),
    "coins": ("金币", "余额"),
    "gold": ("金币", "余额"),
    "credits": ("额度", "积分", "余额"),
    "price": ("价格", "售价", "单价", "多少钱"),
    "cost": ("费用", "花费", "成本", "多少钱"),
    "fee": ("费用", "手续费", "花费"),
    "amount": ("数量", "金额", "多少"),
    "value": ("数值", "结果", "值", "多少"),
    "quantity": ("数量", "多少"),
    "qty": ("数量", "多少"),
    "number": ("数量", "数字", "多少"),
    "empty_plots": ("空地", "空地块", "空的", "几块空地"),
    "available_plots": ("可用地块", "空地", "空地块"),
    "plots_count": ("地块数", "地块数量", "几块地"),
    "days": ("天数", "几天"),
    "hours": ("小时", "几小时"),
    "minutes": ("分钟", "几分钟"),
    "seconds": ("秒", "几秒"),
    "duration": ("时长", "耗时"),
    "expires_in": ("剩余时间", "多久过期", "还有多久"),
    "name": ("名称", "名字"),
    "title": ("标题", "名称", "歌名"),
    "crop": ("作物", "作物名称"),
    "crops": ("作物", "作物列表"),
    "location": ("地点", "位置", "在哪", "哪里"),
    "address": ("地址", "地点"),
    "reason": ("原因", "为什么"),
    "status": ("状态",),
    "state": ("状态",),
    "answer": ("答案", "回答", "结果"),
    "content": ("内容",),
    "text": ("文本", "内容"),
    "description": ("描述", "内容"),
    "summary": ("摘要", "内容"),
    "message": ("结果", "信息", "记录"),
    "result": ("结果", "信息", "记录"),
    "results": ("结果", "列表", "内容"),
    "records": ("记录", "列表", "内容"),
    "items": ("项目", "内容", "列表"),
    "tasks": ("任务", "列表"),
    "reminders": ("提醒", "列表"),
    "memories": ("记忆", "记录"),
    "plots": ("地块", "土地", "列表"),
}
_FACT_UNITS = {
    "balance": ("积分",),
    "points": ("积分",),
    "money": ("金币", "元"),
    "coins": ("金币",),
    "gold": ("金币",),
    "credits": ("积分", "点"),
    "price": ("元", "块", "积分", "金币"),
    "cost": ("元", "块", "积分", "金币"),
    "fee": ("元", "块", "积分", "金币"),
    "days": ("天",),
    "hours": ("小时",),
    "minutes": ("分钟",),
    "seconds": ("秒",),
    "duration": ("秒", "分钟", "小时"),
    "expires_in": ("秒", "分钟", "小时", "天"),
    "empty_plots": ("块", "个"),
    "available_plots": ("块", "个"),
    "plots_count": ("块", "个"),
    "count": ("个", "条", "项", "张", "份", "次", "只", "棵", "块", "位", "名"),
    "total": ("个", "条", "项", "张", "份", "次", "只", "棵", "块", "位", "名"),
    "total_results": ("个", "条", "项"),
    "processed": ("个", "条", "项", "张", "份", "次"),
    "returned": ("个", "条", "项"),
    "remaining": ("个", "条", "项", "张", "份", "次"),
    "amount": ("个", "条", "项", "张", "份"),
    "quantity": ("个", "条", "项", "张", "份"),
    "qty": ("个", "条", "项", "张", "份"),
    "number": ("个", "条", "项"),
    "value": ("个", "条", "项", "积分", "元"),
}
_COMMON_MEASURE_UNITS = (
    "个", "只", "条", "次", "张", "份", "项", "位", "名", "块", "颗", "棵",
    "页", "天", "小时", "分钟", "秒", "积分", "元", "金币",
)
_EMPTY_REPLY_VALUES = {
    "", "none", "null", "n/a", "na", "无", "没有", "未知", "不知道",
    "没查到", "查不到", "找不到", "暂无", "暂无数据", "没有数据", "没有记录",
}
_GENERIC_EMPTY_RE = re.compile(
    r"(?:(?:查询|工具|返回|得到的)?(?:结果|数据|记录|信息|内容)\s*(?:为空|是空(?:的)?|为无|暂无|没有|无))"
    r"|(?:(?:没有|无|暂无|查不到|找不到)\s*(?:任何)?\s*(?:结果|数据|记录|信息|内容))"
)
_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_DATE_CN_RE = re.compile(r"(?:(?P<year>20\d{2})\s*年\s*)?(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*[日号]?")
_DATE_ISO_RE = re.compile(r"(?P<year>20\d{2})[-/](?P<month>\d{1,2})[-/](?P<day>\d{1,2})")
_RELATIVE_DAY_RE = re.compile(r"今天|明天|后天|昨天|前天")
_CLOCK_COLON_RE = re.compile(
    r"(?P<period>凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*"
    r"(?P<hour>\d{1,2})\s*[:：]\s*(?P<minute>\d{1,2})"
)
_CLOCK_DIAN_RE = re.compile(
    r"(?P<period>凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*"
    r"(?P<hour>[零〇一二两三四五六七八九十\d]{1,3})\s*点"
    r"(?:(?P<half>半)|(?P<minute>[零〇一二两三四五六七八九十\d]{1,3})\s*分?)?"
)
_SCREENSHOT_MARKERS = ("截图", "图片里", "图中", "图里", "画面里", "画面显示", "图显示")
_AUTHORITATIVE_MARKERS = ("实际", "实时", "现在", "目前", "工具", "查到", "结果为", "却是", "但")


def _parse_number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = str(value).strip().replace(",", "")
    if re.fullmatch(r"-?\d+(?:\.\d+)?", text):
        number = float(text)
        return number if math.isfinite(number) else None
    return None


def _parse_chinese_number(value):
    text = str(value or "").strip()
    if not text:
        return None
    if text.isdigit():
        return int(text)
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
              "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
    units = {"十": 10, "百": 100, "千": 1000}
    total = section = number = 0
    for char in text:
        if char in digits:
            number = digits[char]
            continue
        if char in units:
            if not number:
                number = 1
            section += number * units[char]
            number = 0
            continue
        if char == "万":
            section += number
            total += (section or 1) * 10000
            section = number = 0
            continue
        return None
    return total + section + number


def _normalize_fact_key(key):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "_", str(key or "").strip().lower()).strip("_")


def _fact_spec(key):
    token = _normalize_fact_key(key)
    if not token or token in _FACT_SKIP_KEYS:
        return None
    labels = tuple(_FACT_LABELS.get(token, ()))
    units = tuple(_FACT_UNITS.get(token, ()))
    if token in _FACT_QUANTITY_KEYS or re.search(
        r"(?:^|_)(?:count|total|amount|quantity|num|balance|points|money|coins|gold|price|cost|fee)(?:$|_)",
        token,
    ):
        if not labels:
            labels = (token.replace("_", " "), token)
        return "number", labels, units
    if token in {
        "time", "date", "due", "due_time", "due_at", "created_at", "updated_at",
        "scheduled_at", "schedule_time", "expires_at", "mature_at", "deadline",
    } or token.endswith(("_time", "_date", "_at")):
        return "time", labels or ("时间", "几点"), units
    if token in _FACT_CONTENT_KEYS or token in _FACT_LABELS:
        if not labels:
            labels = (token.replace("_", " "), token)
        return "content", labels, units
    return None


def _resolve_relative_date(word, today):
    return {
        "今天": today,
        "明天": today + timedelta(days=1),
        "后天": today + timedelta(days=2),
        "昨天": today - timedelta(days=1),
        "前天": today - timedelta(days=2),
    }.get(word)


def _apply_period(hour, period, *, colon):
    if hour is None or hour < 0 or hour > 23:
        return None
    if period in {"下午", "傍晚", "晚上"} and hour < 12:
        hour += 12
    elif period == "中午" and hour <= 3:
        hour += 12
    elif period in {"凌晨", "早上", "上午"} and hour == 12:
        hour = 0
    elif colon and period and hour > 23:
        return None
    return hour


def _extract_time_claims(text):
    source = str(text or "")
    if not source:
        return []
    try:
        from src.support.timezone import BOT_TIMEZONE

        now = datetime.now(BOT_TIMEZONE)
    except Exception:
        now = datetime.now()
    today = now.date()
    url_spans = [(match.start(), match.end()) for match in _URL_RE.finditer(source)]
    claims = []

    def overlaps(start, end, existing=False):
        if any(start < b and end > a for a, b in url_spans):
            return True
        return existing and any(start < item["end"] and end > item["start"] for item in claims)

    for match in _DATE_ISO_RE.finditer(source):
        if overlaps(match.start(), match.end()):
            continue
        try:
            parsed = date(int(match.group("year")), int(match.group("month")), int(match.group("day")))
        except ValueError:
            continue
        claims.append({"raw": match.group(0), "start": match.start(), "end": match.end(),
                       "date": parsed, "hour": None, "minute": None, "colon": False})
    for match in _DATE_CN_RE.finditer(source):
        if overlaps(match.start(), match.end(), existing=True):
            continue
        year = int(match.group("year") or today.year)
        try:
            parsed = date(year, int(match.group("month")), int(match.group("day")))
        except ValueError:
            continue
        claims.append({"raw": match.group(0), "start": match.start(), "end": match.end(),
                       "date": parsed, "hour": None, "minute": None, "colon": False})
    for match in _RELATIVE_DAY_RE.finditer(source):
        if overlaps(match.start(), match.end(), existing=True):
            continue
        parsed = _resolve_relative_date(match.group(0), today)
        if parsed is not None:
            claims.append({"raw": match.group(0), "start": match.start(), "end": match.end(),
                           "date": parsed, "hour": None, "minute": None, "colon": False})
    for match in _CLOCK_COLON_RE.finditer(source):
        if overlaps(match.start(), match.end(), existing=True):
            continue
        hour = _apply_period(int(match.group("hour")), match.group("period"), colon=True)
        minute = int(match.group("minute"))
        if hour is None or minute > 59:
            continue
        claims.append({"raw": match.group(0), "start": match.start(), "end": match.end(),
                       "date": None, "hour": hour, "minute": minute, "colon": True})
    for match in _CLOCK_DIAN_RE.finditer(source):
        if overlaps(match.start(), match.end(), existing=True):
            continue
        raw = match.group(0)
        following = source[match.end():match.end() + 3]
        prefix = source[max(0, match.start() - 5):match.start()]
        if (
            raw.strip() in {"一点", "两点"}
            and not match.group("period")
            and not re.search(r"(?:凌晨|上午|下午|晚上|中午|今天|明天|后天|在|到|约|时间)", prefix)
            and following.startswith(("问题", "意见", "事情", "要求", "建议", "内容", "东西", "希望"))
        ):
            continue
        raw_hour = match.group("hour")
        hour_value = int(raw_hour) if raw_hour.isdigit() else _parse_chinese_number(raw_hour)
        hour = _apply_period(hour_value, match.group("period"), colon=False)
        if hour is None or hour > 23:
            continue
        if match.group("half"):
            minute = 30
        elif match.group("minute"):
            minute = _parse_chinese_number(match.group("minute"))
            if minute is None or minute > 59:
                continue
        else:
            minute = None
        claims.append({"raw": raw, "start": match.start(), "end": match.end(),
                       "date": None, "hour": hour, "minute": minute, "colon": False})
    claims.sort(key=lambda item: item["start"])
    return claims


def _invalid_time_claims(text):
    source = str(text or "")
    invalid = []
    patterns = (
        re.compile(r"(?<!\d)(?:2[5-9]|[3-9]\d)\s*点"),
        re.compile(r"(?<!\d)(?:1[3-9]|[2-9]\d)\s*月"),
        re.compile(r"(?<!\d)(?:3[2-9]|[4-9]\d)\s*[日号]"),
        re.compile(r"(?<!\d)(?:2[4-9]|[3-9]\d)\s*[:：]\s*\d{1,2}"),
        re.compile(r"(?<!\d)\d{1,2}\s*[:：]\s*(?:6\d|[7-9]\d)"),
    )
    for pattern in patterns:
        for match in pattern.finditer(source):
            invalid.append({"raw": match.group(0), "start": match.start(), "end": match.end()})
    for match in re.finditer(r"(?<!\d)(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", source):
        try:
            date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            invalid.append({"raw": match.group(0), "start": match.start(), "end": match.end()})
    invalid.sort(key=lambda item: item["start"])
    return invalid


def _parse_temporal_value(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 1_000_000_000 <= float(value) <= 4_000_000_000:
            try:
                from src.support.timezone import BOT_TIMEZONE

                parsed = datetime.fromtimestamp(float(value), BOT_TIMEZONE)
                return {"date": parsed.date(), "hour": parsed.hour, "minute": parsed.minute}
            except Exception:
                return None
    text = str(value or "").strip()
    if not text:
        return None
    if re.search(r"(?:[T\s]\d{1,2}[:：]\d{2}|\d{1,2}[:：]\d{2})", text):
        try:
            from src.support.timezone import BOT_TIMEZONE

            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(BOT_TIMEZONE)
            return {"date": parsed.date(), "hour": parsed.hour, "minute": parsed.minute}
        except Exception:
            pass
    claims = _extract_time_claims(text)
    if not claims:
        return None
    result = {"date": None, "hour": None, "minute": None}
    for claim in claims:
        if claim["date"] is not None and result["date"] is None:
            result["date"] = claim["date"]
        if claim["hour"] is not None and result["hour"] is None:
            result["hour"] = claim["hour"]
            result["minute"] = claim["minute"]
    return result if any(value is not None for value in result.values()) else None


def _is_screenshot_attributed(text, start):
    prefix = text[max(0, start - 28):start]
    shot = max((prefix.rfind(marker) for marker in _SCREENSHOT_MARKERS), default=-1)
    authoritative = max((prefix.rfind(marker) for marker in _AUTHORITATIVE_MARKERS), default=-1)
    return shot >= 0 and shot > authoritative


def _is_negated_number_claim(text, start):
    prefix = text[max(0, start - 8):start]
    return bool(re.search(r"(?:不是|并非|而不是|你要|你说|想要|需要|原本|打算)$", prefix))


def _extract_number_claims(text, time_claims):
    source = str(text or "")
    masked = [(match.start(), match.end()) for match in _URL_RE.finditer(source)]
    masked.extend((item["start"], item["end"]) for item in time_claims or ())

    def blocked(start, end):
        return any(start < b and end > a for a, b in masked)

    claims = []
    unit_after = "|".join(sorted(_COMMON_MEASURE_UNITS, key=len, reverse=True))
    arabic = re.compile(r"(?<![A-Za-z0-9_])\d+(?:,\d{3})*(?:\.\d+)?")
    chinese = re.compile(f"([零〇一二两三四五六七八九十百千万]+)(?=({unit_after}))")
    for match in arabic.finditer(source):
        if blocked(match.start(), match.end()):
            continue
        tail = source[match.end():match.end() + 3]
        unit_match = re.match(f"\\s*({unit_after})", tail)
        claims.append({
            "raw": match.group(0), "value": _parse_number(match.group(0)),
            "unit": unit_match.group(1) if unit_match else "",
            "start": match.start(), "end": match.end() + (unit_match.end() if unit_match else 0),
        })
    for match in chinese.finditer(source):
        if blocked(match.start(), match.end()):
            continue
        if source[max(0, match.start() - 1):match.start()] == "第":
            continue
        value = _parse_chinese_number(match.group(1))
        if value is None:
            continue
        unit_end = match.end(2)
        claims.append({
            "raw": match.group(0), "value": float(value), "unit": match.group(2),
            "start": match.start(), "end": unit_end,
        })
    claims.sort(key=lambda item: item["start"])
    return claims


class ToolBackendMixin(ToolExecutionMixin, ToolSchemaMixin):
    @staticmethod
    def _verified_tool_facts(results):
        facts = []

        def append_fact(key, kind, value, *, temporal=None, units=(), labels=None):
            if labels is None:
                _, default_labels, default_units = _fact_spec(key) or (kind, (), ())
                labels = default_labels
                if not units:
                    units = default_units
            aliases = tuple(dict.fromkeys(
                str(label).strip().lower() for label in (labels or ()) if str(label).strip()
            ))
            new_fact = {
                "key": key,
                "kind": kind,
                "value": value,
                "temporal": temporal,
                "labels": aliases,
                "units": tuple(units or ()),
            }
            for existing in facts:
                if existing["kind"] != kind:
                    continue
                same_value = (
                    existing["temporal"] == temporal
                    if kind == "time"
                    else abs(float(existing["value"]) - float(value)) < 1e-9
                    if kind == "number"
                    else str(existing["value"]).strip() == str(value).strip()
                )
                if same_value:
                    existing["labels"] = tuple(dict.fromkeys((*existing["labels"], *aliases)))
                    existing["units"] = tuple(dict.fromkeys((*existing["units"], *new_fact["units"])))
                    return
            facts.append(new_fact)

        def walk(value, path=()):
            if len(path) >= 4 or len(facts) >= 80:
                return
            if isinstance(value, dict):
                for key, item in value.items():
                    if len(path) >= 4 or len(facts) >= 80:
                        return
                    token = _normalize_fact_key(key)
                    if token in _FACT_SKIP_KEYS:
                        continue
                    spec = _fact_spec(key)
                    if isinstance(item, dict):
                        walk(item, (*path, key))
                        continue
                    if isinstance(item, list):
                        if spec and spec[0] == "content" and item:
                            append_fact(key, "content", item)
                        continue
                    if spec is None or item is None:
                        continue
                    kind, labels, units = spec
                    if kind == "time":
                        temporal = _parse_temporal_value(item)
                        if temporal:
                            append_fact(key, "time", item, temporal=temporal, units=units, labels=labels)
                    elif kind == "number":
                        number = _parse_number(item)
                        if number is not None:
                            append_fact(key, "number", number, units=units, labels=labels)
                    else:
                        normalized = str(item).strip()
                        if normalized:
                            append_fact(key, "content", normalized, units=units, labels=labels)
            elif isinstance(value, list) and value:
                append_fact("results", "content", value)

        for entry in results or ():
            if not isinstance(entry, dict):
                continue
            result = entry.get("result") if isinstance(entry.get("result"), dict) else entry
            if (
                not isinstance(result, dict)
                or result.get("success") is not True
                or result.get("pending")
                or result.get("waiting_confirmation")
                or result.get("not_submitted")
                or result.get("partial")
            ):
                continue
            before = len(facts)
            walk(result.get("data"))
            message = str(result.get("message") or "").strip()
            if message and message not in {"执行成功", "操作成功", "成功"}:
                message_times = _extract_time_claims(message)
                for claim in message_times:
                    temporal = {"date": claim["date"], "hour": claim["hour"], "minute": claim["minute"]}
                    if any(value is not None for value in temporal.values()):
                        append_fact("time", "time", claim["raw"], temporal=temporal,
                                    units=(), labels=("时间", "几点", "到期", "截止"))
                for claim in _extract_number_claims(message, message_times):
                    if claim.get("value") is None or not claim.get("unit"):
                        continue
                    unit = claim["unit"]
                    inferred = {
                        "积分": "points", "元": "cost", "金币": "coins", "天": "days",
                        "小时": "hours", "分钟": "minutes", "秒": "seconds",
                    }.get(unit, "count")
                    kind, labels, units = _fact_spec(inferred)
                    append_fact(inferred, "number", claim["value"], units=units, labels=labels)
                if len(facts) == before:
                    append_fact("message", "content", message, labels=("结果", "信息", "记录"))
        return facts

    @staticmethod
    def _claim_near_labels(text, claim, fact, distance=24):
        window = text[max(0, claim["start"] - distance):min(len(text), claim["end"] + distance)].lower()
        return any(label and label in window for label in fact.get("labels") or ())

    @staticmethod
    def _fact_empty_claim(text, fact):
        source = str(text or "")
        lower = source.lower()
        for label in fact.get("labels") or ():
            if not label:
                continue
            start = 0
            while True:
                index = lower.find(label, start)
                if index < 0:
                    break
                start = index + len(label)
                if _is_screenshot_attributed(source, index):
                    continue
                after = source[index + len(label):index + len(label) + 14]
                before = source[max(0, index - 12):index]
                if re.match(
                    r"^[是为]?\s*(?:空(?:的)?|为空|没有|无|暂无|没查到|查不到|找不到|不存在|未提供|未返回|未知|不知道|无法确定|不确定|null|none|n/a)",
                    after,
                    flags=re.IGNORECASE,
                ):
                    return True
                if re.search(
                    r"(?:没有|没查到|未查到|查不到|找不到|无|暂无|不存在|不知道|无法确定|不确定)\s*(?:任何|具体|有效)?\s*$",
                    before,
                ):
                    return True
        return False

    @staticmethod
    def _temporal_claim_mismatch(expected, claim):
        if expected.get("date") is not None and claim.get("date") is not None:
            if expected["date"] != claim["date"]:
                return True
        expected_hour = expected.get("hour")
        claim_hour = claim.get("hour")
        if expected_hour is not None and claim_hour is not None:
            if claim.get("colon"):
                if expected_hour != claim_hour:
                    return True
            else:
                if expected_hour % 12 != claim_hour % 12 and expected_hour != claim_hour:
                    return True
            expected_minute = expected.get("minute")
            claim_minute = claim.get("minute")
            if expected_minute is not None:
                if claim_minute is None:
                    if expected_minute != 0:
                        return True
                elif expected_minute != claim_minute:
                    return True
        return False

    @classmethod
    def _result_reply_consistency_issues(cls, reply, results, user_text=""):
        text = str(reply or "").strip()
        if not text:
            return []
        facts = cls._verified_tool_facts(results)
        if not facts:
            return []
        issues = []
        normalized = text.strip("。.!！?？ ").lower()
        user = str(user_text or "")
        asks_time = bool(re.search(r"几点|什么时候|何时|时间|日期|到期|截止|多久|成熟", user))

        time_facts = [fact for fact in facts if fact["kind"] == "time"]
        number_facts = [fact for fact in facts if fact["kind"] == "number"]
        content_facts = [fact for fact in facts if fact["kind"] == "content"]
        time_claims = _extract_time_claims(text)
        number_claims = _extract_number_claims(text, time_claims)
        time_clusters = []
        for claim in time_claims:
            gap = ""
            if time_clusters:
                gap = text[time_clusters[-1][-1]["end"]:claim["start"]]
            if time_clusters and len(gap) <= 1 and not gap.strip():
                time_clusters[-1].append(claim)
            else:
                time_clusters.append([claim])
        authoritative_clusters = [
            [claim for claim in cluster if not _is_screenshot_attributed(text, claim["start"])]
            for cluster in time_clusters
        ]
        authoritative_clusters = [cluster for cluster in authoritative_clusters if cluster]

        for fact in time_facts:
            if cls._fact_empty_claim(text, fact):
                issues.append(f"工具返回的“{fact['labels'][0]}”是 {fact['value']}，回复却说它为空或没有记录。")
        for fact in content_facts:
            if cls._fact_empty_claim(text, fact):
                issues.append(f"工具返回的“{fact['labels'][0]}”有明确内容，回复却说它为空或没有。")
        for fact in number_facts:
            if fact["value"] != 0 and cls._fact_empty_claim(text, fact):
                issues.append(f"工具返回的“{fact['labels'][0]}”是 {fact['value']:g}，回复却说它为空或没有。")

        invalid_time_claims = _invalid_time_claims(text)
        if time_facts and invalid_time_claims:
            for item in invalid_time_claims:
                window = text[max(0, item["start"] - 12):item["end"] + 12]
                near_label = any(
                    label in window
                    for fact in time_facts
                    for label in fact.get("labels") or ()
                    if label
                )
                if asks_time or near_label:
                    issues.append(
                        f"工具返回的“{time_facts[0]['labels'][0]}”是 {time_facts[0]['value']}，回复里的 {item['raw']} 不是有效时间。"
                    )
                    break

        for fact in time_facts:
            candidates = []
            for cluster in authoritative_clusters:
                near_label = any(cls._claim_near_labels(text, claim, fact) for claim in cluster)
                if near_label or (len(authoritative_clusters) == 1 and len(time_facts) == 1):
                    candidates.extend(cluster)
            for claim in candidates:
                if _is_screenshot_attributed(text, claim["start"]):
                    continue
                prefix = text[max(0, claim["start"] - 6):claim["start"]]
                if (
                    not cls._claim_near_labels(text, claim, fact)
                    and re.search(r"(?:现在|目前|当前|今天)$", prefix)
                ):
                    continue
                if cls._temporal_claim_mismatch(fact["temporal"], claim):
                    issues.append(
                        f"工具返回的“{fact['labels'][0]}”是 {fact['value']}，回复写成了 {claim['raw']}。"
                    )
                    break

        for fact in number_facts:
            for claim in number_claims:
                value = claim.get("value")
                if value is None or abs(value - fact["value"]) < 1e-9:
                    continue
                if _is_screenshot_attributed(text, claim["start"]) or _is_negated_number_claim(text, claim["start"]):
                    continue
                label_near = cls._claim_near_labels(text, claim, fact, distance=8)
                unit = claim.get("unit") or ""
                same_unit_facts = [item for item in number_facts if unit and unit in item.get("units", ())]
                unit_owner = len(same_unit_facts) == 1 and same_unit_facts[0] is fact
                if same_unit_facts and not unit_owner:
                    continue
                if unit and not same_unit_facts and not label_near:
                    continue
                generic_asked = bool(
                    re.search(r"多少|几|数量|个数|几条|几次|余额|剩多少|价格|费用", str(user_text or ""))
                )
                if not label_near and not unit_owner and not (
                    len(number_facts) == 1 and unit and generic_asked
                ):
                    continue
                issues.append(
                    f"工具返回的“{fact['labels'][0]}”是 {fact['value']:g}，回复写成了 {claim['raw']}。"
                )
                break

        if normalized in _EMPTY_REPLY_VALUES and (time_facts or number_facts or content_facts):
            issues.append("工具已经返回明确事实，回复却只给了空值或“不知道”。")
        elif _GENERIC_EMPTY_RE.search(text):
            correct_time = any(
                not _is_screenshot_attributed(text, claim["start"])
                and not any(cls._temporal_claim_mismatch(fact["temporal"], claim) for fact in time_facts)
                for claim in time_claims
            ) if time_facts else False
            correct_number = any(
                any(abs(claim.get("value", -1) - fact["value"]) < 1e-9 for fact in number_facts)
                for claim in number_claims
            ) if number_facts else False
            asks_number = bool(re.search(r"多少|几|数量|个数|余额|价格|费用", user))
            if (time_facts and asks_time and not correct_time) or (
                number_facts and asks_number and not correct_number
            ):
                issues.append("工具已经返回明确的核实事实，回复却说查询结果为空或没有记录。")

        return list(dict.fromkeys(issues))

    @classmethod
    def _result_reply_is_consistent(cls, reply, results, user_text=""):
        return not cls._result_reply_consistency_issues(reply, results, user_text)

    @staticmethod
    def _failure_fact_note(results):
        failed = list(results or [])
        if any(item.get("refund_failed") for item in failed):
            return "事实提示：本次操作的积分退回未完成，必须在回复中如实说明退回失败、需要管理员处理。"
        refunded = sum(int(item.get("points_refunded") or 0) for item in failed)
        if refunded:
            return f"事实提示：本次失败已退回 {refunded} 积分，回复中必须如实说明已退回 {refunded} 积分；不要邀请用户再试一次。"
        return ""

    @staticmethod
    def _failure_reply_is_safe(reply, failure_results=None, refund_facts=None):
        text = str(reply or "").strip()
        if not text:
            return False
        if any(token in text for token in ("Traceback", "request_id", "Error code:", "❌", "success=False")):
            return False
        for item in failure_results or []:
            name = str(item.get("name") or "")
            if len(name) >= 4 and name in text:
                return False
        refund_items = list(refund_facts) if refund_facts else list(failure_results or [])
        if any(item.get("refund_failed") for item in refund_items):
            return "退回" in text and "管理员" in text
        refunded = sum(int(item.get("points_refunded") or 0) for item in refund_items)
        if refunded:
            return "退回" in text and str(refunded) in text
        return True

    @staticmethod
    def _make_fake_tool_loop_message(content: str):
        return type("FakeMessage", (), {"content": content, "tool_calls": None, "_transport_failed": True})()

    def _get_last_successful_tool_result_text(self) -> str:
        for record in reversed(self.msg_list):
            if record.get("role") != "tool":
                continue

            raw_content = str(record.get("content") or "").strip()
            if not raw_content:
                continue

            try:
                payload = json.loads(raw_content)
            except Exception:
                continue

            if not isinstance(payload, dict) or not payload.get("success", False):
                continue
            data_value = payload.get("data")
            if isinstance(data_value, dict) and data_value.get("catalog"):
                # 目录/搜索工具只是中间加载步骤，不能当成给用户的最终回复。
                continue

            message = str(payload.get("message") or "").strip()
            if message and message != "执行成功":
                return _strip_model_thought(message)

            data = payload.get("data")
            if data is None:
                continue
            data_text = self._format_tool_data_for_user(data).strip()
            if data_text:
                return _strip_model_thought(data_text)

        return ""

    def _build_tool_loop_failure_reply(self) -> str:
        # 模型调用失败时不编造系统话术：只保留已验证的工具结果原文（若有），否则保持沉默。
        return self._get_last_successful_tool_result_text()

    async def _call_tool_loop_model_once(
        self,
        *,
        model: str,
        client: OpenAI,
        request_params: Dict[str, Any],
    ):
        response = await create_completion(client, **request_params)
        if isinstance(response, str):
            reset_model_invalid_response_state(model)
            return self._make_fake_tool_loop_message(response)

        current_message = extract_completion_message(response)
        reset_model_invalid_response_state(model)
        return current_message

    async def _recover_tool_loop_after_invalid_response(
        self,
        *,
        failed_model: str,
        request_params: Dict[str, Any],
    ):
        fallback_model = self._get_official_fallback_model()
        if (
            not fallback_model
            or fallback_model == failed_model
            or not has_official_llm_fallback_upstream()
        ):
            print("[工具调用] DeepSeek 官方兜底未配置可用上游，无法接管这次工具循环")
            return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())

        print(f"[工具调用] 模型 {failed_model} 连续无效响应，切换到 DeepSeek 官方兜底 {fallback_model}")
        fallback_params = dict(request_params)
        fallback_params["model"] = fallback_model
        fallback_params["extra_body"] = {"thinking": {"type": "disabled"}}

        try:
            fallback_client = get_official_llm_fallback_upstream_context(fallback_model).client
            return await self._call_tool_loop_model_once(
                model=fallback_model,
                client=fallback_client,
                request_params=fallback_params,
            )
        except InvalidModelResponseError as exc:
            self._log_invalid_model_response(fallback_model, exc, prefix="[工具调用]")
            return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())
        except Exception as exc:
            print(f"[工具调用] DeepSeek 官方兜底调用失败: {type(exc).__name__}")
            return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())

    async def _request_tool_loop_message_with_recovery(
        self,
        *,
        model: str,
        client: OpenAI,
        request_params: Dict[str, Any],
        log_label: str,
    ):
        for attempt in range(2):
            try:
                if attempt == 1:
                    print(f"[工具调用] 模型 {model} {log_label}上一次返回无效响应，立即重试 1 次")
                return await self._call_tool_loop_model_once(
                    model=model,
                    client=client,
                    request_params=request_params,
                )
            except InvalidModelResponseError as exc:
                if attempt == 0:
                    print(f"[工具调用] 模型 {model} {log_label}返回无效响应，准备立即重试: {exc.reason}")
                    if exc.summary:
                        print(f"[API DEBUG] 模型 {model} 无效响应摘要: {exc.summary}")
                    continue

                self._log_invalid_model_response(model, exc, prefix="[工具调用]")
                return await self._recover_tool_loop_after_invalid_response(
                    failed_model=model,
                    request_params=request_params,
                )
            except APIError as exc:
                print(f"[工具调用] 工具执行后的模型请求失败 {type(exc).__name__}")
                return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())
            except Exception as exc:
                print(f"[工具调用] 工具执行后的模型请求异常 {type(exc).__name__}")
                return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())

        return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())

    def _finalize_tool_loop_reply(self, reply: str, reasoning_content: str = "") -> str:
        final_text = _strip_model_thought((reply or "").strip())
        if final_text:
            record = make_dict("assistant", final_text)
            if reasoning_content:
                record["reasoning_content"] = reasoning_content
            self.add_message(record)
        return final_text

    async def _run_tool_loop_langgraph(
        self,
        *,
        first_message,
        context: Dict[str, Any],
        model: str,
        client: OpenAI,
        temperature: float,
        exclude_categories: List[str],
        tools_enable: bool,
        thinking_enable: bool,
    ) -> str:
        from langgraph.graph import END, StateGraph

        from .model_requests import current_model_run
        from .task_policy import Execution
        budget = context.setdefault("_execution", getattr(current_model_run(), "execution", None) or Execution())
        tool_result_offset = len(context.get("_task_tool_results") or [])
        max_rounds = 6
        if budget.rounds >= max_rounds or budget.calls >= 16:
            return ""
        def _current_tools_schema():
            return self._get_openai_tools_schema(
                exclude_categories=exclude_categories,
                tools_enable=tools_enable,
                context=context,
            )

        def _request_messages(state: _ToolLoopState, extra_rules=(), tools_schema=None):
            from .native_media import attach_native
            request_messages = self._build_request_messages()
            if state.get("any_failed"):
                request_messages.append(make_dict("system", FAILURE_REPLY_RULE))
                fact_note = self._failure_fact_note(state.get("failure_facts"))
                if fact_note:
                    request_messages.append(make_dict("system", fact_note))
            if any(
                item.get("pending") or item.get("waiting_confirmation")
                for item in state.get("tool_results") or []
            ):
                request_messages.append(make_dict("system", PENDING_REPLY_RULE))
            for rule in extra_rules:
                if rule:
                    request_messages.append(make_dict("system", rule))
            request_messages = attach_native(request_messages, context.get("_native_parts"))
            self._apply_effective_tool_prompt(request_messages, tools_schema)
            if tools_schema:
                request_messages = self._append_tool_catalog_prompt(request_messages, context)
            return request_messages

        async def _node_tools(state: _ToolLoopState) -> Dict[str, Any]:
            message = state["current_message"]
            budget.rounds += 1
            executed = await self._execute_tool_calls(message, context)
            results = executed.get("tool_results") or []
            failures = [
                item for item in results
                if not item.get("success") and not item.get("pending") and not item.get("waiting_confirmation")
            ]
            recoverable = [
                item for item in failures
                if item.get("parameter_error")
                or str(item.get("message", "")).startswith("工具参数无效")
            ]
            retry_tool, retry_message, retry_stage = "", "", 0
            if failures and len(recoverable) == len(failures):
                previous_tool = str(state.get("parameter_retry_tool") or "")
                names = {str(item.get("name") or "") for item in results}
                if previous_tool and previous_tool not in names and len(recoverable) == 1:
                    # 模型先调用只读查询补齐真实数据，原参数错误仍保留待重试。
                    retry_tool = previous_tool
                    retry_message = str(state.get("parameter_retry_message") or "")
                    retry_stage = 1
                    executed["any_failed"] = False
                elif len(recoverable) == 1:
                    first = recoverable[0]
                    tool_key = f"param:{first.get('name') or ''}"
                    used = int(budget.recoveries.get(tool_key) or 0)
                    if used < 2 and budget.rounds < max_rounds:
                        budget.recoveries[tool_key] = used + 1
                        executed["any_failed"] = False
                        retry_tool = str(first.get("name") or "")
                        retry_message = str(first.get("message") or "")[:400]
                        retry_stage = 1
            elif not failures and state.get("parameter_retry_tool"):
                previous_tool = str(state.get("parameter_retry_tool") or "")
                names = {str(item.get("name") or "") for item in results}
                if previous_tool and previous_tool not in names:
                    retry_tool = previous_tool
                    retry_message = str(state.get("parameter_retry_message") or "")
                    retry_stage = 1
            summaries = list(state.get("tool_summaries") or [])
            if executed.get("user_text"):
                summaries.append(executed["user_text"])
            prior_facts = list(state.get("failure_facts") or [])
            new_facts = [
                item for item in results if not item.get("success")
                and not item.get("pending") and not item.get("waiting_confirmation")
                and (item.get("refund_failed") or item.get("points_refunded"))
            ]
            answered_directly = bool(results) and all(
                item.get("answered")
                or (
                    (item.get("pending") or item.get("waiting_confirmation"))
                    and item.get("delivered")
                )
                for item in results
            )
            return {
                "tool_summaries": summaries,
                "rounds_used": budget.rounds,
                "any_failed": bool(executed.get("any_failed")),
                "tool_results": results,
                "failure_facts": [*prior_facts, *new_facts],
                'delivery_complete': bool(executed.get('delivery_complete')),
                "answered_directly": answered_directly,
                "parameter_retry_tool": retry_tool,
                "parameter_retry_message": retry_message,
                "parameter_retry_stage": retry_stage,
            }

        async def _node_model(state: _ToolLoopState) -> Dict[str, Any]:
            from .model_requests import current_model_run
            run = current_model_run()
            level = getattr(run, "budget_level", 0)
            exhausted = budget.rounds >= max_rounds or budget.calls >= 16
            final_round = exhausted
            extra_rules = []
            replan_exhausted = bool(state.get("any_failed")) and budget.replans >= 2
            if state.get("any_failed") and not replan_exhausted:
                # TA06：失败后允许模型重新制定完整方案，最多 2 次。
                budget.replans += 1
            allow_tools = not final_round and level < 90 and not replan_exhausted
            if replan_exhausted:
                extra_rules.append(FINAL_REPLY_RULE)
            retry_tool = str(state.get("parameter_retry_tool") or "") if allow_tools else ""
            retry_stage = int(state.get("parameter_retry_stage") or 0) if retry_tool else 0
            if retry_tool:
                extra_rules.append(PARAMETER_RETRY_RULE.format(tool=retry_tool))
                retry_message = str(state.get("parameter_retry_message") or "").strip()
                if retry_message:
                    extra_rules.append(f"上次参数错误信息：{retry_message}")
            if state.get("delivery_complete"):
                extra_rules.append(DELIVERY_REPLY_RULE)
            elif exhausted:
                extra_rules.append(FINAL_REPLY_RULE)
            tools_schema = _current_tools_schema() if allow_tools else []
            print(
                f"[工具目录] 本轮请求附带 {len(tools_schema)} 个工具: "
                f"{[tool['function']['name'] for tool in tools_schema]}"
            )
            request_messages = _request_messages(state, extra_rules, tools_schema)
            request_params = {
                "model": model,
                "messages": request_messages,
                "temperature": temperature,
            }
            if level >= 70:
                request_params["max_tokens"] = min(512, run.max_tokens)
            request_params["extra_body"] = {"thinking": {"type": "enabled" if thinking_enable else "disabled"}}
            if tools_schema and allow_tools:
                request_params["tools"] = tools_schema
                request_params["tool_choice"] = "auto"
                if retry_tool and retry_stage >= 2 and any(
                    tool["function"]["name"] == retry_tool for tool in tools_schema
                ):
                    # 第一次纠参允许模型先调用只读查询；若它仍只回文字，再强制调用同一工具。
                    request_params["tool_choice"] = {
                        "type": "function",
                        "function": {"name": retry_tool},
                    }
                    request_params["extra_body"] = {"thinking": {"type": "disabled"}}
            current_message = await self._request_tool_loop_message_with_recovery(
                model=model,
                client=client,
                request_params=request_params,
                log_label="在 LangGraph 工具循环中",
            )
            return {
                "current_message": current_message,
                "parameter_retry_stage": (retry_stage + 1) if retry_tool else 0,
            }

        def _should_continue(state: _ToolLoopState) -> str:
            message = state.get("current_message")
            rounds_used = int(state.get("rounds_used", 0))
            if rounds_used >= max_rounds or budget.calls >= 16:
                return "end"
            if not tools_enable:
                return "end"
            if getattr(message, "tool_calls", None):
                return "continue"
            if (state.get("parameter_retry_tool")
                    and int(state.get("parameter_retry_stage") or 0) < 3):
                return "model"
            return "end"

        graph = StateGraph(_ToolLoopState)
        graph.add_node("tools", _node_tools)
        graph.add_node("model", _node_model)
        graph.set_entry_point("tools")
        graph.add_conditional_edges(
            "tools",
            lambda state: "end" if state.get("answered_directly") else "model",
            {"model": "model", "end": END},
        )
        graph.add_conditional_edges(
            "model", _should_continue, {"continue": "tools", "model": "model", "end": END},
        )
        app = graph.compile()

        state = await app.ainvoke(
            {
                "current_message": first_message,
                "tool_summaries": [],
                "rounds_used": 0,
                "any_failed": False,
                "tool_results": [],
                "failure_facts": [],
                "delivery_complete": False,
                "answered_directly": False,
                "parameter_retry_tool": "",
                "parameter_retry_message": "",
                "parameter_retry_stage": 0,
            }
        )

        if state.get("answered_directly"):
            # 工具已经直接把完整回答/确认方案发给用户，不再追加第二条模型回复。
            return ""
        current_message = state.get("current_message")
        if getattr(current_message, "tool_calls", None):
            # 轮数用尽时模型还在要工具：去掉工具再请求一次，让模型自己转述已有结果，不发系统模板句。
            from .model_requests import current_model_run
            run = current_model_run()
            level = getattr(run, "budget_level", 0)
            request_params = {
                "model": model,
                "messages": _request_messages(state, [FINAL_REPLY_RULE]),
                "temperature": temperature,
                "extra_body": {"thinking": {"type": "enabled" if thinking_enable else "disabled"}},
            }
            if level >= 70:
                request_params["max_tokens"] = min(512, run.max_tokens)
            current_message = await self._request_tool_loop_message_with_recovery(
                model=model,
                client=client,
                request_params=request_params,
                log_label="在工具轮数用尽后的自然回复中",
            )
        final_text = (getattr(current_message, "content", "") or "").strip()
        if (not final_text and not state.get("answered_directly")
                and not getattr(current_message, "_transport_failed", False)
                and (state.get("tool_results") or state.get("tool_summaries"))
                and budget.rounds < max_rounds):
            # 模型空输出时再请求模型依据已有事实自然转述，绝不用系统模板代替或静默丢答。
            from .model_requests import current_model_run
            run = current_model_run()
            level = getattr(run, "budget_level", 0)
            retry_params = {
                "model": model,
                "messages": _request_messages(state, [RELAY_RESULT_RULE]),
                "temperature": temperature,
                "extra_body": {"thinking": {"type": "enabled" if thinking_enable else "disabled"}},
            }
            if level >= 70:
                retry_params["max_tokens"] = min(512, run.max_tokens)
            try:
                relay_message = await self._request_tool_loop_message_with_recovery(
                    model=model, client=client, request_params=retry_params,
                    log_label="在工具结果空回复后重试自然转述中",
                )
                relay_text = (getattr(relay_message, "content", "") or "").strip()
                if relay_text:
                    final_text = relay_text
                    current_message = relay_message
            except Exception as exc:
                print(f"[工具调用] 空回复后的自然转述未完成 {type(exc).__name__}")
        failures = [
            item for item in (state.get("tool_results") or [])
            if not item.get("success") and not item.get("answered")
            and not item.get("pending") and not item.get("waiting_confirmation")
        ]
        if final_text and (failures or state.get("failure_facts")) and not self._failure_reply_is_safe(
            final_text, failures, state.get("failure_facts"),
        ):
            # 不拿系统兜底句顶替：让模型按约束重写一次，仍不合格就保持沉默。
            from .model_requests import current_model_run
            run = current_model_run()
            level = getattr(run, "budget_level", 0)
            extra_rules = [UNSAFE_REPLY_RULE]
            if state.get("delivery_complete"):
                extra_rules.append(DELIVERY_REPLY_RULE)
            request_params = {
                "model": model,
                "messages": _request_messages(state, extra_rules),
                "temperature": temperature,
                "extra_body": {"thinking": {"type": "enabled" if thinking_enable else "disabled"}},
            }
            if level >= 70:
                request_params["max_tokens"] = min(512, run.max_tokens)
            try:
                corrected = await self._call_tool_loop_model_once(
                    model=model, client=client, request_params=request_params,
                )
            except Exception as exc:
                print(f"[工具调用] 失败回复改写未完成 {type(exc).__name__}")
                return ""
            corrected_text = (getattr(corrected, "content", "") or "").strip()
            if not corrected_text or not self._failure_reply_is_safe(
                corrected_text, failures, state.get("failure_facts"),
            ):
                return ""
            final_text = corrected_text
        successful_results = [
            entry.get("result")
            for entry in (context.get("_task_tool_results") or [])[tool_result_offset:]
            if isinstance(entry, dict) and isinstance(entry.get("result"), dict)
        ]
        user_text = str(context.get("message") or "")
        if final_text and successful_results:
            issues = self._result_reply_consistency_issues(final_text, successful_results, user_text)
            if issues:
                from .model_requests import current_model_run
                run = current_model_run()
                level = getattr(run, "budget_level", 0)
                request_params = {
                    "model": model,
                    "messages": _request_messages(
                        state,
                        [RESULT_CONSISTENCY_REPLY_RULE, "已核实事实提示：" + "；".join(issues)],
                    ),
                    "temperature": temperature,
                    "extra_body": {"thinking": {"type": "enabled" if thinking_enable else "disabled"}},
                }
                if level >= 70:
                    request_params["max_tokens"] = min(512, run.max_tokens)
                try:
                    corrected = await self._call_tool_loop_model_once(
                        model=model, client=client, request_params=request_params,
                    )
                except Exception as exc:
                    print(f"[工具调用] 事实一致性回复改写未完成 {type(exc).__name__}")
                    return ""
                corrected_text = (getattr(corrected, "content", "") or "").strip()
                if not corrected_text or self._result_reply_consistency_issues(
                    corrected_text, successful_results, user_text,
                ):
                    return ""
                final_text = corrected_text
        if not final_text:
            return ""
        return self._finalize_tool_loop_reply(final_text, getattr(current_message, "reasoning_content", "") or "")


__all__ = ["ToolBackendMixin"]
