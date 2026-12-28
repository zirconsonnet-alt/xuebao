"""雪豹农场服务：按群隔离身份，首期关闭偷菜和虫害。"""

import asyncio
from dataclasses import asdict, dataclass
import logging
import re
import shlex
import sqlite3
import time
from typing import Literal
from weakref import WeakValueDictionary

import nonebot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment
from nonebot.internal.matcher import Matcher, current_matcher
from pydantic import BaseModel, Field

from src.support.core import EmptyInput, Services, ai_tool
from src.vendors.nonebot_plugin_farm._vendor.farm_core import FarmService as Engine, Identity
from src.vendors.nonebot_plugin_farm.runtime import ERRORS, Runtime, operation_id
from src.support.economy_rewards import award_farm_harvest

from .base import BaseService, check_enabled, config_property, service_action, service_message
from ._farm_plan import (
    COMMANDS,
    VIEWS,
    Plan,
    Step,
    balance,
    describe,
    is_farm_turn,
    model_request,
    parse_step,
    preview,
    query_text,
    sale_quote,
)


_runtime = None
_runtime_lock = asyncio.Lock()
_shutdown_registered = False
_logger = logging.getLogger(__name__)
_HELP_TEXT = (
    "雪豹农场\n\n"
    "发「/我的农场」查看或开通。试试「雪豹，帮我买两颗胡萝卜种子再种下」。\n"
    "5 分钟内可直接接着说。看到方案后，回复「确认」执行或「取消」放弃。\n\n"
    "离线指令直接执行，/ 也可换成 *。方括号内可省略，名称可换成 #编号。\n"
    "/开通农场　/我的农场　/农场地块　/农场详述 [页码]\n"
    "/种子商店 [页码]　/购买种子 名称 数量　/播种 名称 [数量]\n"
    "/收获　/清理枯株　/我的种子 [页码]　/我的作物 [页码]\n"
    "/出售作物 名称 [数量]（不填数量卖出该品种全部果实）\n"
    "/开垦农场 条件　/土地升级 地块编号 条件（去掉「条件」直接执行）\n"
    "/农场帮助　农场币与雪豹积分分开计算。"
)
_OFFLINE = "暂时没法理解这句话。可直接发「/农场帮助」查看指令，例如「/购买种子 胡萝卜 2」「/播种 胡萝卜 2」。"
_YES = {"就按这个方案买吧", "就按这个来", "确定", "确认", "确认执行", "执行", "好", "好的", "行", "可以", "按这个来", "1"}
_QUOTE_YES = {"确认", "确定", "卖掉"}
_REGISTER_YES = {"好啊", "好呀", "是", "确定", "开通", "开通农场"}
_NO = {"取消", "取消方案", "算了", "不用了", "不要", "别执行", "不买了", "不要买了", "2"}
_locks = WeakValueDictionary()
_sessions = {}


@dataclass
class _Session:
    expires: float = 0
    context: str = ""
    last_buy: tuple | None = None
    pending: Plan | None = None
    pending_until: float = 0
    quoted: bool = False
    draft: bool = False
    request_id: int | None = None
    proposal_id: int | None = None
    display: str = ""
    due: int | None = None
    plots: list | None = None
    saved_until: float = 0


def _key(event):
    return event.self_id, event.group_id, event.user_id


def _pending_key(event):
    return "farm", "pending", ":".join(map(str, _key(event)))


def _draft_key(event):
    return "farm", "draft", ":".join(map(str, _key(event)))


def _clear_draft(event, db):
    if db is not None and hasattr(db, "delete_service_state_entry"):
        db.delete_service_state_entry(*_draft_key(event))


def _save_draft(event, session, db):
    """只保存待补充文本和期限，不保存方案、回调或授权。"""
    if db is None or not hasattr(db, "upsert_service_state_entry"):
        return
    if session.pending is not None:
        _clear_draft(event, db)
        return
    remaining = max(0.0, session.expires - time.monotonic())
    context = str(session.context or "")[:1500]
    if remaining <= 0 or (not context and not session.draft):
        _clear_draft(event, db)
        return
    db.upsert_service_state_entry(*_draft_key(event), {
        "self_id": str(event.self_id),
        "group_id": int(getattr(event, "group_id", 0) or 0),
        "user_id": int(getattr(event, "user_id", 0) or 0),
        "draft": bool(session.draft),
        "context": context,
        "expires_at": time.time() + remaining,
        "request_message_id": int(getattr(event, "message_id", 0) or 0),
    })


def _save_pending(event, session, db):
    if not hasattr(db, "get_service_state_entry") or not hasattr(db, "conn"):
        return
    session.saved_until = time.time() + max(0, session.pending_until - time.monotonic())
    value = {k: getattr(session, k) for k in (
        "saved_until", "request_id", "proposal_id", "display", "quoted", "due", "plots"
    )}
    db.upsert_service_state_entry(*_pending_key(event), {**value, "plan": asdict(session.pending)})


def _consume_pending(event, session, db):
    if not session.saved_until:
        return True
    with db.conn:
        claimed = db.conn.execute(
            "DELETE FROM service_state_entries WHERE service_name=? AND scope=? AND entry_key=? "
            "AND json_extract(value_json, '$.request_id')=? AND json_extract(value_json, '$.saved_until')=?",
            (*_pending_key(event), session.request_id, session.saved_until),
        ).rowcount
    valid = session.saved_until > time.time()
    session.saved_until = 0
    if not claimed or not valid:
        session.pending = None
        return False
    return True


def peek_pending(db, *, self_id, group_id, user_id, limit=3):
    """只读列出当前成员仍有效的农场待确认方案目录（不恢复执行权限）。"""
    if not hasattr(db, "list_service_state_entries"):
        return []
    result = []
    try:
        rows = db.list_service_state_entries("farm", "pending")
    except Exception:
        return []
    for row in rows:
        entry_key = str(row.get("entry_key") or "")
        if entry_key != f"{self_id}:{group_id}:{user_id}":
            continue
        value = row.get("value") if isinstance(row, dict) else None
        if not isinstance(value, dict):
            continue
        remaining = float(value.get("saved_until") or 0) - time.time()
        if remaining <= 0:
            continue
        steps = (value.get("plan") or {}).get("steps") or []
        pieces = []
        for step in steps[:6]:
            if not isinstance(step, dict):
                continue
            action = str(step.get("action") or "")
            name = str(step.get("name") or "")
            count = step.get("count")
            scope = str(step.get("scope") or "")
            text = " ".join(part for part in (
                name, f"×{count}" if count not in (None, "") else "", scope, action,
            ) if part)
            if text:
                pieces.append(text)
        preview = "；".join(pieces)[:240] or "农场待确认方案（尚未执行）"
        result.append({
            "subject": "农场方案",
            "preview": preview,
            "expires_in": int(remaining),
            "receipt": int(value.get("proposal_id") or 0),
            "request_message_id": int(value.get("request_id") or 0),
        })
        if len(result) >= max(1, int(limit or 1)):
            break
    return result


