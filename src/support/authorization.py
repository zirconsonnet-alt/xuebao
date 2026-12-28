"""由真实消息驱动的单次授权。确认只运行已经冻结的回调，不解析成指令。"""

import asyncio
import re
from dataclasses import dataclass
from time import monotonic, time

from nonebot.adapters.onebot.v11 import MessageSegment

from .interaction_cleanup import InteractionCleanup


@dataclass
class Proposal:
    event: object
    group: object
    subject: str
    preview: str
    execute: object
    expires: float
    cleanup: InteractionCleanup
    cancel: object = None
    receipt: int = 0
    timer: object = None
    revise: object = None
    wall_expires: float = 0
    task_id: str = ""


_pending = {}
_seen = {}
_private_store = None
YES = {"确认", "确定", "好的", "好", "行", "可以", "同意", "开吧", "确定删掉", "确认执行",
       "就按这个来", "就按这个方案买吧", "就这样", "确定开局", "确认开局", "确认支付"}
NO = {"取消", "算了", "不行", "不要了", "先别", "先等等", "先别执行", "放弃", "取消操作", "算了，那个提醒留着吧"}


def scope(event):
    if _is_private_event(event):
        return event.self_id, None, event.user_id
    return event.self_id, getattr(event, "group_id", None), event.user_id


def claim(event, operation):
    """相同平台消息切换工具调用 ID 或并发投递时只接受一次。"""
    mid = getattr(event, "message_id", 0)
    if not mid:
        return False
    key = scope(event), mid, operation
    now = monotonic()
    if _seen.get(key, 0) > now:
        return False
    _seen[key] = now + 600
    if len(_seen) > 1024:
        for item, deadline in list(_seen.items()):
            if deadline <= now:
                del _seen[item]
    return True


async def send(group, event, text):
    if getattr(event, "group_id", None):
        return await group.send_msg(MessageSegment.text(text))
    return await group.send_private_msg(user_id=event.user_id, message=MessageSegment.text(text))


def _remove(key, proposal, *, abort=True):
    if _pending.get(key) is not proposal:
        return False
    del _pending[key]
    _delete_directory(proposal.group, proposal.event, key[1])
    if proposal.timer:
        proposal.timer.cancel()
    if abort and proposal.cancel:
        proposal.cancel()
    return True


def _expired(key, proposal):
    if _remove(key, proposal):
        asyncio.create_task(proposal.cleanup.clear())


def _authorization_key(event, subject):
    import hashlib
    identity = (*scope(event), event.message_id, subject)
    return hashlib.sha256(repr(identity).encode()).hexdigest()


def _directory_scope(event):
    group_id = 0 if _is_private_event(event) else (getattr(event, "group_id", None) or 0)
    return f"{event.self_id}:{group_id}:{event.user_id}"


def _is_private_event(event):
    return getattr(event, "message_type", None) == "private"


def _private_target_group(event):
    if not _is_private_event(event):
        return 0
    raw = getattr(event, "_private_target_group_id", None)
    if raw in (None, ""):
        raw = getattr(event, "group_id", None)
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return 0


def _proposal_key(event, subject):
    target_group = _private_target_group(event)
    if target_group:
        return scope(event), subject, target_group
    return scope(event), subject


def _pending_matches(event, plan, key=None):
    origin = getattr(plan, "event", None)
    if origin is None:
        if key and key[0] == scope(event):
            return True
        return False
    if _is_private_event(event):
        if not _is_private_event(origin):
            return False
        if (
            str(getattr(origin, "self_id", "")) != str(getattr(event, "self_id", ""))
            or int(getattr(origin, "user_id", 0) or 0) != int(getattr(event, "user_id", 0) or 0)
        ):
            return False
        event_group = _private_target_group(event)
        plan_group = _private_target_group(origin)
        return not event_group or event_group == plan_group
    return scope(origin) == scope(event)


def _get_private_store():
    global _private_store
    if _private_store is None:
        from .db import AIAssistantStateDatabase

        _private_store = AIAssistantStateDatabase()
    return _private_store


def _group_state_db(group, event):
    if _is_private_event(event) or not getattr(event, "group_id", None):
        return None
    db = getattr(group, "db", None)
    if db is None:
        return None
    required = (
        "get_service_state_entry",
        "upsert_service_state_entry",
        "delete_service_state_entry",
        "list_service_state_entries",
    )
    return db if all(hasattr(db, name) for name in required) else None


