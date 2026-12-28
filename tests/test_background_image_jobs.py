import asyncio
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._vision import image_jobs as jobs
from src.services._vision.commands import VisionCommandMixin
from src.services._vision.tools import VisionToolMixin
from src.services._vision.image_generation_api import ImageGenerationApiMixin
from src.services._ai import tool_execution as execution
from src.services._ai.model_requests import ModelRun, model_run, current_model_run
from src.support.core import Services, ToolDefinition, ToolRegistry
from src.support.db import GroupDatabase


@pytest.fixture
def system(tmp_path, monkeypatch):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    db.insert_ledger(user_id=7, currency='points', delta=5, reason='seed', idempotency_key='seed')
    sent = []
    async def send(value):
        sent.append(value)
        return {'message_id': 100 + len(sent)}
    async def download(url): return b'image'
    monkeypatch.setattr(jobs, 'download_generated_image', download)
    group = SimpleNamespace(group_id=123, self_id=99, db=db, send_msg=send)
    yield SimpleNamespace(db=db, group=group, sent=sent)
    assert not jobs._workers
    db.conn.close()


async def drain():
    await asyncio.gather(*list(jobs._workers.values()))
    await asyncio.sleep(0)


def rows(system): return system.db.list_service_state_entries('vision', 'image_jobs')


def test_cache_failure_does_not_break_request_result_link(system, monkeypatch):
    from src.services._ai import conversation_state, message_bridge
    monkeypatch.setattr(conversation_state, '_states', {})
    state = conversation_state.get_conversation_state(system.group, 99)
    def fail_cache(*args, **kwargs):
        raise RuntimeError('cache')
    monkeypatch.setattr(message_bridge, 'record_group_media_output', fail_cache)
    async def generate(prompt):
        return True, 'https://example.invalid/image'
    async def run():
        await jobs.submit_image_job(system.group, user_id=7, self_id=99, message_id=42,
            prompt='two portraits', request_text='画两个人的分镜', charge_key='linked', generate=generate)
        await drain()
    asyncio.run(run())
    assert state.active_window()['root_id'] == 42
    assert state.tasks[-1]['request_text'] == '画两个人的分镜'
    assert state.tasks[-1]['response_id'] == 102
    assert state.tasks[-1]['media_kind'] == '绘画'
    assert rows(system)[0]['value']['request_text'] == ''


