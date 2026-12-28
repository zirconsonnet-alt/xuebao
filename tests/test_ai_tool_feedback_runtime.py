import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
from src.services._ai.tool_runtime import AIAssistantToolRuntimeMixin
import src.services._ai.tool_execution as execution
from src.services._ai import task_context


class Runtime(AIAssistantDialogRuntimeMixin, AIAssistantApiRuntimeMixin, AIAssistantToolRuntimeMixin):
    tools_enable = True
    def __init__(self): self.msg_list = [{"role": "system", "content": "简短回复"}]
    async def send_text(self, message): pytest.fail("不得直接向群里发送工具报错")
    def _get_openai_tools_schema(self, **kwargs): return []


@pytest.mark.parametrize('backend', ['internal', 'langgraph'])
@pytest.mark.parametrize('mode', ['match', 'retry', 'empty', 'ambiguous', 'invalid', 'unverified'])
def test_song_review_and_single_delivery(monkeypatch, backend, mode):
    runtime = Runtime()
    searches, deliveries, reviews, requests = [], [], [], []
    alternate = 'Don Giovanni K.527'
    rows = [{'id': 31, 'title': '唐璜的回忆', 'extras': '李斯特'},
            {'id': 32, 'title': '小星星变奏曲'}, {'id': 33, 'title': 'Don Giovanni K.527'}]

    async def submit(name, args, context):
        if name == 'multincm_search_song':
            searches.append(args['keyword'])
            found = rows if mode == 'match' else rows[:2]
            if mode == 'empty':
                found = []
            return {'success': True, 'data': {'results': found if len(searches) == 1 else rows[2:]}}
        assert name == 'multincm_get_song_url'
        deliveries.append(args['song_id'])
        return {'success': True, 'delivered': True, 'data': {'card_sent': mode != 'empty'}}

    async def review(assistant, prompt, data):
        reviews.append(data)
        assert data['current'] == '我要莫扎特的'
        if mode == 'retry' and len(reviews) == 1:
            return {'retry': alternate}
        if mode == 'invalid':
            return {'index': 527, 'match': True, 'evidence': 'K.527'}
        if mode == 'unverified':
            return {'index': 1}
        if mode == 'ambiguous':
            return {'question': '你想听哪一版？'}
        assert data['candidates'][-1]['title'] == alternate
        return {'index': data['candidates'][-1]['index'], 'match': True, 'evidence': 'K.527'}

    monkeypatch.setattr(execution.tool_registry, 'execute_tool', submit)
    monkeypatch.setattr(task_context, '_ask', review)
    ctx = {'message': '我要莫扎特的', 'service_config': {
        '_ordinary_chat': True, 'tool_orchestrator': backend,
        '_resolved_task': {'request': '莫扎特的唐璜', 'songs': ['莫扎特 唐璜', alternate]},
    }}
    calls = [SimpleNamespace(id=name, function=SimpleNamespace(name=name, arguments=json.dumps(args)))
             for name, args in [('multincm_search_song', {'keyword': '莫扎特'}),
                                ('multincm_get_song_url', {'song_id': 31})]]
    reply_text = {
        'ambiguous': '你想听哪一版？',
        'invalid': '我这边对不上这个版本，换一个说法试试？',
        'unverified': '这个版本我还没核实清楚，先不乱放。',
    }.get(mode, '好，给你放这首。')

    def create(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=reply_text, tool_calls=None))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    reply = asyncio.run(runtime._run_tool_loop(first_message=SimpleNamespace(tool_calls=calls, content=''),
        context=ctx, model='test', client=client, temperature=0, exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert searches == (['莫扎特 唐璜', alternate] if mode in ('empty', 'retry') else ['莫扎特 唐璜'])
    assert len(requests) == 1 and reply == reply_text
    if mode in ('ambiguous', 'invalid', 'unverified'):
        assert deliveries == []
        tool_text = ' '.join(str(item.get('content') or '') for item in requests[0]['messages']
                             if item.get('role') == 'tool')
        if mode == 'ambiguous':
            assert '你想听哪一版？' in tool_text
    else:
        assert deliveries == [33]
        assert json.loads(calls[1].function.arguments)['song_id'] == 33


def test_song_number_is_not_a_catalogue_number(monkeypatch):
    async def review(*args):
        return {'question': '请补充版本'}
    monkeypatch.setattr(task_context, '_ask', review)
    args = {'song_id': 527}
    assert asyncio.run(task_context.select_song({'message': '点 K.527'}, args, None)) == '请补充版本'
    assert asyncio.run(task_context.select_song({'message': '点 https://music.163.com/song?id=527'}, args, None)) is None


def test_music_correction_preserves_user_lyrics(monkeypatch):
    async def review(client, **kwargs):
        assert '保持钢琴伴奏' in kwargs['messages'][1]['content']
        answer = '{"allow":true,"corrected_prompt":"其他歌词","corrected_tags":"piano, jazz"}'
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])
    monkeypatch.setattr(execution, 'create_completion', review)
    ctx = {'ai_assistant': SimpleNamespace(model='test', _get_client_for_model=lambda model: None),
           'service_config': {'_ordinary_chat': True, '_resolved_task': {'request': '保持钢琴伴奏，改成爵士再作曲'}}}
    args = {'prompt': '原歌词', 'tags': 'rock'}
    assert asyncio.run(execution._review_generation(ctx, 'suno_generate_music', args)) is None
    assert args == {'prompt': '原歌词', 'tags': 'piano, jazz'}


