"""画图后台任务：先确认、持续跟踪同一上游任务、完成后回复原请求。"""

import asyncio
from contextvars import ContextVar
import hashlib
import time

import aiohttp
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.services._ai.model_requests import detached_model_run
from src.support.tool_delivery import capture_delivery

from .runtime_stats import (
    estimate_call,
    image_variant,
    progress_estimate,
    record_delivery,
)

_current_job = ContextVar('xuebao_image_job', default=None)
_workers = {}
IMAGE_JOB_MAX_WAIT_SECONDS = 1800


def current_image_job():
    return _current_job.get()


class ImageJob:
    def __init__(self, group, job_id, data):
        self.group, self.job_id, self.data = group, job_id, dict(data)
        self.data.setdefault("started_at", time.time())
        self.data.setdefault("variant", image_variant())
        self.data.setdefault(
            "deadline",
            float(self.data["started_at"]) + IMAGE_JOB_MAX_WAIT_SECONDS,
        )

    def update(self, **values):
        self.data.update(values, updated_at=time.time())
        self.group.db.upsert_service_state_entry('vision', 'image_jobs', self.job_id, self.data)

    async def send(self, text='', *, image=None, acknowledgement=False):
        source = int(self.data.get('message_id') or 0) if self.data.get('autonomous') else (0 if acknowledgement else int(self.data.get('ack_id') or 0))
        if self.data.get('autonomous'):
            import nonebot
            bot = nonebot.get_bot(str(self.data['self_id']))
            original = await bot.get_msg(message_id=source)
            if (not original or int(original.get('message_id') or 0) != source
                    or int(original.get('group_id') or 0) != int(self.group.group_id)
                    or int((original.get('sender') or {}).get('user_id') or 0) != self.data['user_id']):
                raise RuntimeError('原引用消息不可用，放弃发送')
        message = Message(MessageSegment.reply(source)) if source else Message(MessageSegment.at(self.data['user_id']))
        if text: message += MessageSegment.text(text)
        if image is not None: message += MessageSegment.image(image)
        with detached_model_run(task_id=self.data.get("task_id") or None):
            return await self.group.send_msg(message)

    def refund(self):
        amount = self.group.db.refund_points_cost(user_id=self.data['user_id'], idempotency_key=self.data['charge_key'])
        self.update(points_refunded=amount)
        return amount

    async def fail(self, error):
        print(f'[后台画图] 任务失败: job={self.job_id}, error={error}')
        try:
            amount = self.refund()
            message = f'这张图未能完成，已退回 {amount} 积分。' if amount else '这张图未能完成，未确认积分退回，请联系管理员。'
        except Exception as exc:
            print(f'[后台画图] 退分失败: {exc}')
            message = '这张图未能完成，积分退回失败，请联系管理员。'
        self.update(status='failed', notification=message, notify_pending=True, request_text='')
        await self.notify()

    async def expire(self):
        print(f'[后台画图] 超过等待上限: job={self.job_id}')
        try:
            amount = self.refund()
            if amount:
                message = (
                    f'画图已超过 30 分钟等待上限，已停止本地追踪并退回 {amount} 积分；'
                    '上游任务状态无法确认。'
                )
            else:
                message = (
                    '画图已超过 30 分钟等待上限，已停止本地追踪；'
                    '没有可退回的机器人积分，上游任务状态无法确认。'
                )
        except Exception as exc:
            print(f'[后台画图] 超时退分失败: {exc}')
            message = (
                '画图已超过 30 分钟等待上限，已停止本地追踪；'
                '积分退回失败，请联系管理员。上游任务状态无法确认。'
            )
        self.update(
            status='timed_out',
            notification=message,
            notify_pending=True,
            request_text='',
            timed_out_at=time.time(),
        )
        await self.notify()

    async def notify(self):
        try:
            receipt = await self.send(self.data['notification'])
            from src.services._ai.message_bridge import _extract_message_id
            self.update(notify_pending=False, result_message_id=_extract_message_id(receipt))
            try:
                from src.services._ai.conversation_state import get_conversation_state
                state = get_conversation_state(self.group, self.data['self_id'])
                state.complete({'message_id': self.data['message_id'], 'user_id': self.data['user_id'], 'text': '绘画请求'},
                               reply=self.data['notification'], response_id=_extract_message_id(receipt), sent=True)
            except Exception as exc:
                print(f'[后台画图] 失败通知已发送，记忆记录失败: {exc}')
            return receipt
        except Exception as exc:
            print(f'[后台画图] 通知暂未送达，保留到重连: {exc}')