def _save_directory(group, event, subject, proposal):
    scope_key = _directory_scope(event)
    key = _authorization_key(event, subject)
    target_group = _private_target_group(event)
    payload = {
        "self_id": str(event.self_id),
        "group_id": 0 if _is_private_event(event) else int(getattr(event, "group_id", None) or 0),
        "user_id": int(event.user_id),
        "subject": str(subject)[:120],
        "receipt": int(proposal.receipt or 0),
        "request_message_id": int(getattr(event, "message_id", 0) or 0),
        "expires_at": float(proposal.wall_expires or 0),
        "task_id": str(proposal.task_id or ""),
    }
    if target_group:
        payload["target_group_id"] = target_group
    if _is_private_event(event):
        store = _get_private_store()
        for item in store.list_authorization_pending(scope_key):
            value = item.get("value") or {}
            if (
                item.get("entry_key") != key
                and value.get("subject") == payload["subject"]
                and int(value.get("target_group_id") or 0) == target_group
            ):
                store.delete_authorization_pending(item["entry_key"])
        store.save_authorization_pending(key, scope_key, payload, time())
        return
    db = _group_state_db(group, event)
    if db is not None:
        for item in db.list_service_state_entries("authorization", "pending"):
            value = item.get("value") if isinstance(item, dict) else None
            if not isinstance(value, dict):
                continue
            if (
                str(value.get("self_id")) == str(event.self_id)
                and int(value.get("group_id") or 0) == int(getattr(event, "group_id", None) or 0)
                and int(value.get("user_id") or 0) == int(event.user_id)
                and value.get("subject") == payload["subject"]
                and item.get("entry_key") != key
            ):
                db.delete_service_state_entry("authorization", "pending", item["entry_key"])
        db.upsert_service_state_entry("authorization", "pending", key, payload)
        return


def _delete_directory(group, event, subject):
    key = _authorization_key(event, subject)
    if _is_private_event(event):
        _get_private_store().delete_authorization_pending(key)
        return
    db = _group_state_db(group, event)
    if db is not None:
        db.delete_service_state_entry("authorization", "pending", key)


def _stored_directory(event, *, group=None):
    private = _is_private_event(event)
    group_id = 0 if private else int(getattr(event, "group_id", None) or 0)
    reply_id = getattr(getattr(event, "reply", None), "message_id", None)
    rows = []
    if private:
        rows = _get_private_store().list_authorization_pending(_directory_scope(event))
    elif group_id:
        if group is None:
            try:
                from .group import group_context_factory

                group = group_context_factory.get_group(group_id, self_id=getattr(event, "self_id", None))
            except Exception:
                group = None
        db = _group_state_db(group, event)
        if db is None:
            return []
        rows = db.list_service_state_entries("authorization", "pending")
    else:
        return []
    result = []
    for row in rows:
        value = row.get("value") if isinstance(row, dict) else None
        if not isinstance(value, dict):
            continue
        if (
            str(value.get("self_id")) != str(event.self_id)
            or int(value.get("group_id") or 0) != group_id
            or int(value.get("user_id") or 0) != int(event.user_id)
        ):
            continue
        if reply_id is not None and int(value.get("receipt") or 0) != int(reply_id):
            continue
        result.append(row)
    return result


def _delete_stored_directory(group, event, row):
    key = str(row.get("entry_key") or "")
    if not key:
        return
    if _is_private_event(event):
        _get_private_store().delete_authorization_pending(key)
        return
    db = _group_state_db(group, event)
    if db is not None:
        db.delete_service_state_entry("authorization", "pending", key)


def _authorization_consumed(group, event, subject):
    key = _authorization_key(event, subject)
    if _is_private_event(event):
        return _get_private_store().is_authorization_consumed(key)
    db = _group_state_db(group, event)
    if db is not None:
        return db.get_service_state_entry("authorization", "consumed", key) is True
    return False


def has_pending_notice(event, *, group=None):
    """内存闭包或重启后遗留目录存在时，确认消息都应交给授权层。"""
    return bool(candidates(event) or _stored_directory(event, group=group))


