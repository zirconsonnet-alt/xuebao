import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import httpx
import pytest
from openai import AuthenticationError, RateLimitError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import src.support.ai as ai_support
import src.support.ai.model_chains as model_chains
from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
from src.services._ai.config_runtime import AIAssistantConfigRuntimeMixin


@pytest.fixture
def deepseek_runtime(monkeypatch, tmp_path):
    chains_path = tmp_path / "ai_model_chains.json"
    chains_path.write_text(json.dumps({
        "llm_models": ["deepseek-flash", "ZhipuAI/GLM-5"],
        "vision_models": ["moonshotai/Kimi-K2.5"],
        "image_generation_models": ["Tongyi-MAI/Z-Image-Turbo"],
    }), encoding="utf-8")
    monkeypatch.setattr(model_chains, "AI_MODEL_CHAINS_CONFIG_PATH", chains_path)
    config = ai_support.AIAssistantConfig(
        deepseek_api_key="deepseek-test-key",
        model="deepseek-flash",
        official_llm_fallback_model="deepseek-flash",
        modelscope_api_key="modelscope-must-not-be-used",
        anthropic_api_key="anthropic-must-not-be-used",
        anthropic_base_url="https://other.example/v1",
        api_key="generic-must-not-be-used",
        base_url="https://dify.example/v1",
    )
    monkeypatch.setattr(ai_support, "config", config)
    return config, chains_path


def test_stale_model_chain_and_primary_are_removed_without_changing_media(deepseek_runtime):
    _, path = deepseek_runtime
    assert model_chains.get_llm_model_chain("deepseek-ai/DeepSeek-V3.2") == ["deepseek-flash"]
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["llm_models"] == ["deepseek-flash"]
    assert persisted["vision_models"] == ["moonshotai/Kimi-K2.5"]
    assert persisted["image_generation_models"] == ["Tongyi-MAI/Z-Image-Turbo"]


def test_all_non_deepseek_models_use_official_default(deepseek_runtime):
    _, path = deepseek_runtime
    path.write_text(json.dumps({"llm_models": ["ZhipuAI/GLM-5", "claude-test"]}), encoding="utf-8")
    assert model_chains.get_llm_model_chain("ZhipuAI/GLM-5") == ["deepseek-flash"]


def test_missing_deepseek_key_does_not_use_other_credentials(deepseek_runtime):
    config, _ = deepseek_runtime
    config.deepseek_api_key = ""
    assert not ai_support.has_llm_upstream_for_model("deepseek-flash")
    assert ai_support._resolve_upstream_settings("deepseek-flash")[0] == ""
    with pytest.raises(ValueError, match="deepseek_api_key"):
        ai_support.get_llm_upstream_context("deepseek-flash")


@pytest.mark.parametrize("base_url", [
    "https://api-inference.modelscope.cn/v1",
    "https://dify.example/v1",
    "https://api.deepseek.com.evil.example/v1",
    "https://api.deepseek.com/v1/other",
    "http://api.deepseek.com/v1",
])
def test_deepseek_credentials_cannot_be_sent_to_other_endpoints(deepseek_runtime, base_url):
    config, _ = deepseek_runtime
    config.deepseek_base_url = base_url
    assert not ai_support.has_llm_upstream_for_model("deepseek-flash")
    with pytest.raises(ValueError, match="deepseek_base_url"):
        ai_support.get_llm_upstream_context("deepseek-flash")


@pytest.mark.parametrize("model", ["deepseek-ai/DeepSeek-V3.2", "ZhipuAI/GLM-5", "claude-test"])
def test_non_deepseek_llm_client_is_rejected(deepseek_runtime, model):
    assert not ai_support.has_llm_upstream_for_model(model)
    with pytest.raises(ValueError, match="只允许使用 DeepSeek"):
        ai_support.get_llm_upstream_context(model)


def test_invalid_fallback_cannot_restore_other_provider(deepseek_runtime):
    config, _ = deepseek_runtime
    config.official_llm_fallback_model = "ZhipuAI/GLM-5"
    assert ai_support.get_official_llm_fallback_model() == ""
    assert not ai_support.has_official_llm_fallback_upstream()
    with pytest.raises(ValueError, match="DeepSeek"):
        ai_support.get_official_llm_fallback_upstream_context("ZhipuAI/GLM-5")


def test_environment_cannot_overwrite_explicit_secret_file(monkeypatch, tmp_path):
    config_module = sys.modules["src.support.ai.config"]
    assert config_module._SECRETS_DEFAULTS["deepseek_api_key"] == ""
    path = tmp_path / "secrets.json"
    path.write_text(json.dumps({"deepseek_api_key": "file-key"}), encoding="utf-8")
    monkeypatch.setattr(config_module, "AI_SECRETS_CONFIG_PATH", path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "environment-test-key")
    config = config_module.load_ai_secrets_config()
    assert config["deepseek_api_key"] == "file-key"
    assert json.loads(path.read_text(encoding="utf-8"))["deepseek_api_key"] == "file-key"


def test_environment_secret_is_used_without_persisting_it(monkeypatch, tmp_path):
    config_module = sys.modules["src.support.ai.config"]
    path = tmp_path / "secrets.json"
    monkeypatch.setattr(config_module, "AI_SECRETS_CONFIG_PATH", path)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "environment-test-key")
    config = config_module.load_ai_secrets_config()
    assert config["deepseek_api_key"] == "environment-test-key"
    assert json.loads(path.read_text(encoding="utf-8"))["deepseek_api_key"] == ""