async def _work(job, generate):
    token = _current_job.set(job)
    try:
        with detached_model_run(task_id=job.data.get("task_id") or None), capture_delivery():
            if job.data.get('image_url'):
                ok, image_url = True, job.data['image_url']
            else:
                ok, image_url = await generate(job.data['prompt'])
            deadline = float(job.data.get('deadline') or 0)
            if deadline and time.time() >= deadline:
                await job.expire()
                return
            if not ok:
                await job.fail(image_url)
                return
            job.update(status='ready', image_url=image_url, generation_finished_at=time.time())
            delivery_started = time.time()
            try:
                image = await download_generated_image(image_url)
                # 发送前先持久化 delivering：进程若在发送后崩溃，恢复时不会把 ready 再交付一次。
                job.update(status='delivering', delivery_started_at=delivery_started)
                receipt = await job.send(image=image)
            except BaseException:
                _record_job_delivery(job, time.time() - delivery_started, outcome="failure")
                raise
            from src.services._ai.message_bridge import _extract_message_id
            request_text = job.data.get('request_text')
            delivery_seconds = round(time.time() - delivery_started, 3)
            _record_job_delivery(job, delivery_seconds, outcome="success")
            try:
                job.update(
                    status='succeeded',
                    prompt='',
                    request_text='',
                    notify_pending=False,
                    result_message_id=_extract_message_id(receipt),
                    delivered_at=time.time(),
                    delivery_seconds=delivery_seconds,
                )
            except Exception as exc:
                # 图片已经真实发出，不能因为状态写入失败进入失败退款或重复发送分支。
                print(f'[后台画图] 已发送，成功状态持久化失败: {exc}')
            try:
                from src.services._ai.conversation_state import get_conversation_state
                state = get_conversation_state(job.group, job.data['self_id'])
                state.complete_media(message_id=job.data['message_id'], user_id=job.data['user_id'],
                                     request=request_text, kind='绘画',
                                     reply='图片已生成并发送。', response_id=job.data['result_message_id'])
            except Exception as exc:
                print(f'[后台画图] 已发送，结果记忆失败: {exc}')
            try:
                from src.services._ai.message_bridge import record_group_media_output
                record_group_media_output(
                    job.group.group_id,
                    text='绘画结果',
                    image_bytes_list=[image],
                    message_result=receipt,
                    self_id=job.data.get('self_id'),
                )
            except Exception as exc:
                print(f'[后台画图] 已发送，图片缓存失败: {exc}')
    except asyncio.CancelledError:
        # 已拿到 task_id 的作业继续在上游运行；重启后跟踪同一 ID，不重新生成。
        if job.data.get('status') == 'submitting' and not job.data.get('provider_task_id'):
            try:
                amount = job.refund()
                job.update(status='failed', notification=f'绘画提交中断，已退回 {amount} 积分。', notify_pending=True)
            except Exception as exc:
                print(f'[后台画图] 中断退分失败: {exc}')
        raise
    except Exception as exc:
        await job.fail(exc)
    finally:
        _current_job.reset(token)


def _record_job_delivery(job, elapsed, *, outcome):
    model = str(job.data.get("provider_model") or "")
    if not model:
        return
    try:
        record_delivery(
            model,
            "image_generation",
            elapsed,
            variant=str(job.data.get("variant") or image_variant()),
            outcome=outcome,
        )
    except Exception as exc:
        print(f'[后台画图] 交付耗时记录失败: {exc}')


