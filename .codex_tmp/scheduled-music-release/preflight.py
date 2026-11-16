import asyncio
from datetime import datetime, timedelta
import importlib
import json
import bot
from src.support.ai import config, get_llm_upstream_context
from src.support.core import Services, tool_registry
from src.support.timezone import BOT_TIMEZONE
from src.services.registry import service_manager
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
from src.services._ai.tool_runtime import AIAssistantToolRuntimeMixin
from src.services._schedule.executor import restore_scheduled_tool_jobs_to_runtime
from src.services.reminder import get_reminder_scheduled_task_manager


class Probe(AIAssistantDialogRuntimeMixin, AIAssistantApiRuntimeMixin, AIAssistantToolRuntimeMixin):
    model = config.model
    temperature = 0.5
    tools_enable = True
    tarot_enable = True
    memes_enable = False
    thinking_enable = False
    def __init__(self):
        self.msg_list = [{'role': 'system', 'content': '你是雪豹。用户要延迟点歌时，只搜索并创建一次定时任务，不要立即播放。搜索后使用真实歌曲ID。任务创建成功后简短确认即可，不要重复创建。'}, {'role': 'user', 'content': '2分钟后给我播放倉本裕基的 Successful Navigation。'}]
    def _get_client_for_model(self, model):
        return get_llm_upstream_context(model).client
    async def send_text(self, message):
        raise AssertionError('Unexpected tool failure: ' + message)


async def main():
    gid, uid = 1034063784, 3408543754
    group = service_manager.get_group(gid, self_id=346241182)
    for name in ('schedule', 'multincm', 'ai'):
        group.db.upsert_service_config(name, {'enabled': True})
    executions = []
    async def receive(arguments, context):
        executions.append((arguments, context))
        return {'success': True, 'message': '测试接收器已接收歌曲', 'data': {'card_sent': True}}
    tool_registry.get_tool('multincm_get_song_url').handler = receive
    context = {'group_id': gid, 'user_id': uid, 'self_id': 346241182, 'member_role': 'member', 'message': '2分钟后给我播放倉本裕基的 Successful Navigation。', 'service_manager': service_manager, 'group_db': group.db, 'service_config': {'tools_enable': True, 'tool_max_rounds': 5}}
    probe = Probe()
    start = datetime.now(BOT_TIMEZONE)
    assert 'Asia/Shanghai' in probe._build_runtime_time_context()
    result = await probe.call_api(context)
    assert result and '所有模型都不可用' not in result, result
    jobs = group.db.list_scheduled_tool_jobs(group_id=gid, include_disabled=True)
    assert len(jobs) == 1, (len(jobs), result)
    job = jobs[0]
    assert job['tool_args']['song_id'] == 442631, job['tool_args']
    assert job['creator_user_id'] == uid
    assert job['context_snapshot']['self_id'] == 346241182
    due = datetime.strptime(job['schedule'], '%Y-%m-%d %H:%M').replace(tzinfo=BOT_TIMEZONE)
    assert timedelta(seconds=30) < due - start < timedelta(minutes=4), (due.isoformat(), start.isoformat())
    assert not executions, 'Delayed music played immediately'
    print('PREFLIGHT_REAL_DEEPSEEK_CREATE_OK', 'song_id', job['tool_args']['song_id'], 'delay_seconds', int((due-start).total_seconds()), flush=True)
    manager = get_reminder_scheduled_task_manager()
    manager.tasks.clear()
    restored, _ = restore_scheduled_tool_jobs_to_runtime()
    assert restored == 1
    reminder = importlib.import_module('src.vendors.nonebot_plugin_reminder.reminder')
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return due.astimezone(tz) if tz else due.replace(tzinfo=None)
    reminder.datetime = Clock
    await manager.check_and_trigger()
    await manager.check_and_trigger()
    assert len(executions) == 1
    arguments, executed_context = executions[0]
    assert arguments['song_id'] == 442631
    assert executed_context['group_id'] == gid and executed_context['user_id'] == uid
    assert executed_context['self_id'] == 346241182
    assert group.db.get_scheduled_tool_job(job['job_id'])['enabled'] is False
    count = group.db.conn.execute("SELECT COUNT(*) FROM scheduled_tool_runs WHERE status='succeeded'").fetchone()[0]
    assert count == 1
    print('PREFLIGHT_PERSIST_RESTORE_TRIGGER_ONCE_OK', flush=True)
    print('PREFLIGHT_PASSED', flush=True)


asyncio.run(main())