async def offer(group, event, subject, preview, execute, *, cancel=None, timeout=300, revise=None):
    if not claim(event, ("offer", subject)):
        if cancel:
            cancel()
        return {"success": False, "terminal": True, "message": "请求已处理或缺少原消息，未重复提交。"}
    db = getattr(group, "db", None)
    if _authorization_consumed(group, event, subject):
        if cancel:
            cancel()
        return {"success": False, "terminal": True, "message": "原请求已确认过，请核实原结果。需要再次办理时请重新发送请求。"}
    key = _proposal_key(event, subject)
    old = _pending.get(key)
    if old:
        _remove(key, old)
    cleanup = InteractionCleanup(group, event, bot=group if not getattr(event, "group_id", None) else None)
    from src.services._ai.model_requests import current_task_id, task_id_for_event
    task_id = current_task_id() or task_id_for_event("request", event)
    proposal = Proposal(
        event,
        group,
        subject,
        preview,
        execute,
        monotonic() + timeout,
        cleanup,
        cancel,
        wall_expires=time() + timeout,
        task_id=str(task_id or ""),
    )
    proposal.revise = revise
    _pending[key] = proposal
    proposal.timer = asyncio.get_running_loop().call_later(timeout, _expired, key, proposal)
    try:
        if old:
            await old.cleanup.clear()
        receipt = await send(group, event, f"待确认 · {subject}\n{preview}\n请在 {timeout} 秒内回复确认或取消。")
        cleanup.track(receipt)
        if _pending.get(key) is not proposal:
            await cleanup.clear()
        else:
            proposal.receipt = next(iter(cleanup.pending), 0)
            _save_directory(group, event, subject, proposal)
            from src.services._ai import task_state as _task_state
            requirement = ""
            try:
                requirement = event.get_message().extract_plain_text()
            except Exception:
                pass
            _task_state.update_task_state(
                proposal.task_id,
                context={"group_db": getattr(group, "db", None)},
                private=_is_private_event(event),
                requirement=str(requirement or preview)[:1000],
                goal=str(subject)[:800],
                status="waiting_confirmation",
                authorization={
                    "state": "pending",
                    "subject": str(subject)[:200],
                    "receipt": int(proposal.receipt or 0),
                    "expires_at": float(proposal.wall_expires or 0),
                },
            )
    except BaseException:
        _remove(key, proposal)
        raise
    return {"success": False, "pending": True, "terminal": True, "delivered": True,
            "message": "已发送预演，等待本人确认，尚未执行。"}


async def confirm(group, event, subject, preview, *, timeout=300):
    """多步交互在实际提交点等待，取消、替换和超时都不会放行。"""
    future = asyncio.get_running_loop().create_future()

    def resolve(value=False):
        if not future.done():
            future.set_result(value)

    async def accept():
        resolve(True)

    await offer(group, event, subject, preview, accept, timeout=timeout, cancel=resolve)
    try:
        return await future
    finally:
        key = _proposal_key(event, subject)
        current = _pending.get(key)
        if current and current.execute is accept:
            _remove(key, current)
            await current.cleanup.clear()


async def payment(group, event, subject, cost, detail, *, db=None):
    if not cost:
        return True
    ledger = db or group.db
    balance = ledger.get_balance(user_id=event.user_id, currency="points")
    if balance < cost:
        await send(group, event, f"积分不足，需要 {cost} 积分，当前 {balance}。")
        return False
    preview = f"{detail}\n由 {event.user_id} 支付 {cost} 积分，余额 {balance} → {balance-cost}。"
    if not await confirm(group, event, subject, preview):
        return False
    if ledger.get_balance(user_id=event.user_id, currency="points") < cost:
        await send(group, event, "余额已变化，积分不足，未扣款。")
        return False
    return True


def decision(event):
    message = event.get_message()
    if any(seg.type not in {"text", "at", "reply"} or (seg.type == "at" and str(seg.data.get("qq")) != str(event.self_id)) for seg in message):
        return ""
    text = re.sub(r"^雪豹[，, ]*", "", message.extract_plain_text().strip()).rstrip("！!。")
    return "yes" if text in YES else "no" if text in NO else ""


def candidates(event):
    reply = getattr(getattr(event, "reply", None), "message_id", None)
    return [(key, plan) for key, plan in list(_pending.items())
            if _pending_matches(event, plan, key) and (not reply or plan.receipt == reply)]


def pending_for_scope(event, limit=6):
    """当前发话人名下未过期待确认方案的检索目录，不执行也不暴露其他成员方案。"""
    now = monotonic()
    result = []
    active_directory_keys = set()
    for key, plan in list(_pending.items()):
        if not _pending_matches(event, plan, key):
            continue
        subject = key[1]
        try:
            active_directory_keys.add(_authorization_key(plan.event, plan.subject))
        except (AttributeError, TypeError):
            pass
        remaining = int(max(0, plan.expires - now))
        if not remaining:
            continue
        item = {
            "subject": str(plan.subject),
            "preview": str(plan.preview)[:240],
            "expires_in": remaining,
            "receipt": int(plan.receipt or 0),
            "state": "active",
            "actionable": True,
        }
        origin = getattr(plan, "event", None)
        if origin is not None and _private_target_group(origin):
            item["target_group_id"] = _private_target_group(origin)
        result.append(item)
        if len(result) >= max(1, int(limit)):
            return result
    try:
        stored = _stored_directory(event)
    except Exception:
        stored = []
    wall_now = time()
    for row in stored:
        entry_key = str(row.get("entry_key") or "")
        if not entry_key or entry_key in active_directory_keys:
            continue
        value = row.get("value") if isinstance(row, dict) else None
        if not isinstance(value, dict):
            continue
        expected_group = 0 if _is_private_event(event) else int(getattr(event, "group_id", 0) or 0)
        if int(value.get("group_id") or 0) != expected_group:
            continue
        try:
            expires_at = float(value.get("expires_at") or 0)
        except (TypeError, ValueError):
            expires_at = 0
        item = {
            "subject": str(value.get("subject") or "待确认方案")[:120],
            "preview": "该待确认方案来自此前进程，执行授权已失效，不会继续执行。",
            "expires_in": 0,
            "receipt": int(value.get("receipt") or 0),
            "state": "expired" if expires_at and expires_at <= wall_now else "stale",
            "stale": True,
            "actionable": False,
        }
        if int(value.get("target_group_id") or 0):
            item["target_group_id"] = int(value.get("target_group_id") or 0)
        result.append(item)
        if len(result) >= max(1, int(limit)):
            break
    return result


