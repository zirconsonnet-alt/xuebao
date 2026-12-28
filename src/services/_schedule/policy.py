"""所有群定时入口共同使用创建者身份、群配额和投递队列。"""

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta

from src.support.timezone import BOT_TIMEZONE


async def role(group, uid):
    try:
        return (await group.get_group_member_info(int(uid))).get("role")
    except Exception:
        return None


def quota_error(tasks, uid, kind, schedule, *, privileged, created, now, editing=None, enabled=True):
    current = []
    for key, task in tasks.items():
        if key == editing or not task.get("creator_user_id"):
            continue
        if task["task_type"] == "once" and task["schedule"] < now.strftime("%Y-%m-%d %H:%M"):
            continue
        current.append(task)
    if kind != "once":
        if not privileged:
            return "群内普通成员仅可创建一次性任务。"
        if enabled and sum(t["task_type"] != "once" and t.get("enabled", True) for t in current) >= 10:
            return "本群管理员的有效周期任务已达 10 个。"
        return ""
    if privileged:
        return ""
    when = datetime.strptime(schedule, "%Y-%m-%d %H:%M")
    if not now < when <= now + timedelta(days=7):
        return "普通成员只能预约未来 7 天内的任务。"
    if editing is None and created >= 5:
        return "你今天在本群已创建 5 个任务。"
    ordinary = [t for t in current if t["task_type"] == "once" and not t.get("creator_admin")]
    mine = [t for t in ordinary if int(t["creator_user_id"]) == int(uid)]
    if any(t["schedule"][:16] == schedule[:16] for t in mine):
        return "你在本群这一分钟已有任务。"
    if len(mine) >= 3:
        return "每人在本群最多保留 3 个任务，暂停任务也计入。"
    if len(ordinary) >= 30:
        return "本群普通成员任务已达 30 个。"
    return ""


async def check_quota(service, uid, kind, schedule, *, editing=None, enabled=True):
    if not uid:
        return "无法核实任务创建者。", None
    privileged = await role(service.group, uid) in {"admin", "owner"}
    now = datetime.now(BOT_TIMEZONE).replace(tzinfo=None)
    key = str(uid)
    day = now.date().isoformat()
    usage = service.get_state_entry("daily_creations", key) or {}
    count = int(usage.get("count", 0)) if usage.get("day") == day else 0
    tasks = service._list_scheduler_tasks()
    for task_id, row in tasks.items():
        if row.get("creator_user_id"):
            row["creator_admin"] = bool(service.get_state_entry("schedule_admin", task_id))
    error = quota_error(tasks, uid, kind, schedule, privileged=privileged, created=count,
                        now=now, editing=editing, enabled=enabled)

    def record(task_id):
        service.put_state_entry("schedule_admin", task_id, privileged)
        if not privileged and editing is None:
            service.put_state_entry("daily_creations", key, {"day": day, "count": count + 1})

    return error, record


_locks = defaultdict(asyncio.Lock)


async def notify(group, message, **kwargs):
    # 只排队发送已确定的结果，不从这里重新触发业务。
    async with _locks[group.group_id]:
        db = group.db
        while True:
            now = datetime.now(BOT_TIMEZONE)
            key = now.strftime("%Y%m%d%H%M")
            usage = db.get_service_state_entry("schedule", "notifications", "current") or {}
            sent = usage.get("count", 0) if usage.get("minute") == key else 0
            if sent < 3:
                db.upsert_service_state_entry("schedule", "notifications", "current",
                                              {"minute": key, "count": sent + 1})
                return await group.send_msg(message, **kwargs)
            await asyncio.sleep(60 - now.second)


def claim_once(db, job):
    """在同一写事务内复核持久化快照并领取唯一执行权。"""
    if job.get("task_type") != "once" or not job.get("enabled"):
        return False
    with db.conn:
        db.conn.execute("BEGIN IMMEDIATE")
        current = db.get_scheduled_tool_job(job["job_id"])
        if current != job:
            return False
        return db.conn.execute(
            "UPDATE scheduled_tool_jobs SET enabled=0, last_status='running' "
            "WHERE job_id=? AND enabled=1 AND task_type='once'", (job["job_id"],)
        ).rowcount == 1


async def deliver_reminder(group, callback_id, message):
    from src.support.core import Services
    from src.support.scheduled_tasks import upsert_runtime_task
    rows = group.db.list_service_state_entries(Services.Schedule.value, "scheduler")
    task = next((r["value"] for r in rows if r["value"].get("callback_id") == callback_id), None)
    if not task or (task.get("message") and task["message"] != message):
        return
    if task.get("task_type") == "once":
        # 调度器在调用前先关闭单次任务，因此另以任务和时间共同防重。
        with group.db.conn:
            group.db.conn.execute("BEGIN IMMEDIATE")
            current = group.db.get_service_state_entry(Services.Schedule.value, "scheduler", task["task_id"])
            if current != task:
                return
            key = (Services.Schedule.value, "message_fired", task["task_id"])
            if group.db.get_service_state_entry(*key) == task["schedule"]:
                return
            group.db.upsert_service_state_entry(*key, task["schedule"])
    elif task.get("enabled") is False:
        return
    if task and task.get("task_type") != "once" and task.get("creator_user_id"):
        member_role = await role(group, task["creator_user_id"])
        if member_role not in ("admin", "owner"):
            if member_role == "member":
                task["enabled"] = False
                group.db.upsert_service_state_entry(Services.Schedule.value, "scheduler", task["task_id"], task)
                upsert_runtime_task(**{k: task[k] for k in ("task_id", "task_type", "schedule", "callback_id",
                                                           "enabled", "group_id", "description", "message")})
            return
    await notify(group, f"⏰ 定时提醒：\n{message}")

async def audit_periodic(service):
    """仅暂停能核实创建者为普通成员的周期任务。未知归属留给管理员核查。"""
    rows = service._list_scheduler_tasks()
    report = {"paused": [], "unknown": [], "privileged": []}
    roles = {}
    for key, task in rows.items():
        if task.get("task_type") not in ("daily", "weekly") or not task.get("enabled", True):
            continue
        uid = task.get("creator_user_id")
        if uid and uid not in roles:
            roles[uid] = await role(service.group, uid)
        current = roles.get(uid)
        if current in ("owner", "admin"):
            report["privileged"].append(key)
        elif current != "member":
            report["unknown"].append(key)
        elif service._list_scheduler_tasks().get(key) == task:
            if task.get("task_kind") == "tool":
                service._set_tool_job_enabled(key, False)
            else:
                service._task_store.upsert_task(
                    task_id=key, task_type=task["task_type"], schedule=task["schedule"], enabled=False,
                    description=task.get("description", ""), callback_id=task["callback_id"],
                    message=service._extract_task_message(task))
            report["paused"].append(key)
            service.put_state_entry("suspended_periodic", key, {"creator_user_id": uid, "reason": "member"})
    return report
