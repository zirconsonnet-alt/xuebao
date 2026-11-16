"""画图后台任务：先确认、持续跟踪同一上游任务、完成后回复原请求。"""

import asyncio
from contextvars import ContextVar
import hashlib
import time

import aiohttp
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.services._ai.model_requests import detached_model_run
from src.support.tool_delivery import capture_delivery


_current_job = ContextVar('xuebao_image_job', default=None)
_workers = {}


def current_image_job():
    return _current_job.get()


class ImageJob:
    def __init__(self, group, job_id, data):
        self.group, self.job_id, self.data = group, job_id, dict(data)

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
        with detached_model_run():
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
        self.update(status='failed', notification=message, notify_pending=True)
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
        with detached_model_run(), capture_delivery():
            if job.data.get('image_url'):
                ok, image_url = True, job.data['image_url']
            else:
                ok, image_url = await generate(job.data['prompt'])
            if not ok:
                await job.fail(image_url)
                return
            job.update(status='ready', image_url=image_url)
            image = await download_generated_image(image_url)
            receipt = await job.send(image=image)
            from src.services._ai.message_bridge import _extract_message_id
            job.update(status='succeeded', prompt='', notify_pending=False, result_message_id=_extract_message_id(receipt))
            try:
                from src.services._ai.message_bridge import record_group_media_output, _extract_message_id
                record_group_media_output(job.group.group_id, text='绘画结果', image_bytes_list=[image], message_result=receipt)
                from src.services._ai.conversation_state import get_conversation_state
                state = get_conversation_state(job.group, job.data['self_id'])
                record = {'message_id': job.data['message_id'], 'user_id': job.data['user_id'], 'text': '绘画请求'}
                state.complete(record, reply='图片已生成并发送。', response_id=_extract_message_id(receipt), sent=True)
            except Exception as exc:
                print(f'[后台画图] 已发送，结果记忆失败: {exc}')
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


async def submit_image_job(group, *, user_id, self_id, message_id, prompt, charge_key, generate, submission=None):
    if not str(prompt).strip():
        raise ValueError('未提供图片描述')
    job_id = hashlib.sha256(charge_key.encode()).hexdigest()[:32]
    existing = group.db.get_service_state_entry('vision', 'image_jobs', job_id)
    if isinstance(existing, dict):
        return {'success': True, 'delivered': True, 'pending': existing['status'] in {'queued', 'submitting', 'running', 'ready'}, 'message': '这笔绘画请求已经接收，不重复生成或扣分。', 'job_id': job_id}
    from src.services._ai.model_requests import current_model_run
    run = current_model_run()
    job = ImageJob(group, job_id, dict(user_id=int(user_id), self_id=int(self_id), message_id=int(message_id or 0), prompt=str(prompt), charge_key=charge_key, status='queued', autonomous=bool(getattr(run, 'quote_message_id', None))))
    job.update()
    try:
        if submission is None or not submission.get('ack_sent'):
            receipt = await job.send('收到，正在画。画好后会回复这条消息。', acknowledgement=True)
            from src.services._ai.message_bridge import _extract_message_id
            ack_id = _extract_message_id(receipt)
            job.update(ack_id=ack_id)
            if submission is not None: submission.update(ack_sent=True, ack_id=ack_id)
        elif submission.get('ack_id'):
            job.update(ack_id=submission['ack_id'])
    except BaseException:
        job.update(status='failed', notify_pending=False)
        raise
    _launch(job, generate)
    return {'success': True, 'delivered': True, 'pending': True, 'delivery_kind': 'acknowledgement', 'message': '绘画任务已接收，仍在生成，尚未发送成图；完成后引用确认消息发送。', 'job_id': job_id}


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
            elif data.get('status') in {'queued', 'running', 'ready'}:
                service = await manager.get_service(group_id, Services.Vision, self_id=bot.self_id)
                _launch(job, service._generate_image_api)
            elif data.get('status') == 'submitting':
                await job.fail('上次提交中断，无法确认上游任务，禁止重复提交')


async def stop_image_jobs():
    tasks = list(_workers.values())
    for task in tasks: task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