def _consume_authorization(plan):
    """只留原请求的防重标记，不保存回调、预演正文或可复用授权。"""
    key = _authorization_key(plan.event, plan.subject)
    if _is_private_event(plan.event):
        return _get_private_store().reserve_authorization_consumed(key, time())
    db = getattr(plan.group, "db", None)
    if getattr(plan.event, "group_id", None) and hasattr(db, "conn"):
        with db.conn:
            return db.conn.execute(
                "INSERT OR IGNORE INTO service_state_entries(service_name,scope,entry_key,value_json)"
                " VALUES ('authorization','consumed',?,'true')", (key,),
            ).rowcount == 1
    return True


async def respond(event, *, other_pending=False, group=None):
    action = decision(event)
    options = candidates(event)
    if not action:
        return False
    if not options:
        stale = _stored_directory(event, group=group)
        if not stale:
            return False
        if not claim(event, "stale-authorization"):
            return True
        for row in stale:
            _delete_stored_directory(group, event, row)
        if group is not None:
            await send(group, event, "之前的待确认方案已失效，请重新发起请求。")
        return True
    key, plan = options[0]
    if len(options) > 1 or other_pending and not getattr(event, "reply", None):
        await send(plan.group, event, "有多个待确认方案，请引用要处理的那条预演。")
        return True
    if plan.event.message_id == event.message_id or not claim(event, "decision"):
        return True
    expired = monotonic() >= plan.expires
    from src.services._ai import task_state as _task_state

    def _record_plan_state(**fields):
        _task_state.update_task_state(
            getattr(plan, "task_id", ""),
            context={"group_db": getattr(plan.group, "db", None)},
            private=_is_private_event(plan.event),
            **fields,
        )

    if not _remove(key, plan, abort=expired or action == "no"):
        return True
    try:
        if expired or action == "no":
            _record_plan_state(
                status="expired" if expired else "cancelled",
                authorization={"state": "expired" if expired else "cancelled"},
            )
            await send(plan.group, event, "方案已过期。" if expired else "已取消，未执行。")
        else:
            target_group = _private_target_group(plan.event)
            if target_group:
                try:
                    member = await plan.group.get_group_member_info(plan.event.user_id)
                except Exception:
                    member = None
                try:
                    verified = int((member or {}).get("user_id") or 0) == int(plan.event.user_id)
                except (AttributeError, TypeError, ValueError):
                    verified = False
                if not verified:
                    if plan.cancel:
                        plan.cancel()
                    _record_plan_state(
                        status="cancelled",
                        authorization={"state": "membership_invalid"},
                    )
                    await send(plan.group, event, "目标群成员资格已变化，未执行。")
                    return True
            try:
                accepted = _consume_authorization(plan)
            except Exception:
                if plan.cancel:
                    plan.cancel()
                _record_plan_state(authorization={"state": "verification_failed"})
                await send(plan.group, event, "暂时无法核对确认记录，本次未执行。")
                return True
            if not accepted:
                if plan.cancel:
                    plan.cancel()
                _record_plan_state(authorization={"state": "already_consumed"})
                await send(plan.group, event, "这份授权已经使用，请先核实原操作结果。")
                return True
            _record_plan_state(
                status="executing",
                authorization={"state": "confirmed", "confirmed_at": time()},
            )
            from src.services._ai.model_requests import task_scope
            with task_scope(plan.task_id):
                result = await plan.execute()
            _record_plan_state(
                status="delivered" if isinstance(result, dict) and result.get("delivered") else "completed",
                delivery={
                    "authorized": True,
                    "complete": bool(isinstance(result, dict) and result.get("success")),
                    "sent": bool(isinstance(result, dict) and result.get("delivered")),
                },
            )
            if isinstance(result, dict) and not result.get("delivered") and result.get("message"):
                await send(plan.group, event, result["message"])
    except Exception:
        _record_plan_state(status="failed", authorization={"state": "failed"})
        await send(plan.group, event, "未能核实执行结果，请先查询状态，勿重复提交。")
        raise
    finally:
        if getattr(event, "group_id", None):
            await plan.cleanup.consume(event, purpose="control")
        else:
            await plan.cleanup.clear()
    return True
