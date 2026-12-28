"""仅分流明确的功能请求。自由文本留给各业务自己的消息入口。"""

import asyncio
import copy
import json
import re
from datetime import datetime, timedelta
from types import SimpleNamespace
from time import monotonic, time

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent
from .natural_commands import message_request, plain
from src.support.core import Services
from src.support.timezone import BOT_TIMEZONE


class _StopOnce:
    """所有本地入口共用的传播停止守卫，底层 matcher 最多停止一次。"""

    def __init__(self, matcher):
        self._matcher = matcher
        self._stopped = False

    def stop_propagation(self):
        if self._stopped:
            return
        self._stopped = True
        if self._matcher is not None:
            self._matcher.stop_propagation()

    def __getattr__(self, name):
        return getattr(self._matcher, name)


_LOOKUP = {
    "签到": (Services.SignIn, "sign_in"),
    "我的等级": (Services.SignIn, "show_personal_center"),
    "连续签到天数": (Services.SignIn, "show_personal_center"),
    "签到状态": (Services.SignIn, "show_personal_center"),
    "签到倍率": (Services.SignIn, "show_affinity"),
    "我的积分": (Services.SignIn, "show_personal_center"),
    "积分余额": (Services.SignIn, "show_personal_center"),
    "我的余额": (Services.SignIn, "show_personal_center"),
    "换回声望头衔": (Services.Vote, "equip_reputation_title"),
    "卸下成就头衔": (Services.Title, "unequip_achievement"),
    "我的成就": (Services.Title, "show_achievements"),
    "我的好感度": (Services.SignIn, "show_affinity"),
    "个人中心": (Services.SignIn, "show_personal_center"),
    "农场库存": (Services.Farm, "crops"),
    "我的作物": (Services.Farm, "crops"),
    "我的种子": (Services.Farm, "seeds"),
    "农场地块": (Services.Farm, "farm_plots"),
    "种子商店": (Services.Farm, "farm_shop"),
    "我的农场": (Services.Farm, "my_farm"),
    "我的提醒": (Services.Schedule, "list_scheduled_tasks"),
    "今天的词云": (Services.Wordcloud, "wordcloud_today"),
    "今日词云": (Services.Wordcloud, "wordcloud_today"),
    "词云定时发送状态": (Services.Wordcloud, "daily_schedule_status"),
    "取消每日词云": (Services.Wordcloud, "daily_schedule_disable"),
    "关闭每日词云": (Services.Wordcloud, "daily_schedule_disable"),
    "学习日志": (Services.Reminder, "edit_reminder_tasks"),
    "编辑学习日志": (Services.Reminder, "edit_reminder_tasks"),
}
_SWITCHES = {
    "工具": ("toggle_tools", "tools_enable"), "工具调用": ("toggle_tools", "tools_enable"),
    "语音": ("toggle_voice", "voice_enable"), "BGM": ("toggle_bgm", "music_enable"),
    "思考模式": ("toggle_thinking", "thinking_enable"), "限频": ("toggle_rate_limit", "rate_limit_enable"),
}
_GROUP = re.compile(r"(?:群号?|在群?)\s*(\d{5,12})\s*(?:群|的|里)?")
_PRIVATE_ALIASES = {
    "我的等级": ("command", Services.SignIn, "show_personal_center"),
    "连续签到天数": ("command", Services.SignIn, "show_personal_center"),
    "签到状态": ("command", Services.SignIn, "show_personal_center"),
    "签到倍率": ("command", Services.SignIn, "show_affinity"),
    "我的积分": ("command", Services.SignIn, "show_personal_center"),
    "积分余额": ("command", Services.SignIn, "show_personal_center"),
    "我的余额": ("command", Services.SignIn, "show_personal_center"),
    "个人中心": ("command", Services.SignIn, "show_personal_center"),
    "我的声望": ("command", Services.SignIn, "show_personal_center"),
    "我的好感度": ("command", Services.SignIn, "show_affinity"),
    "农场库存": ("command", Services.Farm, "crops"),
    "我的提醒": ("mode", "reminder_list"),
    "退出活动": ("mode", "activity_exit"),
    "退出我的活动": ("mode", "activity_exit"),
}

_PRIVATE_COMMAND_TARGETS = {
    "签到": ("command", Services.SignIn, "sign_in"),
    "我的农场": ("command", Services.Farm, "my_farm"),
    "农场地块": ("command", Services.Farm, "farm_plots"),
    "种子商店": ("command", Services.Farm, "farm_shop"),
    "农场详述": ("command", Services.Farm, "farm_details"),
    "我的种子": ("command", Services.Farm, "seeds"),
    "我的作物": ("command", Services.Farm, "crops"),
    "农场帮助": ("command", Services.Farm, "farm_help"),
    "农场": ("command", Services.Farm, "farm_help"),
    "开通农场": ("command", Services.Farm, "register_farm"),
    "购买种子": ("command", Services.Farm, "buy_seed"),
    "播种": ("command", Services.Farm, "sow"),
    "收获": ("command", Services.Farm, "harvest"),
    "清理枯株": ("command", Services.Farm, "eradicate"),
    "出售作物": ("command", Services.Farm, "sell"),
    "开垦农场": ("command", Services.Farm, "reclaim"),
    "土地升级": ("command", Services.Farm, "upgrade"),
    "设置头衔": ("command", Services.Title, "set_title"),
    "佩戴成就": ("command", Services.Title, "equip_achievement"),
    "卸下成就": ("command", Services.Title, "unequip_achievement"),
    "我要参加": ("command", Services.Activity, "join_activity"),
    "报名活动": ("command", Services.Activity, "enroll_activity"),
    "我的活动": ("command", Services.Activity, "get_activity"),
    "查看定时任务": ("mode", "reminder_list"),
    "雪豹成就": ("mode", "achievement_show"),
}

_FARM_QUERY_ACTIONS = {
    "my_farm", "farm_plots", "farm_shop", "farm_details", "seeds", "crops", "farm_help",
}
_FARM_WRITE_ACTIONS = {
    "register_farm", "buy_seed", "sow", "harvest", "eradicate", "sell", "reclaim", "upgrade",
}
_SELECTION_CANCEL = {"算了", "取消", "退出"}
_REMINDER_CANCEL = {"算了", "取消", "退出"}
_PRIVATE_STATE_SERVICE = "local_interactions"
_PRIVATE_STATE_SCOPE = "private"
_private_state_store = None
_group_choices = {}


class _PrivateGroup:
    """把目标群业务的所有即时反馈固定投递到本人私聊。"""

    def __init__(self, base_group, bot, user_id):
        self._base_group = base_group
        self._bot = bot
        self._private_user_id = int(user_id)
        self._sent = set()
        self.sent_count = 0

    def __getattr__(self, name):
        return getattr(self._base_group, name)

    @staticmethod
    def _message_id(receipt):
        raw = receipt.get("message_id") if isinstance(receipt, dict) else getattr(receipt, "message_id", None)
        try:
            return int(raw) if raw not in (None, "") else 0
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _render(message):
        if isinstance(message, (bytes, bytearray)):
            rendered = Message(MessageSegment.image(bytes(message)))
        elif isinstance(message, Message):
            rendered = message
        elif isinstance(message, MessageSegment):
            rendered = Message(message)
        else:
            rendered = Message(str(message))
        cleaned = Message()
        for segment in rendered:
            if segment.type != "at":
                cleaned.append(segment)
        return cleaned

    async def send_msg(self, message, *, at_user_id=None):
        rendered = self._render(message)
        if not rendered:
            return None
        result = await self._bot.send_private_msg(user_id=self._private_user_id, message=rendered)
        mid = self._message_id(result)
        if mid:
            self._sent.add(mid)
        self.sent_count += 1
        from src.support.tool_delivery import record_delivery
        record_delivery(result, message=rendered)
        return result

    async def send_private_msg(self, *, user_id, message):
        if int(user_id) != self._private_user_id:
            raise PermissionError("私聊目标与已验证用户不一致")
        return await self.send_msg(message)

    async def delete_msg(self, message_id):
        try:
            mid = int(message_id)
        except (TypeError, ValueError):
            return
        if mid not in self._sent:
            return
        self._sent.discard(mid)
        deleter = getattr(self._bot, "delete_msg", None)
        if callable(deleter):
            await deleter(message_id=mid)
        else:
            await self._base_group.delete_msg(mid)

    async def send_forward_msg(self, nodes):
        sender = getattr(self._bot, "send_private_forward_msg", None)
        if callable(sender):
            result = await sender(user_id=self._private_user_id, messages=nodes)
            mid = self._message_id(result)
            if mid:
                self._sent.add(mid)
            self.sent_count += 1
            from src.support.tool_delivery import record_delivery
            text = "\n".join(
                str((node.get("data") or {}).get("content") or "")
                for node in (nodes or [])
                if isinstance(node, dict)
            )
            record_delivery(result, message=Message(text or "操作结果已发送"))
            return result
        text = "\n".join(
            str((node.get("data") or {}).get("content") or "")
            for node in (nodes or [])
            if isinstance(node, dict)
        )
        return await self.send_msg(text or "操作结果已发送")


class _PrivateEvent:
    """带目标群范围、但只代表原私聊消息的事件代理。"""

    def __init__(self, event, group_id, member):
        self._event = event
        self.group_id = int(group_id)
        self._private_target_group_id = int(group_id)
        self.message_type = "private"
        self.to_me = True
        self._verified_private_member = dict(member or {})
        sender = getattr(event, "sender", None)
        uid = int(member.get("user_id") or getattr(event, "user_id", 0) or 0)
        self.sender = SimpleNamespace(
            user_id=uid,
            nickname=str(member.get("nickname") or getattr(sender, "nickname", "") or ""),
            card=str(member.get("card") or getattr(sender, "card", "") or ""),
            role=str(member.get("role") or getattr(sender, "role", "") or ""),
        )

    def __getattr__(self, name):
        return getattr(self._event, name)

    def is_tome(self):
        return True