class DeepSeekAssistant(AIAssistantApiRuntimeMixin):
    model = "deepseek-ai/DeepSeek-V3.2"
    temperature = 0.7
    tools_enable = False
    tarot_enable = False
    memes_enable = False
    thinking_enable = False
    _get_client_for_model = AIAssistantConfigRuntimeMixin._get_client_for_model

    def __init__(self):
        self.msg_list = [{"role": "user", "content": "测试"}]

    def clean_invalid_tool_calls(self):
        pass

    def add_message(self, message):
        self.msg_list.append(message)


@pytest.mark.parametrize("failure", [None, "authentication", "rate_limit"])
def test_real_chat_route_only_constructs_official_clients(deepseek_runtime, monkeypatch, failure):
    calls = []
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        if failure:
            status = 401 if failure == "authentication" else 429
            error = AuthenticationError if status == 401 else RateLimitError
            response = httpx.Response(status, request=httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions"))
            raise error("test failure", response=response, body={})
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="成功", tool_calls=None))])

    def client_factory(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    monkeypatch.setattr(ai_support, "OpenAI", client_factory)
    # 限速缓存是模块级状态；每个用例从正常状态开始。
    monkeypatch.setattr("src.services._ai.api_runtime._rate_limited_models", {})
    monkeypatch.setattr("src.services._ai.api_runtime._invalid_model_ids", set())
    result = asyncio.run(DeepSeekAssistant().call_api())
    assert len(calls) == 1
    assert calls[0] == {"api_key": "deepseek-test-key", "base_url": "https://api.deepseek.com/v1"}
    assert requests[0]["model"] == "deepseek-flash"
    assert requests[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    if failure == "authentication":
        assert "鉴权失败" in result
        assert "ModelScope" not in result
    elif failure is None:
        assert result == "成功"


def test_missing_key_returns_configuration_message_before_request(deepseek_runtime, monkeypatch):
    config, _ = deepseek_runtime
    config.deepseek_api_key = ""

    def forbidden_client(**kwargs):
        pytest.fail("缺少 DeepSeek Key 时不得创建其他平台的客户端")

    monkeypatch.setattr(ai_support, "OpenAI", forbidden_client)
    assert "DeepSeek 官方上游未配置" in asyncio.run(DeepSeekAssistant().call_api())


def test_saved_group_model_is_replaced_without_changing_other_settings(deepseek_runtime, monkeypatch):
    import src.services._ai.config_runtime as config_runtime

    saved = []
    db = SimpleNamespace(
        get_config=lambda *_: {"model": "ZhipuAI/GLM-5", "voice_enable": False, "nickname": "原昵称"},
        upsert_config=lambda *args: saved.append(args[-1]),
    )
    monkeypatch.setattr(config_runtime, "_get_assistant_config_db", lambda: db)
    assistant = AIAssistantConfigRuntimeMixin()
    assistant.server_type, assistant.server_id = "group", 123
    assistant._migrate_legacy_config_file_to_db = lambda: None
    assistant._config = assistant._load_config()
    assert assistant.model == "deepseek-flash"
    assert saved[-1]["model"] == "deepseek-flash"
    assert saved[-1]["voice_enable"] is False
    assert saved[-1]["nickname"] == "原昵称"


def test_thinking_tool_result_keeps_reasoning_for_next_official_request(monkeypatch):
    import src.services._ai.tool_execution as tool_execution

    records = []

    async def execute(*_args):
        return {"success": True, "message": "执行成功", "data": None}

    monkeypatch.setattr(tool_execution.tool_registry, "execute_tool", execute)
    runtime = tool_execution.ToolExecutionMixin()
    runtime.msg_list = records
    runtime.add_message = records.append
    runtime.add_messages = records.extend
    tool_call = SimpleNamespace(id="probe_1", function=SimpleNamespace(name="integration_probe", arguments="{}"))
    message = SimpleNamespace(content="", reasoning_content="test reasoning", tool_calls=[tool_call])
    asyncio.run(runtime._execute_tool_calls(message, {}))
    assert records[0]["reasoning_content"] == "test reasoning"
    assert records[0]["tool_calls"][0]["id"] == "probe_1"
    assert records[1]["tool_call_id"] == "probe_1"


def test_forced_tool_uses_deepseek_supported_non_thinking_mode():
    from src.services._ai.tool_runtime import AIAssistantToolRuntimeMixin

    params = []

    async def no_mcp(_context):
        return []

    def create(**kwargs):
        params.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="结果", tool_calls=None))])

    runtime = AIAssistantToolRuntimeMixin()
    runtime.temperature = 1.0
    runtime.tools_enable = True
    runtime.add_message = lambda _record: None
    runtime._build_request_messages = lambda: [{"role": "user", "content": "测试"}]
    runtime._get_mcp_tools_schema_for_request = no_mcp
    runtime._get_openai_tools_schema = lambda **_: [{"type": "function", "function": {"name": "integration_probe", "parameters": {"type": "object", "properties": {}}}}]
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    result = asyncio.run(runtime._call_forced_tool_once(model="deepseek-flash", context={}, tool_name="integration_probe", exclude_categories=[], thinking_enable=True, client=client))
    assert result == "结果"
    assert params[0]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert params[0]["tool_choice"]["function"]["name"] == "integration_probe"


def test_final_tool_reply_keeps_reasoning_for_followup():
    from src.services._ai.tool_backends import ToolBackendMixin

    records = []
    runtime = ToolBackendMixin()
    runtime.add_message = records.append
    assert runtime._finalize_tool_loop_reply("完成", "test reasoning") == "完成"
    assert records == [{"role": "assistant", "content": "完成", "reasoning_content": "test reasoning"}]