def _restore_pending(event, db):
    from ._farm_plan import Receipt
    if not hasattr(db, "get_service_state_entry") or not hasattr(db, "conn"):
        return None
    row = db.get_service_state_entry(*_pending_key(event))
    if not row:
        return None
    try:
        remaining = row["saved_until"] - time.time()
        if not 0 < remaining <= 300 or not row["request_id"]:
            with db.conn:
                db.conn.execute(
                    "DELETE FROM service_state_entries WHERE service_name=? AND scope=? AND entry_key=? "
                    "AND json_extract(value_json, '$.saved_until')=?",
                    (*_pending_key(event), row["saved_until"]),
                )
            return None
        plan = row.pop("plan")
        pending = Plan(tuple(Step(**s) for s in plan["steps"]), tuple(Receipt(**r) for r in plan["receipts"]))
        until = time.monotonic() + remaining
        session = _Session(**row, expires=until, pending_until=until, pending=pending,
                           context="待确认，未执行。" + pending.summary())
    except (KeyError, ValueError, TypeError, IndexError):
        _logger.warning('农场确认记录无法恢复', exc_info=True)
        return None
    key = _key(event)
    _sessions[key] = session
    try:
        asyncio.get_running_loop().call_later(remaining + 1, _expire, key)
    except RuntimeError:
        pass  # 同步匹配器在工作线程时，由 _session 在读取时检查期限。
    return session


def _restore_draft(event, db):
    if db is None or not hasattr(db, "get_service_state_entry"):
        return None
    row = db.get_service_state_entry(*_draft_key(event))
    if row is None:
        return None
    try:
        if (
            str(row.get("self_id")) != str(event.self_id)
            or int(row.get("group_id") or 0) != int(getattr(event, "group_id", 0) or 0)
            or int(row.get("user_id") or 0) != int(event.user_id)
        ):
            _clear_draft(event, db)
            return None
        remaining = float(row.get("expires_at") or 0) - time.time()
        context = str(row.get("context") or "")[:1500]
        draft = row.get("draft") is True
        if not 0 < remaining <= 300 or (not context and not draft):
            _clear_draft(event, db)
            return None
    except (AttributeError, TypeError, ValueError):
        _logger.warning("农场待补充记录无法恢复", exc_info=True)
        _clear_draft(event, db)
        return None
    session = _Session(expires=time.monotonic() + remaining, context=context, draft=draft)
    key = _key(event)
    _sessions[key] = session
    try:
        asyncio.get_running_loop().call_later(remaining + 1, _expire, key)
    except RuntimeError:
        pass  # 同步匹配器在工作线程时，由 _session 在读取时检查期限。
    return session


def peek_draft(db, *, self_id, group_id, user_id, limit=3):
    """只读列出当前成员仍有效的待补充农场问题，不恢复授权或执行闭包。"""
    if not hasattr(db, "list_service_state_entries"):
        return []
    expected = f"{self_id}:{int(group_id or 0)}:{int(user_id or 0)}"
    now = time.time()
    result = []
    try:
        rows = db.list_service_state_entries("farm", "draft")
    except Exception:
        return []
    for row in rows:
        if str(row.get("entry_key") or "") != expected:
            continue
        value = row.get("value") if isinstance(row, dict) else None
        if not isinstance(value, dict) or value.get("draft") is not True:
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
        context = str(value.get("context") or "").strip()
        try:
            remaining = float(value.get("expires_at") or 0) - now
        except (TypeError, ValueError):
            continue
        if not context or remaining <= 0:
            continue
        result.append({
            "kind": "farm_draft",
            "subject": "农场待补充",
            "preview": context[-240:],
            "expires_in": int(remaining),
            "request_message_id": int(value.get("request_message_id") or 0),
        })
        if len(result) >= max(1, int(limit or 1)):
            break
    return result


def _session(event):
    key = _key(event)
    session = _sessions.get(key)
    if session and session.expires <= time.monotonic():
        _sessions.pop(key, None)
        return None
    if session and session.pending and session.pending_until <= time.monotonic():
        session.pending = None
        session.quoted = False
        session.proposal_id = None
    return session


def _remember(event, session, db=None):
    key = _key(event)
    session.expires = time.monotonic() + 300
    _sessions[key] = session
    asyncio.get_running_loop().call_later(301, _expire, key)
    if db is not None:
        _save_draft(event, session, db)


def _note(event, context, db=None):
    """查询刷新对话窗口，不延长已有方案的确认时限。"""
    session = _session(event) or _Session()
    session.context = (session.context + "\n" + context).strip()[-1500:]
    _remember(event, session, db)


def _expire(key):
    session = _sessions.get(key)
    if session and session.expires <= time.monotonic():
        _sessions.pop(key, None)


def _text(event):
    text = event.get_message().extract_plain_text().strip()
    return re.sub(r"^雪豹[，,！!。\s]*", "", text).strip("，,！!。 \n")


_FARM_ACTION_TEXT = re.compile(
    r"收(?:菜|获|割)|"
    r"清(?:理|除|掉)?[^，。！？]{0,8}枯|清枯|"
    r"(?:全部|全|都|帮我|给我|替我|重新|再)卖|卖(?:掉|出|了|光|完)|"
    r"买(?:入|[一二两三四五六七八九十\d]+|点|些|个|[^，。！？]{0,8}种子)|"
    r"购(?:买|入)|播(?:种|下去)?|种(?:上|下|满|地|菜|植|了)|"
    r"开垦|扩(?:地|建)|升(?:级|地)|打理(?:一下)?(?:农场)?|经营(?:一下)?(?:农场)?"
)