@pytest.mark.parametrize("backend", ["internal", "langgraph"])
@pytest.mark.parametrize("action,allowed", [("generate_image", True), ("generate_image", False),
                                            ("suno_generate_music", False)])
def test_generation_review_precedes_charging_and_pending_ack_is_unique(monkeypatch, backend, action, allowed):
    runtime = Runtime()
    calls = []
    async def submit(name, args, context):
        calls.append((name, args))
        return {"success": True, "pending": True, "delivered": True, "message": "绘画任务已接收"}
    async def review(client, **kwargs):
        answer = '{"allow":true,"corrected_prompt":"疲惫与活力的分镜"}' if allowed else '{"allow":false,"reply":"对比确实过头了。"}'
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=answer))])
    monkeypatch.setattr(execution.tool_registry, 'execute_tool', submit)
    monkeypatch.setattr(execution, 'create_completion', review)
    assistant = SimpleNamespace(model='test', _get_client_for_model=lambda model: None)
    ctx = {'service_config': {'_ordinary_chat': True, 'tool_orchestrator': backend},
           'ai_assistant': assistant, 'message': '画一张分镜' if allowed else '脱离了我的预想了'}
    expected_reply = '好，这就开始画。' if allowed else '对比确实过头了，先不画。'
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=expected_reply, tool_calls=None))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    call = SimpleNamespace(id='draw', function=SimpleNamespace(name=action, arguments='{"prompt":"ghost"}'))
    reply = asyncio.run(runtime._run_tool_loop(first_message=SimpleNamespace(tool_calls=[call], content=''),
        context=ctx, model='test', client=client, temperature=0, exclude_categories=[], tools_enable=True, thinking_enable=False))
    if allowed:
        assert calls == [('generate_image', {'prompt': '疲惫与活力的分镜'})]
        assert requests == [] and reply == ''
    else:
        assert calls == []
        assert len(requests) == 1 and reply == expected_reply
        tool_text = ' '.join(str(item.get('content') or '') for item in requests[0]['messages']
                             if item.get('role') == 'tool')
        assert '对比确实过头了。' in tool_text