class _PrivateManager:
    """限定单个目标群和单个私聊人的服务管理器视图。"""

    def __init__(self, base_manager, private_group, group_id, self_id, event):
        self._base_manager = base_manager
        self._private_group = private_group
        self._target_group_id = int(group_id)
        self._self_id = str(self_id)
        self._event = event

    def __getattr__(self, name):
        return getattr(self._base_manager, name)

    def _check_identity(self, group_id, self_id=None):
        if int(group_id or 0) != self._target_group_id:
            raise PermissionError("私聊请求不能切换到其他群")
        if self_id not in (None, "") and str(self_id) != self._self_id:
            raise PermissionError("私聊请求不能切换到其他机器人")

    def get_group(self, group_id, *, self_id=None):
        self._check_identity(group_id, self_id)
        return self._private_group

    async def get_service(self, group_id, service_type, *, self_id=None):
        self._check_identity(group_id, self_id)
        service = await self._base_manager.get_service(
            self._target_group_id,
            service_type,
            self_id=self._event.self_id,
        )
        clone = copy.copy(service)
        clone.group = self._private_group
        for attribute in ("activities", "applications"):
            mapping = getattr(service, attribute, None)
            if not isinstance(mapping, dict):
                continue
            rebound = {}
            for key, item in mapping.items():
                value = copy.copy(item)
                if hasattr(value, "group"):
                    value.group = self._private_group
                rebound[key] = value
            setattr(clone, attribute, rebound)
        return clone


def _get_private_state_store():
    global _private_state_store
    if _private_state_store is None:
        _private_state_store = _PrivateInteractionStateStore()
    return _private_state_store