def image_job_progress(job_id, data):
    data = dict(data or {})
    now = time.time()
    started_at = float(data.get("started_at") or now)
    elapsed = max(0.0, now - started_at)
    provider_model = str(data.get("provider_model") or "")
    variant = str(data.get("variant") or image_variant())
    estimate = estimate_call(
        provider_model or "unknown",
        "image_generation",
        cold_start=600,
        maximum=IMAGE_JOB_MAX_WAIT_SECONDS,
        variant=variant,
        fallback_any=variant.startswith("size=unknown"),
    )
    progress = progress_estimate(estimate, elapsed)
    deadline = float(data.get("deadline") or 0)
    status = str(data.get("status") or "")
    terminal = status in {"succeeded", "failed", "timed_out", "delivery_unknown"}
    return {
        "job_id": str(job_id or ""),
        "status": status,
        "provider_status": data.get("provider_status"),
        "provider_model": provider_model,
        "variant": variant,
        "elapsed_seconds": round(elapsed, 1),
        "samples": progress["samples"],
        "estimate_known": progress["known"],
        "estimate_reliable": progress["reliable"],
        "estimate_status": "finished" if terminal else progress["status"],
        "estimate_note": "" if terminal else progress["note"],
        "expected_total_seconds": (
            {"low": estimate["low"], "high": estimate["high"]}
            if estimate.get("known")
            else None
        ),
        "remaining_estimate": None if terminal else progress["remaining"],
        "remaining_unknown": bool(progress["remaining_unknown"] and not terminal),
        "over_expected": bool(progress["over_expected"] and not terminal),
        "deadline": deadline or None,
        "deadline_remaining_seconds": (
            round(max(0.0, deadline - now), 1) if deadline and not terminal else 0.0
        ),
        "delivery_seconds": data.get("delivery_seconds"),
    }


def _launch(job, generate):
    key = (job.data['self_id'], job.group.group_id, job.job_id)
    previous = _workers.get(key)
    if previous is not None and not previous.done(): return
    task = asyncio.create_task(_work(job, generate), name=f'image_job_{job.job_id}')
    _workers[key] = task
    def finished(task):
        if _workers.get(key) is task: _workers.pop(key, None)
        if not task.cancelled() and task.exception(): print(f'[后台画图] 任务结束异常: {task.exception()}')
    task.add_done_callback(finished)


async def download_generated_image(image_url):
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60)) as session:
        async with session.get(image_url) as response:
            response.raise_for_status()
            return await response.read()


async def submit_image_job(
    group,
    *,
    user_id,
    self_id,
    message_id,
    prompt,
    charge_key,
    generate,
    submission=None,
    request_text='',
    variant='',
):
    if not str(prompt).strip():
        raise ValueError('未提供图片描述')
    job_id = hashlib.sha256(charge_key.encode()).hexdigest()[:32]
    existing = group.db.get_service_state_entry('vision', 'image_jobs', job_id)
    if isinstance(existing, dict):
        pending = existing.get('status') in {
            'queued', 'submitting', 'running', 'ready', 'delivering',
        }
        ordinary_chat = submission is not None
        return {
            'success': True,
            'delivered': False if ordinary_chat else not pending,
            'pending': pending,
            'delivery_kind': 'pending' if pending else str(existing.get('status') or ''),
            'message': '' if ordinary_chat else '这笔绘画请求已经处理，不重复生成或扣分。',
            'job_id': job_id,
            'data': image_job_progress(job_id, existing),
        }
    from src.services._ai.model_requests import (
        current_model_run,
        current_task_id,
        task_id_for_message,
    )
    run = current_model_run()
    now = time.time()
    job = ImageJob(group, job_id, dict(
        user_id=int(user_id),
        self_id=int(self_id),
        message_id=int(message_id or 0),
        prompt=str(prompt),
        request_text=str(request_text or getattr(run, 'text', '') or prompt)[:1000],
        charge_key=charge_key,
        status='queued',
        autonomous=bool(getattr(run, 'quote_message_id', None)),
        started_at=now,
        deadline=now + IMAGE_JOB_MAX_WAIT_SECONDS,
        ack_id=int(message_id or 0),
        variant=str(variant or image_variant()),
        catalog_refresh_used=bool(getattr(run, 'catalog_refresh_used', False)),
        task_id=str(
            current_task_id()
            or task_id_for_message(
                "vision",
                self_id=self_id,
                group_id=group.group_id,
                user_id=user_id,
                message_id=message_id,
            )
            or ""
        ),
    ))
    job.update()
    ordinary_chat = submission is not None
    try:
        if not ordinary_chat:
            receipt = await job.send("绘画任务已接收。", acknowledgement=True)
            from src.services._ai.message_bridge import _extract_message_id
            ack_id = _extract_message_id(receipt)
            job.update(ack_id=ack_id)
        else:
            submission["submitted"] = True
    except BaseException:
        job.update(status="failed", notify_pending=False)
        raise
    _launch(job, generate)
    data = image_job_progress(job_id, job.data)
    if ordinary_chat:
        return {
            'success': True,
            'delivered': False,
            'pending': True,
            'delivery_kind': 'pending',
            'message': '',
            'job_id': job_id,
            'data': data,
        }
    return {
        'success': True,
        'delivered': True,
        'pending': True,
        'delivery_kind': 'pending',
        'message': '绘画任务已接收，仍在生成，尚未发送成图；完成后回复原请求。',
        'job_id': job_id,
        'data': data,
    }