@pytest.mark.parametrize("backend", ["internal", "langgraph"])
@pytest.mark.parametrize("provider", ["natural", "corrected", "ok", "raw_error", "invitation", "error"])
def test_failed_tools_are_relayed_by_model_without_hardcoded_fallback(monkeypatch, backend, provider):
    runtime = Runtime()
    calls, requests = [], []
    async def fail(name, arguments, context):
        calls.append(name)
        return {"success": False, "message": "HTTP 500: internal upstream failure", "points_refunded": 1}
    monkeypatch.setattr(execution.tool_registry, "execute_tool", fail)
    natural_text = "这次没画成，扣掉的 1 积分已经退回，过会儿再试试吧。"
    def create(**kwargs):
        requests.append(kwargs)
        assert "tools" not in kwargs
        if provider == "error": raise RuntimeError("provider unavailable")
        if provider == "natural":
            text = natural_text
        elif provider == "corrected":
            text = "绘图服务暂时没有响应。" if len(requests) == 1 else natural_text
        elif provider == "raw_error":
            text = "❌ generate_image: Error code: 500"
        elif provider == "invitation":
            text = "这次没有画好，积分已退回。你可以稍后再让我画一次。"
        else:
            text = "绘图服务暂时没有响应，请稍后再试。"
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))])
    message = SimpleNamespace(content="", tool_calls=[SimpleNamespace(id="one", function=SimpleNamespace(name="generate_image", arguments='{"prompt":"cat"}'))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    reply = asyncio.run(runtime._run_tool_loop(first_message=message, context={"service_config": {"tool_orchestrator": backend}}, model="deepseek-flash", client=client, temperature=0.7, exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert calls == ["generate_image"]
    if provider in {"natural"}:
        assert len(requests) == 1 and reply == natural_text
    elif provider == "corrected":
        assert len(requests) == 2 and reply == natural_text
    elif provider == "error":
        assert len(requests) == 1 and reply == ""
    else:
        assert len(requests) == 2 and reply == ""
    assert all(text not in reply for text in ["❌", "generate_image", "Error code:", "HTTP 500"])
    assert '再让我' not in reply
    first_system = [str(item.get("content") or "") for item in requests[0]["messages"] if item.get("role") == "system"]
    assert any("上一轮工具调用没有成功" in text for text in first_system)
    assert any("已退回 1 积分" in text for text in first_system)
    assert any(item.get("role") == "tool" and "internal upstream failure" in item["content"] for item in runtime.msg_list)


@pytest.mark.parametrize("failure", ["runtime", "request", "auth"])
def test_provider_errors_never_return_raw_exceptions_to_group(monkeypatch, failure):
    import httpx
    import src.services._ai.api_runtime as api
    from openai import AuthenticationError, BadRequestError
    runtime = Runtime()
    runtime.model = "isolated-provider"
    runtime.temperature = 0.7
    runtime.tarot_enable = runtime.memes_enable = runtime.thinking_enable = False
    response = httpx.Response(401 if failure == "auth" else 400, request=httpx.Request("POST", "https://example.com"))
    error = RuntimeError("RAW_SECRET_STACK request_id: failed") if failure == "runtime" else (AuthenticationError if failure == "auth" else BadRequestError)("RAW_SECRET_STACK request_id: failed", response=response, body={})
    async def fail(**kwargs): raise error
    runtime._call_model_with_invalid_response_recovery = fail
    monkeypatch.setattr(api, "get_llm_models_to_try", lambda model: [model])
    monkeypatch.setattr(api, "has_llm_upstream_for_model", lambda model: True)
    monkeypatch.setattr(api, "is_model_in_invalid_response_cooldown", lambda model: False)
    monkeypatch.setattr(api, "_invalid_model_ids", set())
    monkeypatch.setattr(api, "_rate_limited_models", {})
    result = asyncio.run(runtime.call_api())
    assert result
    assert "RAW_SECRET_STACK" not in result and "request_id" not in result


@pytest.mark.parametrize('backend', ['internal', 'langgraph'])
def test_tool_answered_directly_does_not_trigger_second_model_reply(monkeypatch, backend):
    runtime = Runtime()
    async def answered(*args):
        return {'success': True, 'answered': True, 'delivered': True,
                'message': '已发出农场回复，没有执行交易。'}
    monkeypatch.setattr(execution.tool_registry, 'execute_tool', answered)

    def forbidden(**kwargs):
        pytest.fail("工具已直接把完整回复发给用户，不应再触发第二条模型回复")

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=forbidden)))
    message = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
        id='farm', function=SimpleNamespace(name='plan_farm', arguments='{}'))])
    reply = asyncio.run(runtime._run_tool_loop(
        first_message=message, context={'service_config': {'tool_orchestrator': backend}},
        model='deepseek-flash', client=client, temperature=0.7,
        exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert reply == ""
    assert any(item.get('role') == 'tool' for item in runtime.msg_list)


@pytest.mark.parametrize('backend', ['internal', 'langgraph'])
def test_failed_tool_only_allows_two_replans_then_answers_without_tools(monkeypatch, backend):
    runtime = Runtime()
    probe = {"type": "function", "function": {"name": "probe", "description": "", "parameters": {"type": "object", "properties": {}}}}
    runtime._get_openai_tools_schema = lambda **kwargs: [probe]
    executed = []

    async def execute(name, args, context):
        executed.append(name)
        return {'success': False, 'message': '功能暂时不可用'}

    monkeypatch.setattr(execution.tool_registry, 'execute_tool', execute)
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        if len(requests) <= 2:
            message = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
                id=f'call{len(requests)}', function=SimpleNamespace(name='probe', arguments='{}'))])
        else:
            message = SimpleNamespace(content='这次没办成，功能暂时不可用。', tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    first = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
        id='first', function=SimpleNamespace(name='probe', arguments='{}'))])
    reply = asyncio.run(runtime._run_tool_loop(
        first_message=first, context={'service_config': {'tool_orchestrator': backend}},
        model='deepseek-flash', client=client, temperature=0.7,
        exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert reply == '这次没办成，功能暂时不可用。'
    # 第二次起的相同参数失败被确定性失败拦截（不再调用业务），重规划次数仍按失败轮次累计。
    assert executed == ['probe']
    assert len(requests) == 3
    assert 'tools' in requests[0] and 'tools' in requests[1]
    assert 'tools' not in requests[2]
    system_text = ' '.join(str(item.get('content') or '') for item in requests[2]['messages']
                           if item.get('role') == 'system')
    assert '工具调用次数已到上限' in system_text or '不要再调用工具' in system_text


@pytest.mark.parametrize('backend', ['internal', 'langgraph'])
def test_parameter_validation_failure_forces_same_tool_retry_before_answering(monkeypatch, backend):
    runtime = Runtime()
    plan_schema = {
        "type": "function",
        "function": {
            "name": "plan_farm",
            "description": "农场方案",
            "parameters": {
                "type": "object",
                "properties": {"steps": {"type": "array", "items": {"type": "object"}}},
                "required": ["steps"],
            },
        },
    }
    runtime._get_openai_tools_schema = lambda **kwargs: [plan_schema]
    executed = []

    async def execute(name, args, context):
        executed.append((name, args))
        if not args.get('steps'):
            return {'success': False, 'message': '参数校验失败: steps Field required',
                    'not_submitted': True, 'parameter_error': True}
        return {'success': True, 'answered': True, 'delivered': True,
                'message': '已发出农场方案提示，没有执行交易。'}

    monkeypatch.setattr(execution.tool_registry, 'execute_tool', execute)
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        message = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
            id='retry_farm', function=SimpleNamespace(
                name='plan_farm', arguments='{"steps":[{"action":"sell","scope":"all"}]}'))])
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    first = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
        id='first_farm', function=SimpleNamespace(name='plan_farm', arguments='{}'))])
    reply = asyncio.run(runtime._run_tool_loop(
        first_message=first, context={'service_config': {'tool_orchestrator': backend}},
        model='deepseek-flash', client=client, temperature=0.7,
        exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert reply == ""
    assert executed == [('plan_farm', {}), ('plan_farm', {'steps': [{'action': 'sell', 'scope': 'all'}]})]
    assert len(requests) == 1
    assert requests[0]['tool_choice'] == 'auto'
    system_text = ' '.join(str(item.get('content') or '') for item in requests[0]['messages']
                           if item.get('role') == 'system')
    assert '尚未提交执行' in system_text and 'plan_farm' in system_text
    assert '上一轮工具调用没有成功' not in system_text
    assert any(item.get('role') == 'tool' for item in runtime.msg_list)


@pytest.mark.parametrize('backend', ['internal', 'langgraph'])
def test_parameter_retry_allows_query_first_and_forces_tool_only_after_text_reply(monkeypatch, backend):
    runtime = Runtime()
    schemas = [
        {"type": "function", "function": {"name": "plan_farm", "description": "", "parameters": {"type": "object", "properties": {"steps": {"type": "array"}}}}},
        {"type": "function", "function": {"name": "query_farm", "description": "", "parameters": {"type": "object", "properties": {}}}},
    ]
    runtime._get_openai_tools_schema = lambda **kwargs: schemas
    executed = []

    async def execute(name, args, context):
        executed.append((name, args))
        if name == 'query_farm':
            return {'success': True, 'message': '农场状态查询完成', 'data': {'crops': '胡萝卜'}}
        if not args.get('steps'):
            return {'success': False, 'message': '参数校验失败: steps Field required',
                    'not_submitted': True, 'parameter_error': True}
        return {'success': True, 'answered': True, 'delivered': True, 'message': '已发出方案'}

    monkeypatch.setattr(execution.tool_registry, 'execute_tool', execute)
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        if len(requests) == 1:
            message = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
                id='query', function=SimpleNamespace(name='query_farm', arguments='{}'))])
        elif len(requests) == 2:
            message = SimpleNamespace(content='我已经查过农场了。', tool_calls=None)
        else:
            message = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
                id='retry', function=SimpleNamespace(name='plan_farm', arguments='{"steps":[{"action":"sell","scope":"all"}]}'))])
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    first = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
        id='first', function=SimpleNamespace(name='plan_farm', arguments='{}'))])
    reply = asyncio.run(runtime._run_tool_loop(
        first_message=first, context={'service_config': {'tool_orchestrator': backend}},
        model='deepseek-flash', client=client, temperature=0.7,
        exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert reply == ''
    assert [name for name, _ in executed] == ['plan_farm', 'query_farm', 'plan_farm']
    assert len(requests) == 3
    assert requests[0]['tool_choice'] == 'auto'
    assert requests[1]['tool_choice'] == 'auto'
    assert requests[2]['tool_choice'] == {'type': 'function', 'function': {'name': 'plan_farm'}}
    assert all('尚未提交执行' in ' '.join(str(item.get('content') or '') for item in req['messages'])
               for req in requests[:2])


@pytest.mark.parametrize('backend', ['internal', 'langgraph'])
def test_delivery_complete_allows_followup_tool_for_compound_request(monkeypatch, backend):
    runtime = Runtime()
    runtime._get_openai_tools_schema = lambda **kwargs: [
        {"type": "function", "function": {"name": "next_tool", "description": "", "parameters": {"type": "object", "properties": {}}}}
    ]
    executed = []

    async def execute(name, args, context):
        executed.append(name)
        if name == 'first':
            return {'success': True, 'delivered': True, 'message': '已发送音乐卡片',
                    'data': {'url': 'https://audio.example/song.mp3'}}
        return {'success': True, 'message': '扒谱完成，MIDI 已上传到群文件'}

    monkeypatch.setattr(execution.tool_registry, 'execute_tool', execute)
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        if len(requests) == 1:
            assert kwargs.get('tools')
            message = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
                id='call1', function=SimpleNamespace(name='next_tool', arguments='{}'))])
        else:
            message = SimpleNamespace(content='点好并扒完了。', tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    first = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
        id='call0', function=SimpleNamespace(name='first', arguments='{}'))])
    reply = asyncio.run(runtime._run_tool_loop(
        first_message=first, context={'service_config': {'tool_orchestrator': backend}},
        model='deepseek-flash', client=client, temperature=0.7,
        exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert executed == ['first', 'next_tool']
    assert len(requests) == 2
    assert reply == '点好并扒完了。'


@pytest.mark.parametrize('backend', ['internal', 'langgraph'])
def test_artifact_delivery_still_goes_through_model_relay(
    monkeypatch,
    backend,
):
    runtime = Runtime()
    async def delivered(*args): return {'success': True, 'delivered': True, 'message': '图片已发送'}
    monkeypatch.setattr(execution.tool_registry, 'execute_tool', delivered)
    requests = []

    def relay(**kwargs):
        requests.append(kwargs)
        assert "tools" not in kwargs
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content="画好啦，看看喜不喜欢。", tool_calls=None))])

    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(create=relay)
        )
    )
    message = SimpleNamespace(content='', tool_calls=[SimpleNamespace(id='once', function=SimpleNamespace(name='generate_image', arguments='{"prompt":"cat"}'))])
    reply = asyncio.run(runtime._run_tool_loop(first_message=message, context={'service_config': {'tool_orchestrator': backend}}, model='deepseek-flash', client=client, temperature=0.7, exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert reply == "画好啦，看看喜不喜欢。"
    assert len(requests) == 1
    system_text = " ".join(str(item.get("content") or "") for item in requests[0]["messages"]
                           if item.get("role") == "system")
    assert "已经成功执行并完成交付" in system_text
    assert any(item.get('role') == 'tool' for item in runtime.msg_list)


@pytest.mark.parametrize('backend', ['internal', 'langgraph'])
def test_real_pending_confirmation_is_not_treated_as_failure(monkeypatch, backend):
    runtime = Runtime()

    async def pending(*args):
        return {
            'success': False,
            'pending': True,
            'terminal': True,
            'delivered': True,
            'message': '已发送预演，等待本人确认，尚未执行。',
        }

    monkeypatch.setattr(execution.tool_registry, 'execute_tool', pending)

    def forbidden(**kwargs):
        pytest.fail('真实预演已发出并等待确认，不应再请求模型解释成失败')

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=forbidden)))
    first = SimpleNamespace(content='', tool_calls=[SimpleNamespace(
        id='pending', function=SimpleNamespace(name='generate_image', arguments='{"prompt":"cat"}'))])
    reply = asyncio.run(runtime._run_tool_loop(
        first_message=first, context={'service_config': {'tool_orchestrator': backend}},
        model='deepseek-flash', client=client, temperature=0.7,
        exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert reply == ''
