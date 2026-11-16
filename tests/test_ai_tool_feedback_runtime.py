import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
from src.services._ai.tool_runtime import AIAssistantToolRuntimeMixin
import src.services._ai.tool_execution as execution


class Runtime(AIAssistantDialogRuntimeMixin, AIAssistantApiRuntimeMixin, AIAssistantToolRuntimeMixin):
    tools_enable = True
    def __init__(self): self.msg_list = [{"role": "system", "content": "简短回复"}]
    async def send_text(self, message): pytest.fail("不得直接向群里发送工具报错")
    def _get_openai_tools_schema(self, **kwargs): return []


@pytest.mark.parametrize("backend", ["internal", "langgraph"])
@pytest.mark.parametrize("provider", ["ok", "error", "raw_error", "invitation"])
def test_failed_tools_are_explained_once_without_reexecuting(monkeypatch, backend, provider):
    runtime = Runtime()
    calls, requests = [], []
    async def fail(name, arguments, context):
        calls.append(name)
        return {"success": False, "message": "HTTP 500: internal upstream failure", "points_refunded": 1}
    monkeypatch.setattr(execution.tool_registry, "execute_tool", fail)
    def create(**kwargs):
        requests.append(kwargs)
        assert "tools" not in kwargs
        if provider == "error": raise RuntimeError("provider unavailable")
        text = "❌ generate_image: Error code: 500" if provider == "raw_error" else "绘图服务暂时没有响应，请稍后再试。"
        if provider == 'invitation': text = '这次没有画好，积分已退回。你可以稍后再让我画一次。'
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text, tool_calls=None))])
    message = SimpleNamespace(content="", tool_calls=[SimpleNamespace(id="one", function=SimpleNamespace(name="generate_image", arguments='{"prompt":"cat"}'))])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    reply = asyncio.run(runtime._run_tool_loop(first_message=message, context={"service_config": {"tool_orchestrator": backend}}, model="deepseek-flash", client=client, temperature=0.7, exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert calls == ["generate_image"]
    assert len(requests) == 1
    assert "退回" in reply and "1" in reply
    assert all(text not in reply for text in ["❌", "generate_image", "Error code:", "HTTP 500"])
    assert '再让我' not in reply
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
def test_successfully_delivered_artifacts_end_turn_without_another_model_reply(monkeypatch, backend):
    runtime = Runtime()
    async def delivered(*args): return {'success': True, 'delivered': True, 'message': '图片已发送'}
    monkeypatch.setattr(execution.tool_registry, 'execute_tool', delivered)
    def forbidden(**kwargs): pytest.fail('交付完成后不得再让模型重复描述')
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=forbidden)))
    message = SimpleNamespace(content='', tool_calls=[SimpleNamespace(id='once', function=SimpleNamespace(name='generate_image', arguments='{"prompt":"cat"}'))])
    reply = asyncio.run(runtime._run_tool_loop(first_message=message, context={'service_config': {'tool_orchestrator': backend}}, model='deepseek-flash', client=client, temperature=0.7, exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert reply == ''
    assert any(item.get('role') == 'tool' for item in runtime.msg_list)