def _is_farm_action(event):
    message = getattr(event, "original_message", None) or event.get_message()
    return bool(_FARM_ACTION_TEXT.search(message.extract_plain_text()))


def _request_plan(session, text):
    # 没有正式方案时，“确认”最多请求生成方案，不能授权交易。
    return bool(session and session.draft and not session.pending and text in {"确认", "确认执行", "执行"})


def _decision(session, text):
    if session and session.pending and session.quoted:
        return text in _QUOTE_YES or text in _NO
    if session and session.pending and session.pending.steps == (Step("register"),):
        return text in _REGISTER_YES or text in _YES or text in _NO
    return text in _YES or text in _NO


def _farm_message(event: GroupMessageEvent) -> bool:
    """只检查消息归属和交互状态，具体话题交给模型。"""
    message = getattr(event, "original_message", None) or event.get_message()
    raw = message.extract_plain_text().strip()
    if not raw or raw.startswith(("/", "／", "*")) or event.user_id == event.self_id:
        return False
    if any(s.type == "at" and str(s.data["qq"]) != str(event.self_id) for s in message):
        return False
    reply = getattr(event, "reply", None)
    if reply and getattr(reply.sender, "user_id", None) != event.self_id:
        return False
    session = _session(event)
    text = _text(event)
    if not text:
        return False
    if _decision(session, text):
        if not session or not (session.pending or _request_plan(session, text)):
            return False
        if reply and reply.message_id != session.proposal_id:
            return False
        from .menu_navigation import _sessions as menus
        return bool(reply) or _key(event) not in menus
    if text.isdigit():
        return False
    addressed = "雪豹" in raw or event.is_tome() or reply or any(s.type == "at" for s in message)
    return bool(addressed or session and session.context)


def _farm_control(event: GroupMessageEvent) -> bool:
    # 普通自然语言只由统一入口接收。保留归属明确的方案确认及取消。
    if _text(event) not in _YES | _NO | _QUOTE_YES | _REGISTER_YES:
        return False
    if not _session(event):
        from .registry import service_manager
        group = service_manager.get_group(event.group_id, self_id=event.self_id)
        _restore_pending(event, group.db) or _restore_draft(event, group.db)
    return _farm_message(event) and _decision(_session(event), _text(event))


async def get_farm_runtime():
    global _runtime
    async with _runtime_lock:
        if _runtime is None:
            _runtime = Runtime(
                "data/farm",
                deployment="xuebao",
                framework="nonebot",
                image_quality=75,
            )
        await _runtime.start()
        return _runtime


async def close_farm_runtime():
    global _runtime
    async with _runtime_lock:
        if _runtime is not None:
            await _runtime.close()
            _runtime = None


def activate_owned_vendor():
    global _shutdown_registered
    if _shutdown_registered:
        return

    @nonebot.get_driver().on_shutdown
    async def shutdown_farm_runtime():
        await close_farm_runtime()

    _shutdown_registered = True


class _FarmQueryInput(BaseModel):
    view: Literal["status", "inventory", "shop", "seeds", "crops", "details", "help"] = "status"


class _FarmPlanInput(BaseModel):
    steps: list[dict] = Field(
        min_length=1,
        max_length=30,
        description=(
            "经营步骤列表（必填，至少 1 步，按顺序执行）。每个对象 action 为 "
            "register/buy/sow/harvest/eradicate/sell/reclaim/upgrade/fill/buy_sow_max/sell_harvest/replant；"
            "buy 需 name 和 count；sow/sell/fill/buy_sow_max 需 name，可带 count；sell 可带 keep；upgrade 需 slot；"
            "出售全部仓库为 {\"action\": \"sell\", \"scope\": \"all\"}。"
        ),
    )