class _PrivateInteractionStateStore:
    """私聊跨群选择/提醒草稿的持久状态，独立于任何目标群数据库。"""

    def __init__(self, db_path=None):
        from src.support.db import AIAssistantStateDatabase
        self._db = AIAssistantStateDatabase(db_path)
        self.conn = self._db.conn
        with self.conn:
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS private_interaction_state (
                    service_name TEXT NOT NULL,
                    scope TEXT NOT NULL,
                    entry_key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (service_name, scope, entry_key)
                )
                """
            )

    def get_service_state_entry(self, service_name, scope, entry_key):
        row = self.conn.execute(
            "SELECT value_json FROM private_interaction_state "
            "WHERE service_name = ? AND scope = ? AND entry_key = ?",
            (service_name, scope, entry_key),
        ).fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return None

    def upsert_service_state_entry(self, service_name, scope, entry_key, value):
        with self.conn:
            self.conn.execute(
                """
                INSERT INTO private_interaction_state (
                    service_name, scope, entry_key, value_json
                ) VALUES (?, ?, ?, ?)
                ON CONFLICT(service_name, scope, entry_key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = CURRENT_TIMESTAMP
                """,
                (service_name, scope, entry_key, json.dumps(value, ensure_ascii=False)),
            )

    def delete_service_state_entry(self, service_name, scope, entry_key):
        with self.conn:
            self.conn.execute(
                "DELETE FROM private_interaction_state "
                "WHERE service_name = ? AND scope = ? AND entry_key = ?",
                (service_name, scope, entry_key),
            )

    def list_service_state_entries(self, service_name, scope=None):
        sql = (
            "SELECT scope, entry_key, value_json, created_at, updated_at "
            "FROM private_interaction_state WHERE service_name = ?"
        )
        params = [service_name]
        if scope is not None:
            sql += " AND scope = ?"
            params.append(scope)
        rows = self.conn.execute(sql + " ORDER BY scope, entry_key", tuple(params)).fetchall()
        result = []
        for row in rows:
            try:
                value = json.loads(row[2])
            except (TypeError, ValueError):
                value = None
            result.append({
                "scope": row[0],
                "entry_key": row[1],
                "value": value,
                "created_at": row[3],
                "updated_at": row[4],
            })
        return result


def _private_state_key(event, name):
    return f"{event.self_id}:{int(event.user_id)}:{name}"


def _load_group_choices(event):
    from src.support.authorization import scope
    key = scope(event)
    cached = _group_choices.get(key)
    now = time()
    if cached and cached[0] > now:
        return [dict(item) for item in cached[1]]
    if cached:
        _group_choices.pop(key, None)
    try:
        row = _get_private_state_store().get_service_state_entry(
            _PRIVATE_STATE_SERVICE,
            _PRIVATE_STATE_SCOPE,
            _private_state_key(event, "group_choice"),
        )
    except Exception:
        return []
    if not isinstance(row, dict):
        return []
    if (
        str(row.get("self_id")) != str(event.self_id)
        or int(row.get("user_id") or 0) != int(event.user_id)
    ):
        return []
    choices = []
    for item in row.get("choices") or []:
        if not isinstance(item, dict):
            continue
        try:
            expires_at = float(item.get("expires_at") or 0)
            eligible = tuple(
                int(value) for value in item.get("eligible") or []
                if str(value).isdigit()
            )
        except (TypeError, ValueError):
            continue
        previous = str(item.get("previous") or "").strip()
        if not previous or not eligible or expires_at <= now:
            continue
        choices.append({"previous": previous, "eligible": eligible, "expires_at": expires_at})
    if choices:
        _group_choices[key] = (max(item["expires_at"] for item in choices), tuple(choices))
    else:
        _clear_group_choice_entry(event)
    return [dict(item) for item in choices]


def _persist_group_choices(event, choices):
    from src.support.authorization import scope
    key = scope(event)
    if not choices:
        _group_choices.pop(key, None)
        try:
            _get_private_state_store().delete_service_state_entry(
                _PRIVATE_STATE_SERVICE,
                _PRIVATE_STATE_SCOPE,
                _private_state_key(event, "group_choice"),
            )
        except Exception:
            pass
        return True
    expires_at = max(item["expires_at"] for item in choices)
    payload = {
        "self_id": str(event.self_id),
        "user_id": int(event.user_id),
        "choices": [
            {
                "previous": str(item["previous"]),
                "eligible": [int(value) for value in item["eligible"]],
                "expires_at": float(item["expires_at"]),
            }
            for item in choices
        ],
    }
    try:
        _get_private_state_store().upsert_service_state_entry(
            _PRIVATE_STATE_SERVICE,
            _PRIVATE_STATE_SCOPE,
            _private_state_key(event, "group_choice"),
            payload,
        )
    except Exception:
        return False
    _group_choices[key] = (expires_at, tuple(dict(item) for item in choices))
    return True


def _clear_group_choice_entry(event):
    from src.support.authorization import scope
    _group_choices.pop(scope(event), None)


def _save_group_choice(event, previous, eligible):
    choices = [
        item for item in _load_group_choices(event)
        if item["previous"] != previous
    ]
    choices.append({
        "previous": str(previous).strip(),
        "eligible": tuple(int(value) for value in eligible),
        "expires_at": time() + 300,
    })
    return _persist_group_choices(event, choices)


def _remove_group_choice(event, previous):
    choices = [
        item for item in _load_group_choices(event)
        if item["previous"] != previous
    ]
    _persist_group_choices(event, choices)
    return choices


def _clear_group_choices(event):
    _persist_group_choices(event, [])


def _load_reminder_draft(event):
    try:
        row = _get_private_state_store().get_service_state_entry(
            _PRIVATE_STATE_SERVICE,
            _PRIVATE_STATE_SCOPE,
            _private_state_key(event, "reminder_draft"),
        )
    except Exception:
        return None
    if not isinstance(row, dict):
        return None
    if (
        str(row.get("self_id")) != str(event.self_id)
        or int(row.get("user_id") or 0) != int(event.user_id)
        or float(row.get("expires_at") or 0) <= time()
    ):
        _clear_reminder_draft(event)
        return None
    try:
        group_id = int(row.get("group_id") or 0)
    except (TypeError, ValueError):
        _clear_reminder_draft(event)
        return None
    content = str(row.get("content") or "").strip()
    if not group_id or not content:
        _clear_reminder_draft(event)
        return None
    return {"group_id": group_id, "content": content}


def _save_reminder_draft(event, group_id, content):
    payload = {
        "self_id": str(event.self_id),
        "user_id": int(event.user_id),
        "group_id": int(group_id),
        "content": str(content).strip(),
        "expires_at": time() + 300,
    }
    try:
        _get_private_state_store().upsert_service_state_entry(
            _PRIVATE_STATE_SERVICE,
            _PRIVATE_STATE_SCOPE,
            _private_state_key(event, "reminder_draft"),
            payload,
        )
    except Exception:
        return False
    return True


def _clear_reminder_draft(event):
    try:
        _get_private_state_store().delete_service_state_entry(
            _PRIVATE_STATE_SERVICE,
            _PRIVATE_STATE_SCOPE,
            _private_state_key(event, "reminder_draft"),
        )
    except Exception:
        pass


def _strip_private_text(value):
    text = str(value or "").strip()
    text = re.sub(r"^雪豹[，,！!。\s]*", "", text)
    text = re.sub(r"^(?:麻烦|请|帮我|帮忙|给我|替我|可以帮我|能帮我)\s*", "", text)
    return text.strip().strip("。")


async def _send_private(bot, event, message):
    try:
        await bot.send_private_msg(user_id=event.user_id, message=message)
    except TypeError:
        await bot.send_private_msg(user_id=event.user_id, message=str(message))
    return True


async def _verified_member(bot, group_id, user_id):
    try:
        info = await bot.get_group_member_info(
            group_id=int(group_id),
            user_id=int(user_id),
            no_cache=True,
        )
    except Exception:
        return None
    if not isinstance(info, dict):
        return None
    try:
        if int(info.get("user_id") or 0) != int(user_id):
            return None
    except (TypeError, ValueError):
        return None
    return dict(info)


async def _resolve_private_groups(bot, user_id, requested):
    if requested:
        ids = [int(requested[0])]
    else:
        rows = await bot.get_group_list()
        ids = []
        for row in rows or []:
            try:
                value = int(row.get("group_id") or 0)
            except (AttributeError, TypeError, ValueError):
                continue
            if value and value not in ids:
                ids.append(value)
    groups = {}
    for group_id in ids:
        member = await _verified_member(bot, group_id, user_id)
        if member is not None:
            groups[group_id] = member
    return groups


async def _build_private_scope(manager, bot, event, group_id, member, *, fallback_kind=Services.SignIn):
    base_group = None
    getter = getattr(manager, "get_group", None)
    if callable(getter):
        try:
            base_group = getter(group_id, self_id=event.self_id)
        except TypeError:
            base_group = getter(group_id)
    if base_group is None:
        service = await manager.get_service(group_id, fallback_kind, self_id=event.self_id)
        base_group = getattr(service, "group", None)
    if base_group is None:
        raise RuntimeError("无法定位目标群上下文")
    private_group = _PrivateGroup(base_group, bot, event.user_id)
    private_event = _PrivateEvent(event, group_id, member)
    private_manager = _PrivateManager(manager, private_group, group_id, event.self_id, private_event)
    return {
        "group_id": int(group_id),
        "group": private_group,
        "event": private_event,
        "manager": private_manager,
        "base_manager": manager,
        "bot": bot,
    }


async def _private_service_ready(scope, kind, action):
    service = await scope["manager"].get_service(
        scope["group_id"],
        kind,
        self_id=scope["event"].self_id,
    )
    if not getattr(service, "enabled", False):
        message = service.get_disabled_notice() if hasattr(service, "get_disabled_notice") else "目标群未启用该服务。"
        await scope["group"].send_msg(message)
        return None
    from .feature_catalog import feature_for_action, feature_enabled
    from .feature_hierarchy import command_enabled
    feature = feature_for_action(kind, action)
    if (
        not service.is_feature_enabled(action, default=True)
        or (
            feature is not None
            and (
                not feature_enabled(scope["group"], feature, scope["base_manager"])
                or not command_enabled(scope["group"], feature, action)
            )
        )
    ):
        await scope["group"].send_msg("目标群未启用该功能。")
        return None
    return service


def _private_context(scope, *, text="", request=None):
    event = scope["event"]
    return {
        "event": event,
        "bot": scope["bot"],
        "matcher": _StopOnce(None),
        "user_id": int(event.user_id),
        "self_id": int(event.self_id),
        "group_id": int(scope["group_id"]),
        "message": str(text or ""),
        "service_manager": scope["manager"],
        "message_id": int(getattr(event, "message_id", 0) or 0),
        "group_db": scope["group"].db,
        "_request": request,
        "_private_scope": True,
        "_verified_private_group_id": int(scope["group_id"]),
    }


async def _invoke_private_command(scope, intent):
    from .operations import invoke_command
    before = scope["group"].sent_count
    context = _private_context(
        scope,
        text=intent.get("source_text", ""),
        request=intent.get("request"),
    )
    result = await invoke_command(
        scope["manager"],
        intent["kind"],
        intent["action"],
        {"arg_text": intent.get("arg", "")},
        context,
    )
    if (
        scope["group"].sent_count == before
        and isinstance(result, dict)
        and not result.get("pending")
        and not result.get("delivered")
        and result.get("message")
    ):
        await scope["group"].send_msg(result["message"])
    return result


def _parse_private_time(value, *, previous=None):
    text = str(value or "").strip()
    match = re.fullmatch(
        r"(\d{4}-\d{2}-\d{2})[ T]+([01]?\d|2[0-3])[:：]([0-5]\d)",
        text,
    )
    if match:
        try:
            parsed = datetime.strptime(
                f"{match[1]} {int(match[2]):02d}:{match[3]}",
                "%Y-%m-%d %H:%M",
            )
        except ValueError:
            return None
        return {"time": parsed.strftime("%Y-%m-%d %H:%M"), "task_type": "once"}
    return reminder_time(text, previous=previous)


def _leading_reminder_time(body):
    text = str(body or "").strip()
    match = re.match(
        r"^(\d{4}-\d{2}-\d{2}[ T]+(?:[01]?\d|2[0-3])[:：][0-5]\d)(?:[，,：:\s]+(.+))?$",
        text,
    )
    if match and (when := _parse_private_time(match[1])):
        return when, (match[2] or "").strip()
    match = re.match(
        r"^((?:今天|明天|后天|明晚|明早|每天|每周[一二三四五六日天])?"
        r"(?:上午|下午|晚上|早上|中午)?"
        r"[零一二两三四五六七八九十\d]{1,3}(?:点|:|：)(?:半|\d{1,2}分?)?)"
        r"(?:[，,：:\s]+)?(.*)$",
        text,
    )
    if not match:
        return None
    when = _parse_private_time(match[1])
    if not when:
        return None
    return when, match[2].strip()


def _reminder_reference(value):
    return str(value or "").strip().strip("「」『』“”\"'：: ")


def _owned_tasks(service, user_id):
    tasks = []
    for task_id, task in (service._list_scheduler_tasks() or {}).items():
        if not isinstance(task, dict):
            continue
        if int(task.get("creator_user_id") or 0) != int(user_id):
            continue
        tasks.append((str(task.get("task_id") or task_id), dict(task)))
    return tasks


def _select_owned_task(tasks, reference):
    reference = _reminder_reference(reference)
    if not reference:
        if len(tasks) == 1:
            return tasks[0], "ok"
        return None, "missing" if not tasks else "ambiguous"
    if reference.isdigit() and 1 <= int(reference) <= len(tasks):
        return tasks[int(reference) - 1], "ok"
    direct = [item for item in tasks if item[0] == reference]
    if len(direct) == 1:
        return direct[0], "ok"
    exact = [
        item for item in tasks
        if str(item[1].get("task_name") or "").strip() == reference
        or str(item[1].get("description") or "").split(":", 1)[0].strip() == reference
    ]
    if len(exact) == 1:
        return exact[0], "ok"
    partial = [
        item for item in tasks
        if reference in str(item[1].get("task_name") or "")
        or reference in str(item[1].get("description") or "")
    ]
    if len(partial) == 1:
        return partial[0], "ok"
    return None, "ambiguous" if partial or exact else "missing"


def _format_owned_tasks(tasks):
    return "\n".join(
        f"{index}. {task_id} · {task.get('description') or task.get('task_name')} · {task.get('schedule')}"
        for index, (task_id, task) in enumerate(tasks, 1)
    )


def _parse_private_reminder(text):
    value = str(text or "").strip()
    match = re.fullmatch(
        r"(?:取消|删除|删掉|移除)(?:掉)?(?:我的)?(?:定时)?提醒(?:任务)?(?:[：:\s]+(.+))?",
        value,
    )
    if match:
        return {"mode": "reminder_delete", "ref": _reminder_reference(match[1] or "")}
    content_match = re.fullmatch(
        r"(?:(?:修改|更改)(?:一下)?(?:我的)?提醒[：:\s]+(.+?)|把(?:我的)?提醒[：:\s]*(.+?))"
        r"(?:的)?内容(?:改到|改成|改为|设为|设置为)?[：:\s]*(.+)",
        value,
    )
    if content_match:
        reference = content_match[1] or content_match[2]
        return {
            "mode": "reminder_modify",
            "ref": _reminder_reference(reference),
            "content": content_match[3].strip(),
        }
    time_match = re.fullmatch(
        r"(?:(?:修改|更改|调整)(?:一下)?(?:我的)?提醒[：:\s]+(.+?)|"
        r"把(?:我的)?提醒[：:\s]*(.+?)|把(.+?)(?:的)?提醒)"
        r"(?:的)?(?:时间)?(?:改到|改成|改为|调整到|调整为)[：:\s]*(.+)",
        value,
    )
    if time_match:
        reference = time_match[1] or time_match[2] or time_match[3]
        return {
            "mode": "reminder_modify",
            "ref": _reminder_reference(reference),
            "time_text": time_match[4].strip(),
        }
    create_text = None
    match = re.fullmatch(
        r"(?:设置|创建|添加|新增)(?:一个|一条)?(?:定时)?提醒[：:\s]*(.+)",
        value,
    )
    if match:
        create_text = match[1].strip()
    if value.startswith("提醒我"):
        create_text = value[len("提醒我"):].strip(" ，,：:")
    elif "提醒我" in value and create_text is None:
        head, _, tail = value.partition("提醒我")
        when = _parse_private_time(head)
        if when:
            content = tail.strip(" ，,：:")
            if not content:
                return {"mode": "reminder_need_content"}
            return {"mode": "reminder_create", "content": content, "when": when}
    if create_text is None:
        return None
    if not create_text:
        return {"mode": "reminder_need_content"}
    leading = _leading_reminder_time(create_text)
    if leading:
        when, content = leading
        if not content:
            return {"mode": "reminder_need_content"}
        return {"mode": "reminder_create", "content": content, "when": when}
    return {"mode": "reminder_draft", "content": create_text}


def _find_service_commands(manager, name):
    getter = getattr(manager, "get_service_commands", None)
    classes = getattr(manager, "_service_classes", None)
    if not callable(getter) or not isinstance(classes, dict):
        return []
    matches = []
    seen = set()
    for kind, cls in classes.items():
        try:
            commands = getter(kind)
        except Exception:
            continue
        for command in commands:
            method = getattr(cls, command.handler_name, None)
            meta = getattr(method, "__service_action__", {}) or {}
            aliases = {str(item) for item in meta.get("aliases") or ()}
            if name != command.cmd and name not in aliases:
                continue
            marker = (kind, command.handler_name)
            if marker in seen:
                continue
            seen.add(marker)
            matches.append((kind, command))
    return matches


def _unsupported_intent(command, *, known=False):
    from .operations import ADMIN, PUBLIC, category
    if command in PUBLIC or command in ADMIN or category(command) in {6, 7}:
        if category(command) == 7 and command not in PUBLIC and command not in ADMIN:
            return {
                "mode": "reject",
                "message": "该操作仅可通过原专用入口办理，私聊不会执行。",
            }
        return {
            "mode": "reject",
            "message": "这项群公共操作请在目标群内办理，私聊不会代为修改群设置或公共数据。",
        }
    return {
        "mode": "reject",
        "message": "该功能暂未在私聊开放，请在目标群使用。",
    }


def _mapped_intent(target, arg="", request=None, source_text=""):
    if target[0] == "mode":
        return {
            "mode": target[1],
            "arg": arg,
            "request": request,
            "source_text": source_text,
        }
    return {
        "mode": "command",
        "kind": target[1],
        "action": target[2],
        "arg": arg,
        "request": request,
        "source_text": source_text,
    }


def _classify_private_intent(manager, value):
    original = str(value or "").strip()
    clean = _strip_private_text(original)
    if not clean:
        return None
    reminder = _parse_private_reminder(clean)
    if reminder is not None:
        reminder["source_text"] = clean
        return reminder
    if clean in _PRIVATE_ALIASES:
        return _mapped_intent(_PRIVATE_ALIASES[clean], source_text=clean)
    explicit = clean.startswith(("/", "／", "*"))
    command_text = clean.lstrip("/／*").strip() if explicit else clean
    if not command_text:
        return None
    head, _, tail = command_text.partition(" ")
    head = head.strip()
    tail = tail.strip()
    if head in _PRIVATE_COMMAND_TARGETS:
        return _mapped_intent(
            _PRIVATE_COMMAND_TARGETS[head],
            tail,
            source_text=clean,
        )
    if explicit:
        matches = _find_service_commands(manager, head)
        if len(matches) == 1:
            kind, command = matches[0]
            return _unsupported_intent(command.cmd, known=True)
        if len(matches) > 1:
            return {
                "mode": "reject",
                "message": "该指令存在多个业务入口，请在目标群内明确使用。",
            }
    from .natural_commands import interpret
    request = interpret(clean, addressed=True)
    if request:
        target = _PRIVATE_COMMAND_TARGETS.get(request.command)
        if target:
            return _mapped_intent(
                target,
                request.argument,
                request=request,
                source_text=clean,
            )
        return _unsupported_intent(request.command)
    if not explicit:
        matches = _find_service_commands(manager, head)
        if len(matches) == 1:
            return _unsupported_intent(matches[0][1].cmd, known=True)
    return None


async def _reminder_tool(scope, name, arguments, source_text):
    from src.support.core import service_bridge, tool_registry
    if tool_registry.get_tool(name) is None:
        service_bridge.init_service_tools()
    if tool_registry.get_tool(name) is None:
        await scope["group"].send_msg("提醒工具暂不可用，未提交。")
        return None
    before = scope["group"].sent_count
    result = await tool_registry.execute_tool(
        name,
        arguments,
        _private_context(scope, text=source_text),
    )
    if (
        isinstance(result, dict)
        and scope["group"].sent_count == before
        and not result.get("pending")
        and not result.get("delivered")
        and result.get("message")
        and result.get("success") is False
    ):
        await scope["group"].send_msg(result["message"])
    return result


async def _private_reminder_create(scope, content, when):
    service = await scope["manager"].get_service(
        scope["group_id"],
        Services.Schedule,
        self_id=scope["event"].self_id,
    )
    if not getattr(service, "enabled", False):
        await scope["group"].send_msg(getattr(service, "get_disabled_notice", lambda: "目标群未启用定时服务。")())
        return
    task_type = str(when.get("task_type") or "once")
    schedule = str(when.get("time") or "")
    if not service._validate_schedule(task_type, schedule):
        await scope["group"].send_msg("提醒时间格式无效，未提交。")
        return
    valid, reason = service._validate_future_once_schedule(task_type, schedule)
    if not valid:
        await scope["group"].send_msg(reason or "提醒时间必须晚于当前时间。")
        return
    await _reminder_tool(
        scope,
        "create_reminder",
        {
            "message": str(content).strip(),
            "time": schedule,
            "task_type": task_type,
        },
        f"提醒我{content}",
    )


async def _private_reminder_list(scope):
    service = await _private_service_ready(scope, Services.Schedule, "list_scheduled_tasks")
    if service is None:
        return
    tasks = _owned_tasks(service, scope["event"].user_id)
    if not tasks:
        await scope["group"].send_msg("目标群没有你的提醒。")
        return
    await scope["group"].send_msg(
        f"群 {scope['group_id']} · 你的提醒\n{_format_owned_tasks(tasks)}"
    )


async def _private_reminder_delete(scope, reference):
    service = await scope["manager"].get_service(
        scope["group_id"],
        Services.Schedule,
        self_id=scope["event"].self_id,
    )
    if not getattr(service, "enabled", False):
        await scope["group"].send_msg("目标群未启用定时服务。")
        return
    tasks = _owned_tasks(service, scope["event"].user_id)
    selected, reason = _select_owned_task(tasks, reference)
    if selected is None:
        message = (
            "目标群没有你的提醒。"
            if reason == "missing"
            else f"请指定要取消的提醒编号或完整名称：\n{_format_owned_tasks(tasks)}"
        )
        await scope["group"].send_msg(message)
        return
    task_id, _task = selected
    await _reminder_tool(
        scope,
        "manage_reminder",
        {"task_id": task_id, "operation": "delete"},
        f"取消提醒 {task_id}",
    )


async def _private_reminder_modify(scope, reminder):
    service = await scope["manager"].get_service(
        scope["group_id"],
        Services.Schedule,
        self_id=scope["event"].self_id,
    )
    if not getattr(service, "enabled", False):
        await scope["group"].send_msg("目标群未启用定时服务。")
        return
    tasks = _owned_tasks(service, scope["event"].user_id)
    selected, reason = _select_owned_task(tasks, reminder.get("ref"))
    if selected is None:
        message = (
            "目标群没有找到可修改的本人提醒。"
            if reason == "missing"
            else f"有多条提醒符合条件，请指定编号或完整名称：\n{_format_owned_tasks(tasks)}"
        )
        await scope["group"].send_msg(message)
        return
    task_id, task = selected
    arguments = {"task_id": task_id, "operation": "edit"}
    if reminder.get("content"):
        arguments["content"] = str(reminder["content"]).strip()
    else:
        previous = {
            "time": str(task.get("schedule") or ""),
            "task_type": str(task.get("task_type") or "once"),
        }
        when = _parse_private_time(reminder.get("time_text"), previous=previous)
        if not when:
            await scope["group"].send_msg("没听懂新的提醒时间，未提交修改。")
            return
        if not service._validate_schedule(when["task_type"], when["time"]):
            await scope["group"].send_msg("提醒时间格式无效，未提交。")
            return
        valid, error = service._validate_future_once_schedule(when["task_type"], when["time"])
        if not valid:
            await scope["group"].send_msg(error or "一次性提醒必须设置为未来时间。")
            return
        arguments["time"] = when["time"]
        arguments["task_type"] = when["task_type"]
    await _reminder_tool(scope, "manage_reminder", arguments, f"修改提醒 {task_id}")


def _farm_step(action, argument):
    from .farm import Step
    if action == "register_farm":
        return Step("register"), None
    if action == "harvest":
        return Step("harvest"), None
    if action == "eradicate":
        return Step("eradicate"), None
    if action == "reclaim":
        return Step("reclaim"), None
    raw = str(argument or "").strip()
    try:
        import shlex
        parts = shlex.split(raw)
    except ValueError:
        return None, "参数有误，未执行。请发送「/农场帮助」查看用法。"
    if action == "upgrade":
        if len(parts) != 1 or not parts[0].isdigit() or int(parts[0]) <= 0:
            return None, "请提供有效的地块编号，例如「土地升级 2」。"
        return Step("upgrade", slot=int(parts[0])), None
    if action == "buy_seed":
        if len(parts) != 2 or not parts[1].isdigit() or int(parts[1]) <= 0:
            return None, "购买种子需要作物名称和正整数数量，例如「购买种子 牧草 3」。"
        return Step("buy", parts[0], int(parts[1])), None
    if action == "sow":
        if not 1 <= len(parts) <= 2 or (len(parts) == 2 and (not parts[1].isdigit() or int(parts[1]) <= 0)):
            return None, "播种需要作物名称和可选正整数数量，例如「播种 牧草 2」。"
        return Step("sow", parts[0], int(parts[1]) if len(parts) == 2 else None), None
    if action == "sell":
        if not 1 <= len(parts) <= 2 or (len(parts) == 2 and (not parts[1].isdigit() or int(parts[1]) <= 0)):
            return None, "出售需要作物名称和可选正整数数量，例如「出售作物 牧草 2」。"
        return Step("sell", parts[0], int(parts[1]) if len(parts) == 2 else None), None
    return None, "未识别的农场操作。"


async def _offer_farm(scope, service, step):
    from .farm import (
        ERRORS,
        _Session,
        _key,
        _locks,
        preview,
    )
    event = scope["event"]
    lock = _locks.setdefault(_key(event), asyncio.Lock())
    async with lock:
        try:
            engine, who = await service._engine(event)
            now = engine.clock()
            plan = await preview(engine, who, service._display_name(event), [step], now)
        except ValueError as exc:
            if getattr(exc.__cause__ or exc, "code", "") == "not_registered":
                if step.action == "register":
                    return await scope["group"].send_msg(ERRORS.get("not_registered", "农场尚未开通。"))
                return await _offer_farm(scope, service, farm_register_step())
            return await scope["group"].send_msg(f"未执行。{exc}可以调整后再试。")
    handler = {
        "register": "register_farm", "buy": "buy_seed", "sow": "sow", "harvest": "harvest",
        "eradicate": "eradicate", "sell": "sell", "reclaim": "reclaim", "upgrade": "upgrade",
    }.get(step.action, step.action)
    if not service._allowed(handler):
        return await scope["group"].send_msg("目标群已关闭这项农场操作，未执行。")
    summary = plan.summary()
    if step.action == "register":
        receipt = plan.receipts[0].data if plan.receipts else {}
        preview_text = (
            f"群 {scope['group_id']} · 开通农场\n"
            f"免费开通可得 {receipt.get('plot_count', '若干')} 块地和 {receipt.get('account', {}).get('point', '若干')} 农场币。"
        )
        subject = "开通农场"
    else:
        preview_text = f"群 {scope['group_id']} · 农场操作（尚未执行）\n{summary}"
        subject = "农场方案"

    async def execute():
        from src.vendors.nonebot_plugin_farm._vendor.farm_core import FarmService as Engine
        if not service._allowed(handler):
            return {"success": False, "message": "操作已关闭，未执行。"}
        async with lock:
            try:
                engine_now, who_now = await service._engine(event)
                current_now = engine_now.clock()
                checked = await preview(
                    engine_now,
                    who_now,
                    service._display_name(event),
                    [step],
                    current_now,
                )
            except ValueError as exc:
                return {"success": False, "message": f"方案未执行。{exc}"}
            if checked != plan:
                return {"success": False, "message": "农场状态已变化，原方案未执行。请重新安排。"}
            session = _Session(
                display=service._display_name(event),
                request_id=int(getattr(event, "message_id", 0) or 0),
            )
            before = scope["group"].sent_count
            frozen = Engine(engine_now.store, engine_now.catalogue, lambda: current_now)
            result = await service._execute(event, frozen, who_now, checked.steps, session, checked)
            result = dict(result or {"success": True, "message": "农场操作已完成。"})
            result["delivered"] = scope["group"].sent_count > before
            return result

    return await __import__("src.support.authorization", fromlist=["offer"]).offer(
        scope["group"],
        event,
        subject,
        preview_text,
        execute,
    )


def farm_register_step():
    from .farm import Step
    return Step("register")


async def _handle_farm_write(scope, intent):
    action = intent["action"]
    argument = intent.get("arg", "")
    if action == "reclaim" and str(argument).strip() == "条件":
        return await _invoke_private_command(scope, {**intent, "arg": "条件"})
    if action == "upgrade" and re.fullmatch(r"\d+\s+条件", str(argument).strip()):
        return await _invoke_private_command(scope, intent)
    step, error = _farm_step(action, argument)
    if error or step is None:
        await scope["group"].send_msg(error or "参数有误，未执行。")
        return {"success": False, "message": error or "参数有误。"}
    service = await _private_service_ready(scope, Services.Farm, action)
    if service is None:
        return {"success": False, "message": "目标群未启用该功能。"}
    return await _offer_farm(scope, service, step)


async def _handle_farm_query(scope, intent):
    action = intent["action"]
    service = await _private_service_ready(scope, Services.Farm, action)
    if service is None:
        return
    try:
        engine, who = await service._engine(scope["event"])
        await engine.snapshot(who)
    except ValueError as exc:
        if getattr(exc.__cause__ or exc, "code", "") == "not_registered":
            await _offer_farm(scope, service, farm_register_step())
            return
        await scope["group"].send_msg("暂时无法核实农场状态，请稍后再试。")
        return
    argument = intent.get("arg", "")
    if action == "farm_details" and not str(argument).strip():
        argument = "1"
    return await _invoke_private_command(scope, {**intent, "arg": argument})


async def _private_activity_list(scope):
    service = await _private_service_ready(scope, Services.Activity, "get_activity")
    if service is None:
        return
    if hasattr(service, "refresh_activities"):
        await service.refresh_activities()
    activity_id = scope["group"].db.get_activities_by_uid(scope["event"].user_id)
    activity = service.activities.get(activity_id) if activity_id else None
    if activity is None:
        await scope["group"].send_msg("目标群里你没有正在参加的活动。")
        return
    start = activity.start_time.strftime("%Y-%m-%d %H:%M") if activity.start_time else "未知"
    end = activity.end_time.strftime("%Y-%m-%d %H:%M") if activity.end_time else "未知"
    await scope["group"].send_msg(
        f"群 {scope['group_id']} · 我的活动\n"
        f"{activity.activity_id}. {activity.activity_name}\n"
        f"状态：{activity.status}\n"
        f"时间：{start} ~ {end}\n"
        f"要求：{activity.requirement}\n"
        f"内容：{activity.content}\n"
        f"奖励：{activity.reward}"
    )


async def _private_activity_exit(scope):
    service = await _private_service_ready(scope, Services.Activity, "get_activity")
    if service is None:
        return
    if hasattr(service, "refresh_activities"):
        await service.refresh_activities()
    activity_id = scope["group"].db.get_activities_by_uid(scope["event"].user_id)
    activity = service.activities.get(activity_id) if activity_id else None
    if activity is None:
        await scope["group"].send_msg("目标群里你没有正在参加的活动。")
        return
    if int(activity.creator_id or 0) == int(scope["event"].user_id):
        await scope["group"].send_msg("活动发起者解散活动属于群公共操作，请在目标群内办理。")
        return
    participants = tuple(activity.participants)
    if int(scope["event"].user_id) not in participants:
        await scope["group"].send_msg("你当前不在该活动的参与名单中。")
        return
    preview = (
        f"群 {scope['group_id']} · {activity.activity_name} · "
        f"退出后参与人数 {len(participants)} → {len(participants) - 1}"
    )

    async def execute():
        latest = type(activity)(scope["group"], activity.activity_id)
        members = tuple(latest.participants)
        if (
            int(latest.creator_id or 0) == int(scope["event"].user_id)
            or int(scope["event"].user_id) not in members
        ):
            return {"success": False, "message": "活动状态已变化，未退出。"}
        if not latest.remove_participant(scope["event"].user_id):
            return {"success": False, "message": "未能核实退出结果，请先查询活动状态。"}
        sent = await scope["group"].send_msg(
            f"已退出群 {scope['group_id']} 的活动「{latest.activity_name}」，"
            f"当前参与人数：{len(latest.participants)}。"
        )
        return {"success": True, "delivered": sent is not None, "message": "已退出活动。"}

    await __import__("src.support.authorization", fromlist=["offer"]).offer(
        scope["group"],
        scope["event"],
        "退出活动",
        preview,
        execute,
    )


async def _private_achievement_show(scope):
    from .personal_center import render_achievement_center
    name = (
        scope["event"].sender.card
        or scope["event"].sender.nickname
        or str(scope["event"].user_id)
    )
    image = await asyncio.to_thread(
        render_achievement_center,
        user_id=scope["event"].user_id,
        display_name=name,
    )
    receipt = await scope["group"].send_msg(MessageSegment.image(image))
    remember_achievements(scope["event"], [], receipt)


async def _private_personal_center(scope, *, sign_in=False):
    action = "sign_in" if sign_in else "show_personal_center"
    service = await _private_service_ready(scope, Services.SignIn, action)
    if service is None:
        return
    uid = int(scope["event"].user_id)
    receipt = None
    if sign_in:
        from .sign_in import SignInUseCase
        now = datetime.now(BOT_TIMEZONE)
        if not scope["group"].db.has_sign_in(user_id=uid, sign_date=now.date().isoformat()):
            receipt = SignInUseCase().execute(
                db=scope["group"].db,
                group_id=scope["group_id"],
                user_id=uid,
                now=now,
            )
    from .personal_center import collect_personal_center_data, render_personal_center
    name = (
        scope["event"].sender.card
        or scope["event"].sender.nickname
        or str(uid)
    )
    data = await asyncio.to_thread(
        collect_personal_center_data,
        group=scope["group"],
        user_id=uid,
        display_name=name,
        sign_in_result=receipt,
    )
    image = await asyncio.to_thread(render_personal_center, data)
    await scope["group"].send_msg(MessageSegment.image(image))


async def _private_affinity(scope):
    service = await _private_service_ready(scope, Services.SignIn, "show_affinity")
    if service is None:
        return
    from src.support.affinity import affinity_level, format_affinity_value
    score = scope["group"].db.get_affinity_score(user_id=scope["event"].user_id)
    await scope["group"].send_msg(
        f"群 {scope['group_id']} · 好感度：{format_affinity_value(score)}\n"
        f"当前签到倍率 {affinity_level(score).sign_in_percent}%。"
    )


async def _dispatch_private_intent(scope, intent):
    mode = intent.get("mode")
    if mode == "reject":
        await scope["group"].send_msg(intent.get("message") or "该操作不能在私聊办理。")
        return True
    if mode == "reminder_create":
        await _private_reminder_create(scope, intent["content"], intent["when"])
        return True
    if mode == "reminder_draft":
        if not _save_reminder_draft(scope["event"], scope["group_id"], intent["content"]):
            await scope["group"].send_msg("暂时无法保存提醒草稿，请把提醒时间写在同一条消息里。")
            return True
        await scope["group"].send_msg("什么时候提醒你？")
        return True
    if mode == "reminder_need_content":
        await scope["group"].send_msg("要提醒你什么？")
        return True
    if mode == "reminder_delete":
        await _private_reminder_delete(scope, intent.get("ref", ""))
        return True
    if mode == "reminder_modify":
        await _private_reminder_modify(scope, intent)
        return True
    if mode == "reminder_list":
        await _private_reminder_list(scope)
        return True
    if mode == "achievement_show":
        await _private_achievement_show(scope)
        return True
    if mode == "activity_exit":
        await _private_activity_exit(scope)
        return True
    if mode != "command":
        return False
    kind = intent["kind"]
    action = intent["action"]
    if kind == Services.SignIn and action == "sign_in":
        await _private_personal_center(scope, sign_in=True)
        return True
    if kind == Services.SignIn and action == "show_personal_center":
        await _private_personal_center(scope, sign_in=False)
        return True
    if kind == Services.SignIn and action == "show_affinity":
        await _private_affinity(scope)
        return True
    if kind == Services.Schedule:
        await _private_reminder_list(scope)
        return True
    if kind == Services.Farm:
        if action in _FARM_QUERY_ACTIONS:
            await _handle_farm_query(scope, intent)
        else:
            await _handle_farm_write(scope, intent)
        return True
    if kind == Services.Activity and action == "get_activity":
        await _private_activity_list(scope)
        return True
    if kind == Services.Title and action == "show_achievements":
        await _private_achievement_show(scope)
        return True
    await _invoke_private_command(scope, intent)
    return True


async def _continue_private_text(manager, bot, event, group_id, member, text, *, intent=None):
    intent = intent if intent is not None else _classify_private_intent(manager, text)
    if intent is None:
        return False
    scope = await _build_private_scope(manager, bot, event, group_id, member)
    return await _dispatch_private_intent(scope, intent)


async def private_request(manager, bot, event, *, submission=None):
    raw = str((submission.raw if submission is not None else event.get_message().extract_plain_text()) or "").strip()
    if not raw:
        return False
    requested_raw = _GROUP.findall(raw)
    requested = []
    for value in requested_raw:
        try:
            group_id = int(value)
        except (TypeError, ValueError):
            continue
        if group_id not in requested:
            requested.append(group_id)
    clean = _GROUP.sub("", raw).strip()
    normalized = _strip_private_text(clean)

    choices = _load_group_choices(event)
    if choices:
        if not requested and normalized in _SELECTION_CANCEL:
            _clear_group_choices(event)
            return await _send_private(bot, event, "已取消选群。")
        selection_group = None
        if len(requested) == 1 and not clean:
            selection_group = requested[0]
        elif not requested and re.fullmatch(r"\d{5,12}", clean.strip()):
            selection_group = int(clean.strip())
        if selection_group is not None:
            matches = [item for item in choices if selection_group in item["eligible"]]
            if not matches:
                allowed = sorted({gid for item in choices for gid in item["eligible"]})
                await _send_private(
                    bot,
                    event,
                    "该群不在待核实候选内，请回复 " + "、".join(map(str, allowed)) + "，或回复取消。",
                )
                return True
            if len(matches) > 1:
                await _send_private(
                    bot,
                    event,
                    f"群 {selection_group} 同时有多个待续请求，请带上完整请求重新发送。",
                )
                return True
            entry = matches[0]
            member = await _verified_member(bot, selection_group, event.user_id)
            _remove_group_choice(event, entry["previous"])
            if member is None:
                await _send_private(bot, event, "无法核实你在目标群的成员资格，未执行。")
                return True
            handled = await _continue_private_text(
                manager,
                bot,
                event,
                selection_group,
                member,
                entry["previous"],
            )
            if not handled:
                await _send_private(bot, event, "之前的待续请求已无法识别，未执行。")
            return True

    draft = _load_reminder_draft(event)
    if draft:
        if not requested and normalized in _REMINDER_CANCEL:
            _clear_reminder_draft(event)
            return await _send_private(bot, event, "已取消未完成的提醒。")
        time_text = re.sub(
            r"^(?:改到|改成|改为|那就|就)\s*",
            "",
            normalized,
        )
        when = _parse_private_time(time_text)
        if when:
            if requested and requested[0] != draft["group_id"]:
                await _send_private(
                    bot,
                    event,
                    f"当前提醒草稿绑定群 {draft['group_id']}，请直接补时间或带该群号重申。",
                )
                return True
            member = await _verified_member(bot, draft["group_id"], event.user_id)
            if member is None:
                _clear_reminder_draft(event)
                await _send_private(bot, event, "无法核实你在目标群的成员资格，未执行。")
                return True
            _clear_reminder_draft(event)
            scope = await _build_private_scope(
                manager,
                bot,
                event,
                draft["group_id"],
                member,
                fallback_kind=Services.Schedule,
            )
            await _private_reminder_create(scope, draft["content"], when)
            return True

    if len(requested) > 1:
        return await _send_private(bot, event, "请指定一个目标群。")

    if len(requested) == 1:
        group_id = requested[0]
        intent = _classify_private_intent(manager, clean)
        if intent is None:
            return False
        if intent.get("mode") == "reject":
            return await _send_private(bot, event, intent["message"])
        member = await _verified_member(bot, group_id, event.user_id)
        if member is None:
            return await _send_private(bot, event, "无法核实你在目标群的成员资格。")
        scope = await _build_private_scope(manager, bot, event, group_id, member)
        return await _dispatch_private_intent(scope, intent)

    intent = _classify_private_intent(manager, clean)
    if intent is None:
        return False
    if intent.get("mode") == "reject":
        return await _send_private(bot, event, intent["message"])
    try:
        groups = await _resolve_private_groups(bot, event.user_id, [])
    except Exception:
        return await _send_private(bot, event, "无法核实群列表，请稍后再试。")
    if not groups:
        return await _send_private(bot, event, "无法核实你在目标群的成员资格。")
    if len(groups) > 1:
        eligible = tuple(sorted(groups))
        if not _save_group_choice(event, clean, eligible):
            return await _send_private(
                bot,
                event,
                "暂时无法保存选群状态，请指定群号（在请求中直接写明一个目标群号）。",
            )
        return await _send_private(
            bot,
            event,
            "请指定群号，可直接回复 " + "、".join(map(str, eligible)) + "，或回复取消。",
        )
    group_id, member = next(iter(groups.items()))
    scope = await _build_private_scope(manager, bot, event, group_id, member)
    return await _dispatch_private_intent(scope, intent)


_drafts = {}
_recent = {}
_achievements = {}


def _draft_entry_key(event):
    from src.support.authorization import scope
    return ":".join(map(str, scope(event)))


def _remember_draft(event, content, db):
    from src.support.authorization import scope
    key = scope(event)
    _drafts[key] = (monotonic() + 300, content)
    if db is not None and hasattr(db, "upsert_service_state_entry"):
        db.upsert_service_state_entry("local_interactions", "draft", _draft_entry_key(event), {
            "self_id": str(event.self_id),
            "group_id": int(getattr(event, "group_id", 0) or 0),
            "user_id": int(event.user_id),
            "content": content,
            "expires_at": time() + 300,
            "request_message_id": int(getattr(event, "message_id", 0) or 0),
        })


def _clear_draft(event, db):
    from src.support.authorization import scope
    _drafts.pop(scope(event), None)
    if db is not None and hasattr(db, "delete_service_state_entry"):
        db.delete_service_state_entry("local_interactions", "draft", _draft_entry_key(event))


def _load_draft(event, db):
    from src.support.authorization import scope
    key = scope(event)
    content = _current(_drafts, key)
    if content is not None or db is None or not hasattr(db, "get_service_state_entry"):
        return content
    row = db.get_service_state_entry("local_interactions", "draft", _draft_entry_key(event))
    if not isinstance(row, dict):
        return None
    try:
        if (
            str(row.get("self_id")) != str(event.self_id)
            or int(row.get("group_id") or 0) != int(getattr(event, "group_id", 0) or 0)
            or int(row.get("user_id") or 0) != int(event.user_id)
        ):
            _clear_draft(event, db)
            return None
        remaining = float(row.get("expires_at") or 0) - time()
        content = str(row.get("content") or "")
        if remaining <= 0 or not content:
            _clear_draft(event, db)
            return None
    except (TypeError, ValueError):
        _clear_draft(event, db)
        return None
    _drafts[key] = (monotonic() + remaining, content)
    return content


def peek_draft(db, *, self_id, group_id, user_id, limit=1):
    """只读列出当前成员仍有效的提醒待补充草稿，不恢复执行闭包。"""
    if not hasattr(db, "list_service_state_entries"):
        return []
    expected = f"{self_id}:{int(group_id or 0)}:{int(user_id or 0)}"
    now = time()
    result = []
    try:
        rows = db.list_service_state_entries("local_interactions", "draft")
    except Exception:
        return []
    for row in rows:
        if str(row.get("entry_key") or "") != expected:
            continue
        value = row.get("value") if isinstance(row, dict) else None
        if not isinstance(value, dict):
            continue
        try:
            if (
                str(value.get("self_id")) != str(self_id)
                or int(value.get("group_id") or 0) != int(group_id or 0)
                or int(value.get("user_id") or 0) != int(user_id or 0)
            ):
                continue
        except (TypeError, ValueError):
            continue
        content = str(value.get("content") or "").strip()
        try:
            remaining = float(value.get("expires_at") or 0) - now
        except (TypeError, ValueError):
            continue
        if not content or remaining <= 0:
            continue
        result.append({
            "kind": "reminder_draft",
            "subject": "提醒待补充",
            "preview": f"提醒内容「{content[:180]}」，等待本人补充提醒时间，尚未创建任务。",
            "expires_in": int(remaining),
            "request_message_id": int(value.get("request_message_id") or 0),
        })
        if len(result) >= max(1, int(limit or 1)):
            break
    return result


def remember_achievements(event, choices, receipt):
    from src.support.authorization import scope
    key = scope(event)
    if choices:
        mid = receipt.get("message_id") if isinstance(receipt, dict) else None
        _achievements[key] = (monotonic()+300, (tuple(choices), mid))
    else:
        _achievements.pop(key, None)



_HOUR = r"([零一二两三四五六七八九十\d]{1,3})(?:点|:|：)(半|\d{1,2}分?)?"
_TIME = re.compile(r"(今天|明天|后天|明晚|明早|每天|每周[一二三四五六日天])?(上午|下午|晚上|早上|中午)?" + _HOUR)


def reminder_time(text, *, previous=None, now=None):
    parsed = _TIME.fullmatch(text.strip())
    if not parsed:
        return None
    now = now or datetime.now(BOT_TIMEZONE)
    day, period, number, minutes = parsed.groups()
    if not day and not previous:
        return None
    digits = "零一二三四五六七八九"
    number = number.replace("两", "二")
    if number.isdigit():
        hour = int(number)
    elif "十" in number:
        left, _, right = number.partition("十")
        if len(left) > 1 or len(right) > 1 or "十" in right or any(x not in digits for x in left + right):
            return None
        hour = (digits.index(left) if left else 1)*10 + (digits.index(right) if right else 0)
    elif len(number) == 1:
        hour = digits.index(number)
    else:
        return None
    minute = 30 if minutes == "半" else int((minutes or "0").rstrip("分"))
    if previous and not period and not day:
        if int(previous["time"].split()[-1].split(":")[0]) >= 12:
            period = "下午"
    if (period in {"晚上", "下午", "中午"} or day == "明晚") and hour < 12:
        hour += 12
    if not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    value = f"{hour:02}:{minute:02}"
    if not day:
        prefix = previous["time"].rpartition(" ")[0]
        return dict(time=(prefix + " " + value).strip(), task_type=previous["task_type"])
    if day == "每天":
        return dict(time=value, task_type="daily")
    if day.startswith("每周"):
        weekday = "一二三四五六日".index(day[-1].replace("天", "日"))
        return dict(time=f"{weekday} {value}", task_type="weekly")
    date = now.date() + timedelta(days={"今天": 0, "后天": 2}.get(day, 1))
    return dict(time=f"{date} {value}", task_type="once")


def _recent_task_payload(event, task_id, expires_at):
    return {
        "self_id": str(getattr(event, "self_id", "")),
        "group_id": int(getattr(event, "group_id", 0) or 0),
        "user_id": int(getattr(event, "user_id", 0) or 0),
        "task_id": str(task_id),
        "expires_at": float(expires_at),
    }


def remember_task(event, task_id, db=None):
    from src.support.authorization import scope
    expires_at = time() + 300
    _recent[scope(event)] = (monotonic() + 300, task_id)
    if db is not None and hasattr(db, "upsert_service_state_entry"):
        try:
            db.upsert_service_state_entry(
                "local_interactions",
                "recent_task",
                _draft_entry_key(event),
                _recent_task_payload(event, task_id, expires_at),
            )
        except Exception:
            pass


def forget_task(event, db=None):
    from src.support.authorization import scope
    _recent.pop(scope(event), None)
    if db is not None and hasattr(db, "delete_service_state_entry"):
        try:
            db.delete_service_state_entry(
                "local_interactions",
                "recent_task",
                _draft_entry_key(event),
            )
        except Exception:
            pass


def _current(table, key):
    row = table.get(key)
    if row and row[0] > monotonic():
        return row[1]
    table.pop(key, None)
    return None


def _current_recent_task(event, db):
    from src.support.authorization import scope
    key = scope(event)
    task_id = _current(_recent, key)
    if task_id or db is None or not hasattr(db, "get_service_state_entry"):
        return task_id
    try:
        row = db.get_service_state_entry(
            "local_interactions",
            "recent_task",
            _draft_entry_key(event),
        )
    except Exception:
        return None
    if not isinstance(row, dict):
        return None
    if (
        str(row.get("self_id")) != str(getattr(event, "self_id", ""))
        or int(row.get("group_id") or 0) != int(getattr(event, "group_id", 0) or 0)
        or int(row.get("user_id") or 0) != int(getattr(event, "user_id", 0) or 0)
    ):
        return None
    expires_at = float(row.get("expires_at") or 0)
    task_id = str(row.get("task_id") or "")
    if not task_id or expires_at <= time():
        if hasattr(db, "delete_service_state_entry"):
            try:
                db.delete_service_state_entry(
                    "local_interactions",
                    "recent_task",
                    _draft_entry_key(event),
                )
            except Exception:
                pass
        return None
    _recent[key] = (monotonic() + max(1, int(expires_at - time())), task_id)
    return task_id


async def reminder_turn(manager, bot, event, matcher, stop_guard, text, group):
    from src.support.authorization import candidates, scope
    from src.support.core import tool_registry
    key = scope(event)
    db = getattr(group, "db", None)
    pending = candidates(event)
    if text.startswith(("改", "换成", "只画")):
        if len(pending) > 1:
            stop_guard.stop_propagation()
            await group.send_msg("请引用要修改的预演。")
            return True
        if pending and pending[0][1].revise:
            result = await pending[0][1].revise(event, text)
            if result is not None:
                stop_guard.stop_propagation()
                if not result.get("delivered"):
                    await group.send_msg(result["message"])
                return True
        return False
    if text in {"取消刚才那个", "删掉刚才的提醒", "取消刚才的提醒"}:
        if pending or not (task_id := _current_recent_task(event, db)):
            return False
        tool = "manage_reminder"
        args = {"operation": "delete", "task_id": task_id}
    else:
        draft = _load_draft(event, db)
        if draft and text in {"算了", "取消", "退出"} and not pending:
            _clear_draft(event, db)
            stop_guard.stop_propagation()
            await group.send_msg("已放弃未完成的提醒。")
            return True
        if draft and (when := reminder_time(text)):
            content = draft
        else:
            head, sep, tail = text.partition("提醒我")
            if not sep or not tail.strip() or head and not reminder_time(head):
                return False
            content, when = tail.strip(), reminder_time(head)
        if not when:
            if _TIME.search(content):
                return False
            _remember_draft(event, content, db)
            stop_guard.stop_propagation()
            await group.send_msg("什么时候提醒你？")
            return True
        tool = "create_reminder"
        args = dict(message=content, **when)
        _clear_draft(event, db)
    stop_guard.stop_propagation()
    result = await tool_registry.execute_tool(tool, args, {
        "service_manager": manager, "bot": bot, "event": event, "matcher": matcher, "message": text,
        "self_id": event.self_id, "user_id": event.user_id, "group_id": event.group_id, "message_id": event.message_id,
    })
    if not result.get("delivered"):
        await group.send_msg(result["message"])
    return True


async def _group_request(manager, bot, event, matcher, stop_guard, submission):
    from .registry import run_service
    from .feature_hierarchy import resolve_entry, set_entry_enabled, send_entry_help
    from .natural_commands import dispatch
    value = submission.text
    if re.fullmatch(
        r"(?:雪豹[,， ]*)?(?:"
        r"(?:这次|本次)(?:回复|回答)?(?:请|要)?(?:简短|简短点|简洁点|短一点)(?:回复|回答)?|"
        r"今天(?:先)?(?:别|不要|别给我|不要给我)发图"
        r")[。！!]?",
        value,
    ):
        from ._memory.runtime import record_temporary_preference

        group = manager.get_group(event.group_id, self_id=event.self_id)
        recorded = record_temporary_preference(
            value,
            {
                "self_id": event.self_id,
                "group_id": event.group_id,
                "user_id": event.user_id,
                "group_db": getattr(group, "db", None),
            },
        )
        if recorded:
            stop_guard.stop_propagation()
            await group.send_msg(recorded["message"])
            return True
    if "海龟汤" in value and re.search("缺少信息|逻辑不通|有问题|重复了|复核|隔离|恢复海龟汤题目", value):
        from src.vendors.nonebot_plugin_sp.question_bank import review
        if await review(manager, event, stop_guard, value):
            return True
    if ("共用称呼" in value or "共用偏好" in value or "都叫我" in value or "都记得" in value
            or value.startswith(("暂停", "恢复", "忘记", "清空", "禁止再记住", "不再学习", "不要再记住", "取消本群", "撤销本群"))):
        from ._memory.controls import control
        if await control(manager, event, stop_guard, value):
            return True
    if "表情" in value or "收藏我的图片" in value or "别给我发" in value or "不要再给我发" in value:
        from ._meme_library.automatic import control
        if await control(manager, event, stop_guard, value):
            return True
    request = submission.request
    if request and request.command == "识别图片" and (event.reply or any(s.type == "image" for s in event.get_message())):
        return False
    if not value and not request:
        return False
    if not request and re.match(r"^(?:雪豹[，, ]*)?(?:请|帮我|麻烦)*(?:看看|查看|查询|查一下|看一下)(?:删除|取消|清空|开启|关闭|关掉|报名|恢复|重置)", event.get_message().extract_plain_text().strip()):
        return False
    change = re.fullmatch(r"(打开|开启|恢复|关闭|关掉)(.{1,20})", value)
    daily_cloud = re.fullmatch(r"(每天.{1,12}?)(?:自动)?(?:发|发送|推送)(?:一下|一份)?(?:本群|今日|今天的)?词云", value)
    study = re.fullmatch(r"(收集|提交|查看|看)?第?([一二三四五六1-6])个?学习周期(?:的)?(?:任务|记录)", value)
    participation = re.fullmatch(r"(?:把聊天模式)?(?:设置为|切换到|切换成|开启|改成|进入|恢复)(安静|自然)(?:聊天)?模式", value)
    help_match = re.fullmatch(r"(.{1,15})(?:怎么玩|怎么用|怎么操作)[?？]?", value)
    word = re.fullmatch(r"(?:我猜|我猜是|提交答案)[：: ]*([a-zA-Z]{4,12}|[\u4e00-\u9fff]{4})", value)
    from src.support.authorization import candidates, scope
    wear = re.fullmatch(r"(?:戴上|换上|佩戴)(.{1,16})", value)
    key = scope(event)
    page = _current(_achievements, key) if wear else None
    gid, sid = event.group_id, event.self_id
    group = None
    draft = _current(_drafts, key)
    if draft is None:
        try:
            candidate_group = manager.get_group(gid, self_id=sid)
            group = candidate_group
            draft = _load_draft(event, getattr(candidate_group, "db", None))
        except Exception:
            draft = None
    followup = (page or draft is not None or "提醒我" in value or value in {"取消刚才那个", "删掉刚才的提醒", "取消刚才的提醒"}
                or value.startswith(("改", "换成", "只画")) and candidates(event))
    if not (request or daily_cloud or study or participation or followup or change or help_match or word or value in _LOOKUP or value in {"撤回这条", "撤回这条消息", "给个提示", "结束这局猜词"}):
        return False
    if group is None:
        group = manager.get_group(gid, self_id=sid)
    ai = await manager.get_service(gid, Services.AI, self_id=sid)

    async def execute(kind, action, arg=None):
        stop_guard.stop_propagation()
        kwargs = {} if arg is None else {"arg": Message(MessageSegment.text(arg))}
        await run_service(group_id=gid, service_enum=kind, action=action, event=event,
                          bot=bot, matcher=matcher, _manager=manager, **kwargs)
        return True

    if change and change[1] != "关闭" and change[1] != "关掉":
        if change[2].lower() in {"ai", "ai服务", "雪豹", "ai助手"} and not ai.enabled:
            return await execute(Services.AI, "enable_service")
        if change[2] in {"工具", "工具调用"} and ai.enabled and not ai.tools_enable:
            return await execute(Services.AI, "toggle_tools")
    if not ai.enabled or not ai.tools_enable:
        return False
    if daily_cloud:
        when = reminder_time(daily_cloud[1])
        if not when:
            stop_guard.stop_propagation()
            await group.send_msg("请指定每天发送词云的时间，例如每天晚上八点发词云。")
            return True
        return await execute(Services.Wordcloud, "daily_schedule_enable", when["time"])
    if participation:
        if ai.participation_mode == ("quiet" if participation[1] == "安静" else "natural"):
            stop_guard.stop_propagation()
            await group.send_msg(f"当前已是{participation[1]}模式。")
            return True
        return await execute(Services.AI, "toggle_group_mode")
    if study:
        action = "collect_task" if study[1] in {"收集", "提交"} else "view_task"
        return await execute(Services.Reminder, action, study[2])
    if page:
        from .menu_navigation import menu_choice
        titles, receipt = page
        reply = getattr(event, "reply", None)
        if reply and receipt != reply.message_id:
            return False
        index = menu_choice(wear[1], titles)
        if index.isdigit() and 0 < int(index) <= len(titles):
            return await execute(Services.Title, "equip_achievement", titles[int(index)-1])
    if followup and await reminder_turn(manager, bot, event, matcher, stop_guard, value, group):
        return True
    if value in _LOOKUP:
        return await execute(*_LOOKUP[value])
    if value in {"撤回这条", "撤回这条消息"} and event.reply:
        from .operations import recall
        stop_guard.stop_propagation()
        await recall(group, event)
        return True
    if word or value in {"给个提示", "结束这局猜词"}:
        from .wordle import CHINESE_MODE, ENGLISH_MODE
        service = await manager.get_service(gid, Services.Wordle, self_id=sid)
        modes = [(CHINESE_MODE, "chinese_wordle"), (ENGLISH_MODE, "english_wordle")]
        if word:
            modes = [modes[int(word[1].isascii())]]
        active = [action for mode, action in modes if service.store.load(gid, mode)]
        if len(active) == 1:
            return await execute(Services.Wordle, active[0], word[1] if word else "提示" if value == "给个提示" else "结束")
        if len(active) > 1:
            stop_guard.stop_propagation()
            await group.send_msg("你指的是汉字还是英语猜词？")
            return True
        return False
    if change and change[2] in _SWITCHES:
        action, field = _SWITCHES[change[2]]
        if field == "thinking_enable" and getattr(ai, field) == "auto":
            stop_guard.stop_propagation()
            await run_service(group_id=gid, service_enum=Services.AI, action=action, event=event, bot=bot,
                              matcher=matcher, _manager=manager, _desired=change[1] in {"开启", "打开", "恢复"})
            return True
        if bool(getattr(ai, field)) == (change[1] in {"关闭", "关掉"}):
            return await execute(Services.AI, action)
        stop_guard.stop_propagation()
        await group.send_msg("已经是目标状态。")
        return True
    if request:
        return await dispatch(manager, bot, event, matcher, group, request,
                             on_match=stop_guard.stop_propagation)
    if not change and not help_match:
        return False
    entry = resolve_entry(change[2] if change else help_match[1], manager)
    if not entry:
        return False
    stop_guard.stop_propagation()
    if help_match:
        await send_entry_help(manager, group, event, entry)
    elif change[1] == "打开":
        from .menu_navigation import open_service_navigation
        await open_service_navigation(manager, event, matcher, entry.feature.service if entry.feature else entry.category, detach=True)
    else:
        _, message = await set_entry_enabled(manager, group, event, entry, change[1] in {"开启", "恢复"})
        await group.send_msg(message)
    return True


async def group_request(manager, bot, event, matcher, *, submission=None):
    submission = submission or message_request(event, resolve_commands=hasattr(manager, "_service_classes"))
    stop_guard = _StopOnce(matcher)
    handled = await _group_request(manager, bot, event, matcher, stop_guard, submission)
    if handled:
        stop_guard.stop_propagation()
    return handled


async def submit_request(
    manager,
    bot,
    event,
    matcher,
    *,
    submission=None,
    law_sender=None,
    private_manager_getter=None,
):
    """单条消息的统一提交入口：只分类一次，只停止一次传播。"""
    if getattr(event, "user_id", None) == getattr(event, "self_id", None):
        return False
    submission = submission or message_request(event, resolve_commands=hasattr(manager, "_service_classes"))
    stop_guard = _StopOnce(matcher)
    is_group = isinstance(event, GroupMessageEvent) or (
        not isinstance(event, PrivateMessageEvent) and getattr(event, "group_id", None) is not None
    )
    document = law_document(submission.text)
    if document:
        if is_group:
            ai = await manager.get_service(event.group_id, Services.AI, self_id=event.self_id)
            if not ai.enabled or not ai.tools_enable:
                return False
        if law_sender is None:
            return False
        stop_guard.stop_propagation()
        await law_sender(matcher, bot, event, document)
        return True
    if is_group:
        handled = await _group_request(manager, bot, event, matcher, stop_guard, submission)
    else:
        setting = private_setting(submission.text)
        if setting:
            if private_manager_getter is None:
                from src.app import get_private_ai_manager as private_manager_getter
            assistant = private_manager_getter().get_private_server(event.user_id, event.self_id)
            stop_guard.stop_propagation()
            await change_private_setting(bot, event, assistant, setting)
            return True
        handled = await private_request(manager, bot, event, submission=submission)
    if handled:
        stop_guard.stop_propagation()
    return handled


def law_document(value):
    text = value.lower().replace(" ", "")
    text = re.sub(r"^(?:发给我|发一下|发|来一份|给一份)(?:一份|一下)?", "", text)
    return {
        "群规原文": "laws", "群规全文": "laws", "完整群规": "laws", "完整的群规": "laws",
        "整份群规": "laws", "群规完整版": "laws", "群规的全文": "laws",
        "简明群规": "brief", "群规简明版": "brief", "简明版群规": "brief",
        "群规faq全文": "faq", "群规faq原文": "faq", "faq原文": "faq", "faq全文": "faq",
    }.get(text)


def private_setting(text):
    if text in {"开启语音", "语音开关", "打开语音", "关闭语音", "关掉语音",
                "开启语音回复", "关闭语音回复", "切换到文字回复", "切换到语音回复"}:
        return "voice_enable", None if text == "语音开关" else not (text.startswith("关") or "文字" in text)
    if text in {"重置对话", "重置私聊对话"}:
        return "clear", None
    match = re.fullmatch(r"(?:把你的|把|设置|修改|更改)?小名(?:改成|换成|设为|叫|是|[ ：:])+(.+)", text)
    if match and match[1].strip():
        return "nickname", match[1].strip()


async def change_private_setting(bot, event, assistant, setting):
    from src.support.authorization import offer, send
    if event.user_id in assistant.black_list:
        return
    field, value = setting
    before = getattr(assistant, field, None)
    if field == "clear":
        subject, preview = "重置私聊对话", "清空当前私聊的对话上下文。"
    else:
        if field == "voice_enable":
            value = not before if value is None else value
            subject, preview = "私聊回复方式", "切换为语音回复" if value else "切换为文字回复"
        else:
            subject, preview = "私聊小名", f"「{before or '无'}」→「{value}」"
        if before == value:
            return await send(bot, event, "当前已是该设置。")

    async def execute():
        if event.user_id in assistant.black_list or getattr(assistant, field, None) != before:
            return {"message": "状态已变化，未修改。"}
        if field == "clear":
            await assistant.clear_conversation()
            return
        setattr(assistant, field, value)
        return {"message": f"已更新{subject}。"}

    return await offer(bot, event, subject, preview, execute)