def get_image_job_progress(*, self_id, group_id, user_id=0, message_id=0, job_id=""):
    if job_id:
        key = (int(self_id), int(group_id), str(job_id))
        task = _workers.get(key)
        # 作业数据以数据库为准，工作协程只用于确认是否仍在本地跟踪。
        try:
            from src.support.group import GroupManager
            group = GroupManager.get_group(group_id, self_id=self_id)
            data = group.db.get_service_state_entry("vision", "image_jobs", str(job_id))
        except Exception:
            data = None
        if not isinstance(data, dict):
            return None
        return dict(
            data,
            job_id=str(job_id),
            locally_tracked=bool(task and not task.done()),
        )
    try:
        from src.support.group import GroupManager
        group = GroupManager.get_group(group_id, self_id=self_id)
        rows = group.db.list_service_state_entries("vision", "image_jobs")
    except Exception:
        return None
    for row in reversed(rows):
        data = row.get("value")
        if not isinstance(data, dict):
            continue
        same_message = message_id and int(data.get("message_id") or 0) == int(message_id or 0)
        same_user = user_id and int(data.get("user_id") or 0) == int(user_id or 0)
        if same_message or (not message_id and same_user):
            return dict(data, job_id=row.get("entry_key"))
    return None


async def restore_image_jobs(bot, manager, group_ids):
    from src.support.core import Services
    for group_id in group_ids:
        group = manager.get_group(group_id, self_id=bot.self_id)
        for row in group.db.list_service_state_entries('vision', 'image_jobs'):
            data = row['value']
            if not isinstance(data, dict) or int(data.get('self_id') or 0) != int(bot.self_id): continue
            job = ImageJob(group, row['entry_key'], data)
            if data.get('notify_pending'):
                await job.notify()
            elif (
                data.get('status') in {'queued', 'submitting', 'running', 'ready'}
                and float(job.data.get('deadline') or 0) <= time.time()
            ):
                await job.expire()
            elif data.get('status') in {'queued', 'running', 'ready'}:
                service = await manager.get_service(group_id, Services.Vision, self_id=bot.self_id)
                _launch(job, service._generate_image_api)
            elif data.get('status') == 'delivering':
                # 发送前已持久化 delivering：结果无法确认时既不重复发送，也不误退款。
                job.update(
                    status='delivery_unknown',
                    notification='图片可能已经发送，为避免重复不再重发；请核对群内是否已收到。',
                    notify_pending=True,
                    request_text='',
                )
                await job.notify()
            elif data.get('status') == 'submitting':
                await job.fail('上次提交中断，无法确认上游任务，禁止重复提交')


async def stop_image_jobs():
    tasks = list(_workers.values())
    for task in tasks: task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