class FarmService(BaseService):
    service_type = Services.Farm
    service_toggle_name = "农场"
    default_config = {"enabled": False}
    enabled = config_property("enabled")

    def get_disabled_notice(self):
        return "本群农场未开启，管理员可发送「/开启农场」。"

    @staticmethod
    def _bot_scope(event: GroupMessageEvent) -> str:
        return f"{event.self_id}:{event.group_id}"

    @staticmethod
    def _plain(arg) -> str:
        if isinstance(arg, Message):
            return arg.extract_plain_text().strip()
        return str(arg or "").strip()

    @staticmethod
    def _display_name(event: GroupMessageEvent) -> str:
        sender = getattr(event, "sender", None)
        return str(
            getattr(sender, "card", "")
            or getattr(sender, "nickname", "")
            or f"农场玩家{event.user_id}"
        )[:64]

    async def _run(self, event: GroupMessageEvent, action: str, arguments: str = ""):
        runtime = await get_farm_runtime()
        return await runtime.execute(
            action,
            arguments,
            bot_id=self._bot_scope(event),
            platform="qq",
            user_id=event.user_id,
            message_id=getattr(event, "message_id", 0),
            display_name=self._display_name(event),
        )

    async def _send_result(self, result):
        if isinstance(result, (bytes, bytearray)):
            await self.group.send_msg(MessageSegment.image(bytes(result)))
        else:
            await self.group.send_msg(str(result))

    def _allowed(self, handler):
        from .feature_catalog import feature_for_action
        from .feature_hierarchy import command_enabled
        feature = feature_for_action(Services.Farm, handler)
        return self.enabled and self.is_feature_enabled(handler) and command_enabled(self.group, feature, handler)

    async def _engine(self, event):
        runtime = await get_farm_runtime()
        who = Identity("xuebao", self._bot_scope(event), "qq", str(event.user_id))
        await runtime.store.migrate_legacy(
            runtime.legacy_source, who, runtime.service.catalogue, runtime.service.clock()
        )
        return runtime.service, who

    async def _registration(self, event):
        if not self._allowed("register_farm"):
            return await self.group.send_msg("本群已关闭开通农场，请联系管理员。")
        if not self._allowed("farm_dialogue"):
            return await self.group.send_msg(ERRORS["not_registered"])
        engine, who = await self._engine(event)
        display = " ".join(self._display_name(event).split()) or "农场玩家"
        plan = await preview(engine, who, display, (Step("register"),), engine.clock())
        if not plan.receipts[0].data["created"]:
            return await self.group.send_msg("农场已开通，发「/我的农场」查看。")
        await self._offer(event, _Session(), display, plan, plan.summary())

    async def _show_query(
        self, event, view, args="", *, natural=False, deliver_text=True, deliver_image=True
    ):
        result = _HELP_TEXT if view == "help" else await self._run(event, view, args)
        if result == ERRORS["not_registered"]:
            return await self._registration(event)
        context = f"玩家问 {_text(event)[:300]}，刚查询 {view} {args}。"
        if isinstance(result, str) and view != "help":
            context += result[:300]
        if natural and (isinstance(result, (bytes, bytearray)) or view == "farm" and str(result).startswith("农场图片暂不可用")):
            if deliver_image and isinstance(result, (bytes, bytearray)) and not re.search(r"只(?:要|用|发|看)?(?:纯)?文字|不要(?:发)?图|别发图", _text(event)):
                try:
                    await self._send_result(result)
                except Exception:
                    _logger.warning("农场面板发送失败，继续发送查询事实", exc_info=True)
            try:
                engine, who = await self._engine(event)
                result = await query_text(engine, who, view, args)
            except Exception:
                _logger.warning("未能核实农场实时状态", exc_info=True)
                result = "暂时读不到你的实时地块状态，无法核实成熟时间。" if view == "farm" else "这次没能核实查询结果，稍后可以再查。"
            context += result[:300]
        _note(event, context, getattr(self.group, "db", None))
        if deliver_text:
            await self._send_result(result)
        from ._memory.runtime import record_use
        if not isinstance(result, str) or (result not in ERRORS.values() and not result.startswith(("暂时读不到", "这次没能", "页码无效"))):
            record_use(getattr(self.group, "db", None), event.self_id, event.user_id, event.message_id, "农场")
        return str(result) if isinstance(result, str) else None

    async def _query(self, event, view, arg=None):
        async with _locks.setdefault(_key(event), asyncio.Lock()):
            await self._show_query(event, view, self._plain(arg), natural=not event.get_message().extract_plain_text().strip().startswith(("/", "／", "*")))

    async def _command(self, event, action, arg=None):
        try:
            args = shlex.split(self._plain(arg))
            if action == "upgrade":
                if len(args) == 2 and args[1] == "条件":
                    return await self._query(event, action, arg)
                if len(args) != 1:
                    raise ValueError()
                step = Step(action, slot=int(args[0]))
            else:
                if len(args) > 2:
                    raise ValueError()
                step = Step(action, args[0] if args else None, int(args[1]) if len(args) == 2 else None)
        except ValueError:
            _note(event, f"玩家请求 {_text(event)[:300]}，参数有误，未执行。", getattr(self.group, "db", None))
            return await self.group.send_msg("参数有误，请发送「/农场帮助」。")
        async with _locks.setdefault(_key(event), asyncio.Lock()):
            try:
                engine, who = await self._engine(event)
            except Exception as exc:
                _logger.exception("农场初始化失败")
                return await self.group.send_msg(ERRORS.get(getattr(exc, "code", ""), "农场暂不可用，未执行操作。"))
            session = _session(event) or _Session()
            display = self._display_name(event) or "农场玩家"
            try:
                plan = await preview(engine, who, display, [step], engine.clock())
            except ValueError as exc:
                if getattr(exc.__cause__, "code", "") == "not_registered":
                    return await self._registration(event)
                return await self.group.send_msg(f"未执行。{exc}")
            await self._offer(event, session, display, plan, plan.summary())

    async def _interpret(self, event, bot, text, session, *, from_tool):
        from .registry import service_manager
        from ._ai.conversation_runtime import _is_other_bot
        ai = await service_manager.get_service(event.group_id, Services.AI, self_id=event.self_id)
        if not ai.enabled or not ai.tools_enable or _is_other_bot(event):
            return {"ignore": True}
        assistant = ai.get_ai_assistant(event)
        if event.user_id in assistant.black_list:
            return {"ignore": True}
        assistant._bind_runtime_bot(bot)
        if not from_tool and not _request_plan(session, text):
            try:
                if not await is_farm_turn(assistant, text, session.context):
                    return {"ignore": True}
            except Exception:
                _logger.warning("农场分类不可用，交回普通对话", exc_info=True)
                return {"ignore": True}
        engine, who = await self._engine(event)
        context = session.context
        if _request_plan(session, text):
            context += "\n上轮未执行。玩家希望把刚才讨论的操作整理成可试算的完整方案，请提交 steps，不要再口头请求确认。"
        if session.last_buy:
            context += f"\n最近实际购买的种子编号、数量为 {session.last_buy}"
        return await model_request(assistant, engine, who, text, context)

    @service_message(desc="农场方案确认", rule=_farm_control, priority=25, block=False)
    async def farm_dialogue(self, event: GroupMessageEvent, bot=None):
        await self._farm_turn(event, bot, from_tool=False)

    async def _farm_turn(self, event, bot, *, from_tool, interpreted=None):
        text = _text(event)
        db = getattr(self.group, "db", None)
        current = _session(event) or _restore_pending(event, db) or _restore_draft(event, db)
        pending = current.pending if current else None
        decision = _decision(current, text)
        draft = current.context if _request_plan(current, text) else None
        async with _locks.setdefault(_key(event), asyncio.Lock()):
            session = _session(event) or _Session()
            async def fail(message, *, parameter_error=True, draft_context=None, clarification=False):
                if draft_context is not None:
                    session.context = draft_context[-1500:]
                    session.draft = True
                    _remember(event, session, db)
                if from_tool:
                    payload = {
                        "success": False,
                        "message": message,
                        "not_submitted": True,
                        "parameter_error": bool(parameter_error),
                        "delivered": False,
                    }
                    if clarification:
                        payload["needs_clarification"] = True
                    return payload
                return await self.group.send_msg(message)

            if draft is not None:
                if current is not session or session.context != draft or not _request_plan(session, text):
                    return
            elif not from_tool and decision:
                if not pending or session.pending is not pending:
                    return
                current_matcher.get().stop_propagation()
                if session.request_id == event.message_id:
                    return
                if not _consume_pending(event, session, db):
                    return await self.group.send_msg("这份方案已过期或已被替换，未重复执行。")
                session.pending = None
                session.quoted = False
                session.draft = False
                session.context = ""
                _clear_draft(event, db)
                if text in _NO:
                    return await self.group.send_msg("已取消农场方案。")
                engine, who = await self._engine(event)
                now = engine.clock()
                try:
                    if session.due:
                        from ._farm_alarm import batch
                        if session.due <= now or batch(await engine.snapshot(who)) != session.plots:
                            return await self.group.send_msg("预约时间或作物批次已变化，未创建任务。")
                    checked = await preview(engine, who, session.display, pending.steps, session.due or now)
                except ValueError as exc:
                    _note(event, f"原方案 {pending.summary()} 未执行。{exc}", db)
                    return await self.group.send_msg(f"方案未执行。{exc}请重新安排。")
                if not all(self._allowed(COMMANDS[step.action][1]) for step in pending.steps):
                    return await self.group.send_msg("操作已关闭，未执行。")
                if checked != pending:
                    _note(event, f"状态已变化，原方案 {pending.summary()} 未执行。", db)
                    return await self.group.send_msg("农场状态已变化，原方案未执行。请重新安排。")
                if session.due:
                    from ._farm_alarm import schedule_once
                    return await self.group.send_msg(await schedule_once(event, session, checked))
                frozen = Engine(engine.store, engine.catalogue, lambda: now)
                return await self._execute(event, frozen, who, pending.steps, session, pending)

            if from_tool and session.pending and session.request_id == event.message_id:
                return
            try:
                if interpreted is not None:
                    result = interpreted
                else:
                    result = await self._interpret(event, bot, text, session, from_tool=from_tool)
                if not isinstance(result, dict):
                    raise ValueError()
            except Exception:
                _logger.warning("农场意图解析失败", exc_info=True)
                if not from_tool:
                    current_matcher.get().stop_propagation()
                return await fail(_OFFLINE, draft_context=f"{session.context}\n上次请求 {text[:300]}，未能理解。")
            if result.get("ignore") is True:
                if draft is not None:
                    current_matcher.get().stop_propagation()
                    return await self.group.send_msg("还没有可确认的农场方案，请说明要做的操作。")
                return False
            if not from_tool:
                current_matcher.get().stop_propagation()
            if "view" in result:
                view = result["view"]
                if not isinstance(view, str) or view not in VIEWS or not self._allowed(VIEWS[view]):
                    return await self.group.send_msg("该农场查询不可用。")
                number = result.get("slot" if view == "upgrade" else "page", 1)
                if type(number) is not int or number <= 0 or (view == "upgrade" and "slot" not in result):
                    return await self.group.send_msg("请指定有效的地块编号或页码。")
                args = str(number) if view in ("shop", "seeds", "crops", "details") else ""
                if view in ("upgrade", "reclaim"):
                    args = f"{number} 条件" if view == "upgrade" else "条件"
                return await self._show_query(event, view, args, natural=True)

            previous = session.context if session.draft or session.pending else ""
            if session.pending and not _consume_pending(event, session, db):
                return await self.group.send_msg("原方案已经变化，请重新说明要做的操作。")
            session.pending = None
            session.quoted = False
            session.draft = False
            session.proposal_id = None
            session.context = ""
            _clear_draft(event, db)
            if "quote" in result:
                if not self._allowed("sell"):
                    return await self.group.send_msg("本群已关闭出售作物。")
                display = " ".join(self._display_name(event).split()) or "农场玩家"
                engine, who = await self._engine(event)
                plan, summary = await sale_quote(engine, who, display, result["quote"])
                if not plan:
                    if summary == ERRORS["not_registered"]:
                        return await self._registration(event)
                    session.context = f"玩家询价 {text[:300]}，答 {summary}"
                    _remember(event, session, db)
                    return await self.group.send_msg(summary)
                return await self._offer(event, session, display, plan, summary, quoted=True)
            if isinstance(result.get("answer"), str) and "steps" not in result:
                answer = result["answer"][:500]
                session.context = f"{previous}\n上次问 {text[:300]}，答 {answer}".strip()[-1500:]
                if not from_tool:
                    session.draft = True
                if draft is not None:
                    answer = "还没有可执行的方案，未扣款。请具体说明要做的操作、作物和数量。"
                sent = await self.group.send_msg(MessageSegment.text(answer))
                session.proposal_id = sent.get("message_id") if isinstance(sent, dict) else None
                _remember(event, session, db)
                return
            try:
                items = result["steps"]
                if not isinstance(items, list) or not items:
                    raise ValueError()
                steps = []
                from ._farm_plan import normalize_steps
                for item in normalize_steps(text, items):
                    if isinstance(item, dict) and item.get("action") == "sell" and not item.get("name") and str(item.get("scope") or "").strip().lower() not in {"all", "*", "全部", "所有", "所有作物"}:
                        message = "要卖哪种作物、卖多少？如果要清仓，请明确说卖掉全部作物。"
                        return await fail(
                            message,
                            draft_context=f"{previous}\n上次请求 {text[:300]}，需要明确出售的作物和数量。",
                        )
                    steps.append(parse_step(item))
            except (TypeError, KeyError, ValueError):
                message = (
                    "农场步骤格式不正确，未提交。请只用约定字段；清仓写 "
                    "{\"action\":\"sell\",\"scope\":\"all\"}，并依据真实状态调整步骤。"
                    if from_tool else
                    "没能核对农场操作，请说清楚作物、数量和要做的事。"
                )
                return await fail(
                    message,
                    draft_context=f"{previous}\n上次请求 {text[:300]}，步骤格式不正确，未执行。",
                )
            display = " ".join(self._display_name(event).split()) or "农场玩家"
            engine, who = await self._engine(event)
            try:
                if re.search(r"最划算|最好的?|最值", text) and not re.search(r"最贵|每小时|单位时间|总收益", text):
                    return await fail(
                        "你想按种子价格、总收益还是单位时间收益来选作物？",
                        parameter_error=False,
                        clarification=True,
                        draft_context=f"{previous}\n上次请求 {text[:300]}，尚未确定作物或最佳标准。",
                    )
                if re.search(r"(?:不|别|不要)(?:用|再|给我)?(?:卖|出售)", text):
                    steps = [step for step in steps if step.action not in {"sell", "sell_harvest"}]
                requested = text + previous
                permissions = {
                    "sell": "卖|售|清仓|换钱",
                    "sell_harvest": "卖|售|清仓|换钱",
                    "upgrade": "升级|升地",
                    "reclaim": "开垦|扩地|扩建",
                }
                steps = [
                    step for step in steps
                    if step.action not in permissions or re.search(permissions[step.action], requested)
                ]
                if not steps:
                    raise ValueError("没有明确要求且可提交的农场操作。")
                from ._farm_alarm import batch, due_time
                now = engine.clock()
                if re.search("原样|原来[的品种]|照旧|种回|种一样的|重新种相同", text) and re.search("种|播", text):
                    steps = [step for step in steps if step.action not in {"buy", "sow", "fill", "buy_sow_max", "replant", "eradicate"}]
                    steps.append(Step("replant"))
                plots = batch(await engine.snapshot(who)) if not any(s.action == "register" for s in steps) else []
                due = due_time(text, plots, now)
                if "提醒" in text and due:
                    return await fail("你要的是提醒，没有预约经营操作。", parameter_error=False)
                if not due and session.due and previous and re.search("改成|改为|等等|顺便|再加", text):
                    due = session.due
                plan = await preview(engine, who, display, steps, due or now)
            except ValueError as exc:
                if getattr(exc.__cause__ or exc, "code", "") == "not_registered":
                    return await self._registration(event)
                return await fail(
                    f"方案未执行。{exc}可以调整后再试。",
                    draft_context=f"{previous}\n上次请求 {text[:300]}，没有执行。{exc}",
                )
            if not all(self._allowed(COMMANDS[s.action][1]) for s in plan.steps):
                return await fail("方案中有本群已关闭的农场操作，未执行。", parameter_error=False)
            if due:
                from ._schedule.policy import check_quota
                from ._farm_alarm import local_time
                from .registry import service_manager
                schedule = await service_manager.get_service(event.group_id, Services.Schedule, self_id=event.self_id)
                if not schedule.enabled:
                    return await fail("本群定时服务未开启，未预约农场操作。", parameter_error=False)
                reason, _ = await check_quota(schedule, event.user_id, "once", local_time(due))
                if reason:
                    return await fail(reason, parameter_error=False)
            await self._offer(event, session, display, plan, plan.summary(), previous=previous, due=due, plots=plots)

    async def _offer(self, event, session, display, plan, summary, *, quoted=False, previous="", due=None, plots=None):
        session.due, session.plots = due, plots
        if due:
            from ._farm_alarm import local_time
            summary = f"仅在 {local_time(due)} 执行一次，确认后到时不再询问。\n{summary}"
        message = (
            f"{summary}\n5 分钟内回复「确认」「确定」或「卖掉」即可出售，回复「取消」放弃。"
            if quoted else
            f"农场方案（尚未执行）\n{summary}\n5 分钟内回复「确认」或 1 执行，「取消」或 2 放弃，也可以直接修改。"
        )
        if plan.steps == (Step("register"),) and plan.receipts[0].data["created"]:
            data = plan.receipts[0].data
            message = (
                f"你还没开通本群农场。免费开通可得 {data['plot_count']} 块地和 {data['account']['point']} 农场币。\n"
                "5 分钟内回复「好啊」或「开通农场」即可开通，回复「取消」放弃。也可直接发「/开通农场」。"
            )
        sent = await self.group.send_msg(message, at_user_id=event.user_id)
        session.pending = plan
        session.quoted = quoted
        session.draft = False
        session.request_id = event.message_id
        session.proposal_id = sent.get("message_id") if isinstance(sent, dict) else None
        session.display = display
        session.context = f"{previous[-750:]}\n待确认，未执行。原请求 {_text(event)[:300]}\n{summary}".strip()
        _remember(event, session, getattr(self.group, "db", None))
        session.pending_until = session.expires
        _save_pending(event, session, getattr(self.group, "db", None))

    @staticmethod
    def _reward(event, receipt):
        if receipt.action != "harvest" or not receipt.data.get("quantity"):
            return ""
        try:
            reward = award_farm_harvest(
                bot_id=str(event.self_id), group_id=event.group_id, user_id=event.user_id,
                event_id=f"farm_harvest:{FarmService._bot_scope(event)}:{receipt.operation_id}",
            )
        except Exception:
            _logger.exception("收获已完成，积分发放异常")
            return "\n收获已完成，积分入账待核对。"
        if reward.get("awarded", 0):
            return f"\n经营奖励 +{reward['awarded']} 积分"
        if reward.get("reason") == "delivery_failed":
            return "\n经营奖励处理中，恢复后按原收获日完成入账。"
        return ""

    async def _execute(self, event, engine, who, steps, session, confirmed=None):
        message_id = session.request_id if confirmed else event.message_id
        if not message_id:
            return await self.group.send_msg("无法取得稳定消息标识，本次写操作未执行。")
        if not all(self._allowed(COMMANDS[s.action][1]) for s in steps):
            return await self.group.send_msg("方案中有本群已关闭的农场操作，未执行。")
        display = session.display or " ".join(self._display_name(event).split()) or "农场玩家"
        records, receipts = [], []
        failed = False
        for index, step in enumerate(steps, 1):
            label = f"{index}. {COMMANDS[step.action][0]}"
            if failed:
                records.append((label, "未执行 · 原计划 " + describe(confirmed.receipts[index-1])))
                continue
            action = f"plan:{index}:{step.action}" if confirmed else step.action
            uid = event.user_id if step.action == "harvest" else who.user_id
            op = operation_id(who.realm, "qq", uid, message_id, action)
            try:
                for attempt in range(3):
                    try:
                        receipt = await step.run(engine, who, display, op)
                        break
                    except sqlite3.OperationalError as exc:
                        if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) or attempt == 2:
                            raise
                        # 原操作编号由业务库防重，重试前不改变授权时间或数量。
                        await asyncio.sleep(0.05 * (attempt + 1))
            except Exception as exc:
                failed = True
                reason = ERRORS.get(getattr(exc, "code", ""))
                if not reason:
                    _logger.exception("农场操作失败 %s", step.action)
                    reason = "操作异常，请查看「/我的农场」核对。"
                if not confirmed:
                    if getattr(exc, "code", "") == "not_registered":
                        return await self._registration(event)
                    _note(event, f"玩家请求 {_text(event)[:300]}，未执行。{reason}", getattr(self.group, "db", None))
                    return await self.group.send_msg(reason)
                records.append((label, "失败 · " + reason + "\n原计划 " + describe(confirmed.receipts[index-1])))
                continue
            receipts.append(receipt)
            records.append((label, "完成 · " + describe(receipt) + self._reward(event, receipt)))
            if step.action == "buy":
                session.last_buy = (f"#{receipt.data['plant_id']}", receipt.data["quantity"])
            elif step.action == "sow":
                session.last_buy = None
        summary = f"完成 {len(receipts)}/{len(steps)} 步"
        if receipts:
            from ._memory.runtime import record_use
            if not getattr(event, "scheduled", False):
                record_use(getattr(self.group, "db", None), event.self_id, event.user_id, message_id, "农场")
            summary += "\n" + balance(receipts[-1])
        records.append(("农场结算", summary))
        session.context = "\n".join(f"{title} {body}" for title, body in records)
        session.draft = False
        if not getattr(event, "scheduled", False):
            _remember(event, session, getattr(self.group, "db", None))
        records[-1] = ("农场结算", display.replace("[", "［") + " · " + summary)
        nodes = [{"type": "node", "data": {
            "name": "雪豹 · " + title, "uin": str(event.self_id), "content": body,
        }} for title, body in records]
        try:
            await self.group.send_forward_msg(nodes)
        except Exception:
            _logger.warning("农场合并转发失败，改发文字记录", exc_info=True)
            try:
                await self.group.send_msg(MessageSegment.text(session.context), at_user_id=event.user_id)
            except Exception:
                _logger.exception("农场文字记录发送失败")
        else:
            if confirmed:
                try:
                    await self.group.send_msg(summary, at_user_id=event.user_id)
                except Exception:
                    _logger.warning("农场结算摘要发送失败", exc_info=True)
        try:
            await self._send_result(await self._run(event, "farm"))
        except Exception:
            _logger.warning("农场图片发送失败", exc_info=True)
            try:
                await self.group.send_msg("农场图发送失败，可发「/我的农场」重新查看，无需重复操作。")
            except Exception:
                _logger.warning("农场图失败提醒未送达", exc_info=True)

        return {"success": not failed, "completed": len(receipts), "total": len(steps), "message": summary}

    @service_action(cmd="农场", desc="打开农场菜单")
    @check_enabled
    async def farm_menu(self, event: GroupMessageEvent, matcher: Matcher):
        await self._query(event, "help")

    @service_action(cmd="开通农场", desc="开通当前群独立农场")
    @check_enabled
    async def register_farm(self, event: GroupMessageEvent):
        await self._command(event, "register")

    @service_action(cmd="我的农场", aliases={"农场状态"}, desc="查看农场图片和当前状态")
    @check_enabled
    async def my_farm(self, event: GroupMessageEvent):
        await self._query(event, "farm")

    @service_action(cmd="农场地块", aliases={"地块编号"}, desc="查看地块编号")
    @check_enabled
    async def farm_plots(self, event: GroupMessageEvent):
        await self._query(event, "plot_ids")

    @service_action(cmd="农场详述", need_arg=True, desc="查看地块作物、成熟时间和产量，可指定页码")
    @check_enabled
    async def farm_details(self, event: GroupMessageEvent, arg: Message = None):
        await self._query(event, "details", arg)

    @service_action(cmd="种子商店", need_arg=True, desc="查看农场种子商店")
    @check_enabled
    async def farm_shop(self, event: GroupMessageEvent, arg: Message = None):
        await self._query(event, "shop", arg)

    @service_action(cmd="购买种子", need_arg=True, desc="购买种子，格式：作物名或#编号 数量")
    @check_enabled
    async def buy_seed(self, event: GroupMessageEvent, arg: Message):
        await self._command(event, "buy", arg)

    @service_action(cmd="播种", need_arg=True, desc="播种，格式：作物名或#编号 [数量]")
    @check_enabled
    async def sow(self, event: GroupMessageEvent, arg: Message):
        await self._command(event, "sow", arg)

    @service_action(cmd="收获", desc="收获当前全部成熟作物")
    @check_enabled
    async def harvest(self, event: GroupMessageEvent):
        await self._command(event, "harvest")

    @service_action(cmd="清理枯株", desc="只清理最后一季已经收完的枯株")
    @check_enabled
    async def eradicate(self, event: GroupMessageEvent):
        await self._command(event, "eradicate")

    @service_action(cmd="我的种子", need_arg=True, desc="查看种子仓库，可指定页码")
    @check_enabled
    async def seeds(self, event: GroupMessageEvent, arg: Message = None):
        await self._query(event, "seeds", arg)

    @service_action(cmd="我的作物", need_arg=True, desc="查看作物仓库，可指定页码")
    @check_enabled
    async def crops(self, event: GroupMessageEvent, arg: Message = None):
        await self._query(event, "crops", arg)

    @service_action(cmd="出售作物", need_arg=True, desc="出售作物，可指定作物和数量")
    @check_enabled
    async def sell(self, event: GroupMessageEvent, arg: Message):
        await self._command(event, "sell", arg)

    @service_action(cmd="开垦农场", need_arg=True, desc="开垦下一块土地，加「条件」仅查询费用")
    @check_enabled
    async def reclaim(self, event: GroupMessageEvent, arg: Message = None):
        if self._plain(arg) == "条件":
            return await self._query(event, "reclaim", arg)
        if self._plain(arg):
            _note(event, "玩家查询开垦，参数有误，未执行。", getattr(self.group, "db", None))
            return await self.group.send_msg("未开垦。发「/开垦农场 条件」查看要求和费用。")
        await self._command(event, "reclaim")

    @service_action(cmd="土地升级", need_arg=True, desc="升级地块，格式：地块编号 [条件]")
    @check_enabled
    async def upgrade(self, event: GroupMessageEvent, arg: Message):
        await self._command(event, "upgrade", arg)

    @service_action(cmd="农场帮助", desc="查看农场指令说明")
    @check_enabled
    async def farm_help(self, event: GroupMessageEvent):
        await self._query(event, "help")

    @ai_tool(
        name="plan_farm",
        category="farm",
        input_model=_FarmPlanInput,
        desc=(
            "根据真实农场数据向程序提交经营方案（买种子、播种、收获、出售、开垦、升级、清理枯株、一次性预约等），只生成待确认方案，玩家确认后才执行。"
            "本工具不调用额外模型、不生成对话回复；调用前最多用 query_farm 查看一次必要状态，不能编造作物、数量或地块，也不要重复查询面板。"
            "仅当玩家明确要经营、委托或修改方案时调用；只是问熟没熟、还要多久或查看状态时用 query_farm。"
            "steps 每个对象字段：action 为 register/buy/sow/harvest/eradicate/sell/reclaim/upgrade/fill/buy_sow_max/sell_harvest/replant；"
            "buy 需 name 和 count；sow/sell/fill/buy_sow_max 需 name，可带 count；sell 可带 keep；upgrade 需 slot；"
            "出售全部只能用 {\"action\":\"sell\",\"scope\":\"all\"}，不要附加 name/count/keep。"
            "用户已明确品种（如“就选水稻种子”）时直接按该品种提交，不再询问最佳标准。"
        ),
    )
    async def plan_farm_core(self, steps=None, _tool_context=None, **kwargs):
        context = _tool_context or {}
        event = context.get("event")
        if not isinstance(event, GroupMessageEvent) or _key(event) != (
            context.get("self_id"), context.get("group_id"), context.get("user_id")
        ) or event.message_id != context.get("message_id"):
            return {"success": False, "message": "需要玩家本人的当前群消息。"}
        if not self._allowed("farm_dialogue") or _decision(_session(event), _text(event)):
            return {"success": False, "message": "聊天工具不能确认或执行交易。"}
        if not isinstance(steps, list) or not steps:
            return {
                "success": False,
                "message": "需要提供 steps 经营方案；请先用 query_farm 查看真实状态后按字段提交。",
                "not_submitted": True,
                "parameter_error": True,
            }
        # 使用主模型给出的结构化步骤，由程序校验和预演；这里不再调用任何隐藏的农场模型。
        from src.support.tool_delivery import current_deliveries
        deliveries_before = len(current_deliveries())
        handled = await self._farm_turn(
            event, context.get("bot"), from_tool=True, interpreted={"steps": steps},
        )
        if isinstance(handled, dict) and handled.get("success") is False:
            return handled
        session = _session(event)
        pending_created = bool(
            session and session.pending and session.request_id == event.message_id
        )
        direct_reply_sent = len(current_deliveries()) > deliveries_before
        if pending_created:
            return {"success": True, "answered": True, "message": "已发出农场方案提示，没有执行交易。",
                    "delivered": True, "terminal": True}
        if direct_reply_sent:
            return {"success": True, "answered": True, "message": "农场已直接回复用户，未执行交易。",
                    "delivered": True, "terminal": True}
        if handled is False:
            return {
                "success": False,
                "message": "未识别出明确的农场请求，未执行。",
                "not_submitted": True,
                "parameter_error": True,
            }
        return {
            "success": False,
            "message": "农场方案未生成，未执行。",
            "not_submitted": True,
            "parameter_error": True,
        }

    @ai_tool(
        name="query_farm",
        category="farm",
        input_model=_FarmQueryInput,
        desc=(
            "按需查询雪豹农场。玩家问作物熟没熟、还要多久成熟，或想看农场状态、仓库、商店、种子、作物、详情、帮助时调用。"
            "只允许查询 status、inventory、shop、seeds、crops、details、help；纯查询时面板图片由工具直接发送，经营请求只返回事实文本供规划，不重复发图。"
            "本查询工具不得购买、播种、收获、出售、开垦或升级。经营及一次性预约请求请调用 plan_farm 提交方案。"
            "农场币与雪豹积分为不同货币。"
        ),
    )
    async def query_farm_core(
        self,
        view: str,
        user_id: int,
        group_id: int,
        self_id: int = 0,
        message_id: int = 0,
        _tool_context=None,
        **kwargs,
    ):
        event = (_tool_context or {}).get("event")
        if event is None:
            event = GroupMessageEvent(
                time=0,
                self_id=int(self_id),
                post_type="message",
                message_type="group",
                sub_type="normal",
                user_id=int(user_id),
                group_id=int(group_id),
                message_id=int(message_id),
                message=Message(),
                raw_message="",
                font=0,
                sender={"user_id": int(user_id)},
            )
        actions = {
            "status": ("farm", ""),
            "inventory": ("inventory", ""),
            "shop": ("shop", ""),
            "seeds": ("seeds", ""),
            "crops": ("crops", ""),
            "details": ("details", ""),
            "help": ("help", ""),
        }
        action, arguments = actions.get(view, ("farm", ""))
        if not self._allowed(VIEWS[action]):
            return {"success": False, "message": "该农场查询已关闭。"}
        if (_tool_context or {}).get("event") and event.message_id:
            deliver_image = not _is_farm_action(event)
            delivery_seen = (_tool_context or {}).get("_farm_query_delivery")
            if not isinstance(delivery_seen, set):
                delivery_seen = set()
                if _tool_context is not None:
                    _tool_context["_farm_query_delivery"] = delivery_seen
            delivery_key = (action, arguments)
            if deliver_image and delivery_key in delivery_seen:
                deliver_image = False
            elif deliver_image:
                delivery_seen.add(delivery_key)
            async with _locks.setdefault(_key(event), asyncio.Lock()):
                answer = await self._show_query(
                    event,
                    action,
                    arguments,
                    natural=True,
                    deliver_text=False,
                    deliver_image=deliver_image,
                )
            if not answer:
                return {"success": False, "answered": True, "message": "请先开通农场。", "delivered": True, "terminal": True}
            failed = isinstance(answer, str) and (answer in ERRORS.values() or answer.startswith(("暂时读不到", "这次没能", "页码无效")))
            if failed:
                return {"success": False, "answered": False, "message": answer, "terminal": True}
            return {"success": True, "answered": False, "message": answer,
                    "data": {"view": action, "text": answer}, "terminal": True}
        result = _HELP_TEXT if action == "help" else await self._run(event, action, arguments)
        if isinstance(result, (bytes, bytearray)):
            await self.group.send_msg(MessageSegment.image(bytes(result)))
            return {"success": True, "message": "农场状态图片已发送。", "delivered": True, "terminal": True}
        return {"success": True, "message": str(result), "terminal": True}


__all__ = [
    "FarmService",
    "activate_owned_vendor",
    "close_farm_runtime",
    "get_farm_runtime",
]