@pytest.mark.parametrize('entry', ['command', 'tool'])
@pytest.mark.parametrize('failure', [None, 'provider', 'download', 'delivery', 'cache'])
def test_real_entry_acknowledges_then_delivers_or_refunds(system, monkeypatch, entry, failure):
    import src.services._ai.message_bridge as bridge
    service = VisionCommandMixin() if entry == 'command' else VisionToolMixin()
    service.group, service.service_type = system.group, Services.Vision
    async def generate(prompt):
        assert current_model_run() is None
        return (False, 'RAW provider error') if failure == 'provider' else (True, 'https://example.invalid/image')
    async def download(url):
        if failure == 'download': raise RuntimeError('RAW download')
        return b'image'
    async def send(value):
        if failure == 'delivery' and any(s.type == 'image' for s in value): raise TimeoutError('RAW send timeout')
        system.sent.append(value)
        return {'message_id': 100 + len(system.sent)}
    def record(*args, **kwargs):
        if failure == 'cache': raise RuntimeError('cache')
    monkeypatch.setattr(jobs, 'download_generated_image', download)
    monkeypatch.setattr(bridge, 'record_group_media_output', record)
    system.group.send_msg = send
    service._generate_image_api = generate
    async def run():
        from operation_helpers import authorized_tool
        if entry == 'command':
            from unittest.mock import AsyncMock
            monkeypatch.setattr("src.support.authorization.payment", AsyncMock(return_value=True))
            service.enabled = True
            service.is_feature_enabled = lambda *args, **kwargs: True
            result = await service.generate_image_cmd(SimpleNamespace(user_id=7, self_id=99, message_id=42), Message('雨后的走廊'))
        else:
            registry = ToolRegistry()
            async def handler(args, context):
                return await service.generate_image_core(user_id=7, group_id=123, self_id=99, message_id=42, _tool_context=context, **args)
            registry.register(ToolDefinition(name='generate_image', description='画图', parameters={}, handler=handler, points_cost=1))
            result = await authorized_tool(registry, 'generate_image', {'prompt': '雨后的走廊'}, {'group_id': 123, 'user_id': 7, 'message_id': 42, 'group_db': system.db})
        expected_before = 1 if entry == 'command' else 0
        assert result['success'] and result['pending']
        assert len(system.sent) == expected_before
        assert result['data']['status'] == 'queued'
        if entry == 'tool':
            assert result['delivered'] is False
            assert result['message'] == ''
            assert '绘画任务已接收' not in json.dumps(result, ensure_ascii=False)
        else:
            assert '绘画任务已接收' in result['message']
        assert system.db.get_balance(user_id=7, currency='points') == 4
        await drain()
    asyncio.run(run())
    success = failure in {None, 'cache'}
    assert len(system.sent) == (2 if entry == 'command' else 1)
    final_message = system.sent[-1]
    expected_reply_id = '101' if entry == 'command' else '42'
    assert final_message[0].type == 'reply' and final_message[0].data['id'] == expected_reply_id
    assert ('image' in [s.type for s in system.sent[-1]]) is success
    assert system.db.get_balance(user_id=7, currency='points') == (4 if success else 5)
    assert rows(system)[0]['value']['status'] == ('succeeded' if success else 'failed')
    if not success:
        assert '已退回 1 积分' in str(system.sent[-1]) and 'RAW' not in str(system.sent[-1])
        job = jobs.ImageJob(system.group, rows(system)[0]['entry_key'], rows(system)[0]['value'])
        job.refund()
        assert system.db.conn.execute("SELECT COUNT(*) FROM points_ledger WHERE ref_type='points_refund'").fetchone()[0] == 1


def test_generation_releases_same_group_conversation_lock_and_detaches_model_run(system):
    gate = None
    async def run():
        nonlocal gate
        gate = asyncio.Event()
        lock = asyncio.Lock()
        async def generate(prompt):
            await gate.wait()
            return True, 'https://example.invalid/image'
        run = ModelRun(SimpleNamespace(), 'normal')
        async with lock:
            with model_run(run):
                await jobs.submit_image_job(system.group, user_id=7, self_id=99, message_id=42, prompt='cat', charge_key='test', generate=generate)
        async def next_question():
            async with lock: return '后续提问已回答'
        assert await asyncio.wait_for(next_question(), 0.2) == '后续提问已回答'
        assert len(system.sent) == 1 and jobs._workers
        gate.set(); await drain()
    asyncio.run(run())
    assert len(system.sent) == 2


