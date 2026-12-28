"""经本人确认的单次经营。只接受程序签发的任务，不注册为模型工具。"""

from dataclasses import asdict
from datetime import datetime
import re
from types import SimpleNamespace

from src.support.core import Services
from src.support.timezone import BOT_TIMEZONE
from ._farm_plan import Step, preview, COMMANDS
from ._schedule.policy import check_quota, claim_once


def batch(snapshot):
    return [[p.slot, p.plant.plant_id, p.harvest_count, p.mature_at]
            for p in snapshot.plots if p.plant and not p.withered]


def due_time(text, plots, now):
    from .local_interactions import reminder_time
    if re.search("每天|每日|每周|每隔|循环|定期|每次|一直自动", text):
        raise ValueError("农场经营只能预约一次，不能循环执行。")
    delay = re.search(r"(\d+)\s*(秒|分钟|小时)后", text)
    clock = re.search(r"(今天|明天|明晚|后天)(上午|下午|中午|晚上|早上)?[一二三四五六七八九十两\d]+点(?:半|\d+分)?", text)
    if delay:
        target = now + int(delay[1]) * {"秒": 1, "分钟": 60, "小时": 3600}[delay[2]]
    elif clock and (parsed := reminder_time(clock[0])):
        target = int(datetime.strptime(parsed["time"], "%Y-%m-%d %H:%M").replace(tzinfo=BOT_TIMEZONE).timestamp())
    elif re.search(r"等.*熟|熟(?:了|后|的时候|时).*收|成熟.*自动", text):
        if not plots or not all(p[3] for p in plots):
            raise ValueError("目前没有可推算成熟时间的作物。")
        target = max(p[3] for p in plots)
    elif re.search(r"定时|预约|到时候|明天|今晚|后天|稍后|\d+[:：]\d+|[点时]钟|小时后|分钟后", text):
        raise ValueError("请说明这一次执行的具体时间，或者指定等作物全部成熟。")
    else:
        return None
    if target <= now:
        raise ValueError("指定的时间已到，请确认是否要现在办理。")
    return ((target + 59) // 60) * 60


def local_time(due):
    return datetime.fromtimestamp(due, BOT_TIMEZONE).strftime("%Y-%m-%d %H:%M")


async def schedule_once(event, session, plan):
    from .registry import service_manager
    from ._ai.model_requests import task_id_for_message
    service = await service_manager.get_service(event.group_id, Services.Schedule, self_id=event.self_id)
    if not service.enabled:
        return "本群定时服务未开启，未预约农场操作。"
    due = local_time(session.due)
    uid = event.user_id
    error, record = await check_quota(service, uid, "once", due)
    if error:
        return error
    key = f"farm_{event.self_id}_{event.group_id}_{uid}_{session.request_id}"
    if service.group.db.get_scheduled_tool_job(key):
        return "这次预约已经登记，不会重复创建。"
    data = {"steps": [asdict(s) for s in plan.steps], "summary": plan.summary(),
            "plots": session.plots, "due": session.due}
    task_id = task_id_for_message(
        "chat",
        self_id=event.self_id,
        group_id=event.group_id,
        user_id=uid,
        message_id=session.request_id,
    ) or ""
    context_snapshot = {
        "self_id": event.self_id,
        "message_id": session.request_id,
        "task_id": task_id,
    }
    task = service._task_store.create_tool_job(
        job_id=key, creator_user_id=uid, task_name=f"一次性农场经营 {due}",
        task_type="once", schedule=due, tool_name="farm_once", tool_args=data,
        context_snapshot=context_snapshot,
        delivery_mode="self_output", risk_level="confirmed",
    )
    from ._ai.task_state import update_task_state
    update_task_state(
        task_id,
        context={"group_db": service.group.db},
        status="scheduled",
        goal="到期执行一次性农场方案",
        authorization={
            "state": "confirmed",
            "scheduled_job_id": task["job_id"],
            "scheduled_due": due,
        },
        delivery={"complete": False, "sent": False, "scheduled": True},
    )
    record(task["task_id"])
    return f"已预约 {due} 执行一次农场方案，到时会复核地块与费用。"


async def execute_once(job, manager, db):
    from .farm import _locks, _key, _Session, Engine
    import asyncio
    args = job["tool_args"]
    ctx = job["context_snapshot"]
    event = SimpleNamespace(scheduled=True, self_id=int(ctx["self_id"]), group_id=job["group_id"],
                            user_id=job["creator_user_id"], message_id=int(ctx["message_id"]))
    if job["task_type"] != "once" or job["risk_level"] != "confirmed" or not event.message_id:
        raise ValueError("农场预约授权无效。")
    farm = await manager.get_service(event.group_id, Services.Farm, self_id=event.self_id)
    async with _locks.setdefault(_key(event), asyncio.Lock()):
        current = db.get_scheduled_tool_job(job["job_id"])
        if current != job or not current["enabled"]:
            return
        engine, who = await farm._engine(event)
        now = engine.clock()
        if now < args["due"]:
            return
        reason = ""
        steps = [Step(**step) for step in args["steps"]]
        if now > args["due"] + 1800:
            reason = "已错过 30 分钟执行窗口。"
        elif not all(farm._allowed(COMMANDS[s.action][1]) for s in steps):
            reason = "农场权限或功能开关已变化。"
        elif batch(await engine.snapshot(who)) != args["plots"]:
            reason = "作物批次或成熟时间已变化。"
        else:
            try:
                plan = await preview(engine, who, "农场玩家", steps, now)
                if plan.summary() != args["summary"]:
                    reason = "数量或费用与已确认方案不一致。"
            except ValueError as exc:
                reason = str(exc)
        # 只有仍生效的原任务能获得本次执行权。重复回调不得重复消费授权。
        from ._memory.runtime import limit_farm_history
        limit_farm_history(db, event.self_id, event.user_id)
        if not claim_once(db, job):
            return
        if reason:
            from ._ai.task_state import update_task_state
            update_task_state(
                ctx.get("task_id"),
                context={"group_db": db},
                status="failed",
                scheduled_job_id=str(job.get("job_id") or ""),
                delivery={"complete": False, "sent": False, "scheduled": True},
            )
            db.record_scheduled_tool_run(job_id=job["job_id"], status="failed",
                                         result={"success": False}, error_text=reason)
            try:
                await farm.group.send_msg(f"预约的农场方案未执行。{reason}", at_user_id=event.user_id)
            except Exception:
                import logging
                logging.getLogger(__name__).warning("农场预约未执行的通知发送失败")
            return
        else:
            session = _Session(display="农场玩家", request_id=event.message_id)
            result = await farm._execute(event, Engine(engine.store, engine.catalogue, lambda: now),
                                who, plan.steps, session, plan)
            if not isinstance(result, dict) or not result.get("success"):
                reason = (result or {}).get("message", "执行结果待核实。") if isinstance(result, dict) else "执行结果待核实。"
        from ._ai.task_state import update_task_state
        update_task_state(
            ctx.get("task_id"),
            context={"group_db": db},
            status="failed" if reason else "delivered",
            scheduled_job_id=str(job.get("job_id") or ""),
            delivery={
                "complete": not bool(reason),
                "sent": not bool(reason),
                "scheduled": True,
            },
        )
        db.record_scheduled_tool_run(job_id=job["job_id"], status="failed" if reason else "succeeded",
                                     result={"success": not reason}, error_text=reason)