def test_running_task_survives_old_timeout_and_restore_never_posts_again(system, monkeypatch):
    import src.services._vision.image_generation_api as api
    queries, posts = [], []
    class Response:
        status = 200
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def json(self):
            return {'task_status': 'RUNNING'} if len(queries) < 3 else {'task_status': 'SUCCEED', 'output_images': ['https://example.invalid/image']}
    class Session:
        def __init__(self, **kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        def get(self, url, **kwargs): queries.append(url); return Response()
        def post(self, *args, **kwargs): posts.append(1); pytest.fail('恢复同一个已提交任务，禁止再次 POST')
    monkeypatch.setattr(api.aiohttp, 'ClientSession', Session)
    monkeypatch.setattr(api, 'get_upstream_context', lambda model: SimpleNamespace(base_url='https://example.invalid', headers={}))
    monkeypatch.setattr(api, 'record_call', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(api, 'mark_model_result', lambda *_args, **_kwargs: None)
    clock = iter([0, 121, 242, 363, 484])
    monkeypatch.setattr(api, 'time', SimpleNamespace(time=lambda: next(clock, 999)))
    original_sleep = asyncio.sleep
    async def sleep(*args): await original_sleep(0)
    monkeypatch.setattr(api, 'asyncio', SimpleNamespace(sleep=sleep))
    data = dict(status='running', provider_task_id='same-task', provider_model='test-model', prompt='rain', user_id=7, self_id=99, message_id=42, ack_id=101, charge_key='key')
    system.db.upsert_service_state_entry('vision', 'image_jobs', 'job', data)
    async def get_service(*args, **kwargs): return ImageGenerationApiMixin()
    manager = SimpleNamespace(get_group=lambda *args, **kwargs: system.group, get_service=get_service)
    async def run():
        await jobs.restore_image_jobs(SimpleNamespace(self_id=99), manager, [123])
        await drain()
    asyncio.run(run())
    assert len(queries) == 3 and not posts and rows(system)[0]['value']['status'] == 'succeeded'
    assert len(system.sent) == 1 and system.sent[0][0].data['id'] == '101'


def test_shutdown_preserves_submitted_task_but_refunds_uncertain_submission(system):
    async def run():
        for key, status, task_id in [('submitted', 'running', 'task'), ('uncertain', 'submitting', '')]:
            system.db.apply_points_cost(user_id=7, cost_points=1, reason='image', idempotency_key=key)
            async def generate(prompt, status=status, task_id=task_id):
                jobs.current_image_job().update(status=status, provider_task_id=task_id)
                await asyncio.Event().wait()
            await jobs.submit_image_job(system.group, user_id=7, self_id=99, message_id=42, prompt='cat', charge_key=key, generate=generate)
            await asyncio.sleep(0)
        await jobs.stop_image_jobs(); await asyncio.sleep(0)
    asyncio.run(run())
    data = {row['value']['charge_key']: row['value'] for row in rows(system)}
    assert data['submitted']['status'] == 'running' and data['submitted']['provider_task_id'] == 'task'
    assert data['uncertain']['status'] == 'failed' and data['uncertain']['points_refunded'] == 1
    assert system.db.get_balance(user_id=7, currency='points') == 4


@pytest.mark.parametrize('source_disappears', [False, True])
def test_autonomous_drawing_always_quotes_real_source_or_sends_nothing(system, monkeypatch, source_disappears):
    import nonebot
    available = [True]
    class Bot:
        async def get_msg(self, **kwargs):
            return {'message_id': 42, 'group_id': 123, 'sender': {'user_id': 7}} if available[0] else None
    monkeypatch.setattr(nonebot, 'get_bot', lambda *args: Bot())
    system.db.apply_points_cost(user_id=7, cost_points=1, reason='image', idempotency_key='quoted')
    async def generate(prompt):
        if source_disappears: available[0] = False
        return True, 'https://example.invalid/image'
    async def run():
        run = ModelRun(SimpleNamespace(), 'window')
        run.quote_message_id = 42
        with model_run(run):
            await jobs.submit_image_job(
                system.group,
                user_id=7,
                self_id=99,
                message_id=42,
                prompt='cat',
                charge_key='quoted',
                generate=generate,
                submission={},
            )
        await drain()
    asyncio.run(run())
    assert len(system.sent) == (0 if source_disappears else 1)
    assert all(message[0].type == 'reply' and message[0].data['id'] == '42' for message in system.sent)
    assert system.db.get_balance(user_id=7, currency='points') == (5 if source_disappears else 4)


@pytest.mark.parametrize('text,expected', [('雪豹帮我画雨后的走廊', 1), ('雪豹帮我画两张图', 2)])
def test_duplicate_calls_do_not_multiply_jobs_or_send_program_ack(system, monkeypatch, text, expected):
    class Runtime(execution.ToolExecutionMixin):
        msg_list = []
        def add_messages(self, messages): self.msg_list.extend(messages)
    async def generate(prompt): return True, 'https://example.invalid/image'
    async def handler(args, context):
        return await jobs.submit_image_job(system.group, user_id=7, self_id=99, message_id=42, prompt=args['prompt'],
            charge_key=context['_points_charges']['generate_image'][1], generate=generate, submission=context['_image_submission'])
    registry = ToolRegistry()
    registry.register(ToolDefinition(name='generate_image', description='画图', parameters={}, handler=handler, points_cost=1))
    monkeypatch.setattr(execution, 'tool_registry', registry)
    calls = [SimpleNamespace(id=str(i), function=SimpleNamespace(name='generate_image', arguments=json.dumps({'prompt': str(i)}))) for i in range(3)]
    async def run():
        from operation_helpers import source
        from src.support.authorization import respond
        from unittest.mock import AsyncMock
        monkeypatch.setattr("src.support.authorization._seen", {})
        preview = AsyncMock(return_value={"message_id": 201})
        group = SimpleNamespace(db=system.db, send_msg=preview, delete_msg=AsyncMock(), get_group_member_info=AsyncMock(return_value={"role": "admin"}))
        manager = SimpleNamespace(get_group=lambda *args, **kwargs: group)
        result = await Runtime()._execute_tool_calls(SimpleNamespace(tool_calls=calls, content=''),
            {'group_id': 123, 'user_id': 7, 'group_db': system.db, 'message_id': 42, 'message': text,
             'event': source(text, user_id=7, message_id=42), 'self_id': 99, 'service_manager': manager})
        assert not system.sent and preview.await_count == 1
        assert await respond(source("确认", user_id=7, message_id=43))
        assert len(system.sent) == 0
        await drain()
    asyncio.run(run())
    assert len(rows(system)) == expected and len(system.sent) == expected
    assert system.db.get_balance(user_id=7, currency='points') == 5 - expected


def test_duplicate_submission_is_idempotent_without_program_ack(system):
    generated = []

    async def generate(prompt):
        generated.append(prompt)
        return True, 'https://example.invalid/image'

    async def run():
        first = await jobs.submit_image_job(
            system.group,
            user_id=7,
            self_id=99,
            message_id=42,
            prompt='cat',
            charge_key='same-charge',
            generate=generate,
            submission={},
        )
        second = await jobs.submit_image_job(
            system.group,
            user_id=7,
            self_id=99,
            message_id=42,
            prompt='cat',
            charge_key='same-charge',
            generate=generate,
            submission={},
        )
        assert first['pending'] and second['pending']
        assert first['message'] == '' and second['message'] == ''
        assert not system.sent
        await drain()

    asyncio.run(run())
    assert generated == ['cat']
    assert len(rows(system)) == 1
    assert len(system.sent) == 1
    assert 'image' in [part.type for part in system.sent[0]]


@pytest.mark.parametrize('status', ['running', 'ready'])
def test_restore_expired_job_stops_locally_and_refunds_without_late_delivery(
    system,
    monkeypatch,
    status,
):
    import time
    import src.services._vision.image_generation_api as api

    system.db.apply_points_cost(
        user_id=7,
        cost_points=1,
        reason='image',
        idempotency_key='expired-job',
    )
    now = time.time()
    data = {
        'status': status,
        'provider_task_id': 'old-task' if status == 'running' else '',
        'provider_model': 'test-model',
        'prompt': 'rain',
        'user_id': 7,
        'self_id': 99,
        'message_id': 42,
        'ack_id': 42,
        'charge_key': 'expired-job',
        'started_at': now - 2000,
        'deadline': now - 200,
        'variant': 'size=1024x1024;count=1',
    }
    if status == 'ready':
        data['image_url'] = 'https://example.invalid/late.png'
    system.db.upsert_service_state_entry('vision', 'image_jobs', 'expired', data)

    async def forbidden(*_args, **_kwargs):
        pytest.fail('已超过上限的任务不应继续轮询、下载或发送成图')

    monkeypatch.setattr(api.aiohttp, 'ClientSession', forbidden)
    monkeypatch.setattr(jobs, 'download_generated_image', forbidden)
    manager = SimpleNamespace(
        get_group=lambda *args, **kwargs: system.group,
        get_service=forbidden,
    )

    async def run():
        await jobs.restore_image_jobs(SimpleNamespace(self_id=99), manager, [123])
        await drain()

    asyncio.run(run())
    stored = rows(system)[0]['value']
    assert stored['status'] == 'timed_out'
    assert stored['points_refunded'] == 1
    assert system.db.get_balance(user_id=7, currency='points') == 5
    assert len(system.sent) == 1
    text = str(system.sent[0])
    assert '30 分钟' in text and '上游任务状态无法确认' in text
    assert '已取消' not in text
    assert 'image' not in [part.type for part in system.sent[0]]


def test_progress_tool_returns_insufficient_and_over_expected_evidence(
    system,
    monkeypatch,
):
    import time

    service = VisionToolMixin()
    service.group = system.group
    now = time.time()
    job = {
        'job_id': 'progress-job',
        'status': 'running',
        'provider_status': 'RUNNING',
        'provider_model': 'demo-model',
        'variant': 'size=1024x1024;count=1',
        'started_at': now - 30,
        'deadline': now + 600,
    }
    monkeypatch.setattr(jobs, 'get_image_job_progress', lambda **_kwargs: job)
    monkeypatch.setattr(
        jobs,
        'estimate_call',
        lambda *_args, **_kwargs: {
            'samples': 0,
            'known': False,
            'low': None,
            'high': None,
            'timeout': 600,
        },
    )
    insufficient = asyncio.run(
        service.get_image_generation_progress_core(
            user_id=7,
            group_id=123,
            self_id=99,
        )
    )
    assert insufficient['success']
    assert insufficient['message'] == ''
    assert insufficient['data']['estimate_status'] == 'insufficient_samples'
    assert insufficient['data']['remaining_estimate'] is None
    assert '样本不足' in insufficient['data']['estimate_note']

    monkeypatch.setattr(
        jobs,
        'estimate_call',
        lambda *_args, **_kwargs: {
            'samples': 5,
            'known': True,
            'low': 10,
            'high': 20,
            'timeout': 60,
        },
    )
    over = asyncio.run(
        service.get_image_generation_progress_core(
            user_id=7,
            group_id=123,
            self_id=99,
        )
    )
    assert over['data']['estimate_status'] == 'over_expected'
    assert over['data']['over_expected'] is True
    assert over['data']['remaining_estimate'] is None
    assert '超过历史预计' in over['data']['estimate_note']


def test_job_records_delivery_stage_once_after_send(system, monkeypatch):
    recorded = []

    def delivery(*args, **kwargs):
        recorded.append((args, kwargs))
        return True

    async def generate(prompt):
        jobs.current_image_job().update(
            provider_model='demo-model',
            variant='size=1024x1024;count=1',
        )
        return True, 'https://example.invalid/image'

    monkeypatch.setattr(jobs, 'record_delivery', delivery)

    async def run():
        await jobs.submit_image_job(
            system.group,
            user_id=7,
            self_id=99,
            message_id=42,
            prompt='cat',
            charge_key='delivery-stage',
            generate=generate,
            submission={},
        )
        await drain()

    asyncio.run(run())
    assert len(recorded) == 1
    args, kwargs = recorded[0]
    assert args[0] == 'demo-model' and args[1] == 'image_generation'
    assert kwargs['variant'] == 'size=1024x1024;count=1'
    assert kwargs['outcome'] == 'success'
    assert float(args[2]) >= 0
