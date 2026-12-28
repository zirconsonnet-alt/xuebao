import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.services._ai.tool_execution import ToolExecutionMixin
from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
from src.services._ai.common import config
from src.services._ai.tool_runtime import AIAssistantToolRuntimeMixin
import src.services._ai.tool_execution as tool_execution_module


def assert_valid_tool_history(messages):
    pending = set()
    for record in messages:
        if record.get("role") == "tool":
            assert record.get("tool_call_id") in pending, messages
            pending.remove(record["tool_call_id"])
        else:
            assert not pending, messages
            pending = {call["id"] for call in record.get("tool_calls", [])}
    assert not pending, messages


class HistoryRuntime(AIAssistantDialogRuntimeMixin, ToolExecutionMixin, AIAssistantApiRuntimeMixin):
    def __init__(self):
        self.msg_list = [{"role": "system", "content": "系统提示"}]


def tool_exchange(ids=("call_1",), content="result"):
    return [
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": call_id, "type": "function", "function": {"name": "probe", "arguments": "{}"}}
            for call_id in ids
        ]},
        *[{"role": "tool", "tool_call_id": call_id, "content": content} for call_id in ids],
    ]


def test_count_truncation_never_keeps_orphan_tool_result(monkeypatch):
    monkeypatch.setattr(config, "max_msg_count", 5)
    runtime = HistoryRuntime()
    runtime.msg_list.extend(tool_exchange())
    for _ in range(4):
        runtime.add_message({"role": "user", "content": "继续"})
        assert_valid_tool_history(runtime.msg_list)


def test_length_truncation_removes_whole_tool_exchange(monkeypatch):
    monkeypatch.setattr(config, "max_total_length", 20)
    runtime = HistoryRuntime()
    runtime.msg_list.extend(tool_exchange(("a", "b"), content="long-result"))
    runtime.add_message({"role": "user", "content": "新的问题"})
    assert_valid_tool_history(runtime.msg_list)


def test_cleanup_removes_leading_orphan_and_incomplete_parallel_exchange():
    runtime = HistoryRuntime()
    runtime.msg_list.extend([
        {"role": "tool", "tool_call_id": "orphan", "content": "stale"},
        *tool_exchange(("a", "b"))[:-1],
        {"role": "user", "content": "继续对话"},
    ])
    runtime.clean_invalid_tool_calls()
    assert_valid_tool_history(runtime.msg_list)
    assert runtime.msg_list[-1]["content"] == "继续对话"


@pytest.mark.parametrize("count,length", [(2, 1), (5, 20), (40, 32000)])
def test_latest_parallel_exchange_is_kept_atomic_at_all_budgets(monkeypatch, count, length):
    monkeypatch.setattr(config, "max_msg_count", count)
    monkeypatch.setattr(config, "max_total_length", length)
    runtime = HistoryRuntime()
    runtime.add_messages(tool_exchange(("a", "b", "c"), content="result"))
    assert_valid_tool_history(runtime.msg_list)
    assert len([m for m in runtime.msg_list if m["role"] == "tool"]) == 3


def test_request_builder_heals_stale_history_without_mutating_input():
    runtime = HistoryRuntime()
    records = [{"role": "tool", "tool_call_id": "old", "content": "stale"}, {"role": "user", "content": "hello"}]
    request = runtime._build_request_messages(records)
    assert_valid_tool_history(request)
    assert records[0]["role"] == "tool"
    assert request[-1]["content"] == "hello"


def make_tool_message(name, call_id, arguments="{}"):
    return SimpleNamespace(content="", tool_calls=[SimpleNamespace(
        id=call_id, function=SimpleNamespace(name=name, arguments=arguments),
    )])


class LoopRuntime(AIAssistantDialogRuntimeMixin, AIAssistantApiRuntimeMixin, AIAssistantToolRuntimeMixin):
    temperature = 1.0
    tools_enable = True

    def __init__(self):
        self.msg_list = [{"role": "system", "content": "system"}]
        self.feedback = []

    async def send_text(self, message):
        self.feedback.append(message)

    def _get_openai_tools_schema(self, **kwargs):
        return []


@pytest.mark.parametrize("backend", ["internal", "langgraph"])
@pytest.mark.parametrize("success", [True, False])
@pytest.mark.parametrize("max_rounds", [1, 6])
def test_legacy_config_cannot_switch_graph_or_break_atomic_history(monkeypatch, backend, success, max_rounds):
    runtime = LoopRuntime()
    executed = []
    requested = []

    async def execute(name, arguments, context):
        executed.append(name)
        return {"success": success, "message": "完成" if success else "失败"}

    def create(**kwargs):
        assert_valid_tool_history(kwargs["messages"])
        requested.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="完成" if success else "这次没办成，得管理员来操作才行。", tool_calls=None))])

    monkeypatch.setattr(tool_execution_module.tool_registry, "execute_tool", execute)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    result = asyncio.run(runtime._run_tool_loop(
        first_message=make_tool_message("probe", "one"),
        context={"service_config": {"tool_orchestrator": backend, "tool_max_rounds": max_rounds}}, model="deepseek-flash", client=client,
        temperature=1.0, exclude_categories=[], tools_enable=True, thinking_enable=False,
    ))
    assert executed == ["probe"]
    assert len(requested) == 1
    assert runtime.feedback == []
    assert result == ("完成" if success else "这次没办成，得管理员来操作才行。")
    guidance = [str(item.get("content") or "") for item in requested[0]["messages"] if item.get("role") == "system"]
    if success:
        assert not any("上一轮工具调用没有成功" in text for text in guidance)
    else:
        assert any("上一轮工具调用没有成功" in text and "权限不足" in text for text in guidance)
    assert_valid_tool_history(runtime.msg_list)


def test_tool_loop_has_no_hardcoded_failure_fallback():
    from src.services._ai.tool_backends import FAILURE_REPLY_RULE, ToolBackendMixin
    assert not hasattr(ToolBackendMixin, "_tool_failure_fallback")
    assert not hasattr(ToolBackendMixin, "_tool_failure_short_circuit")
    assert "不要声称" in FAILURE_REPLY_RULE and "权限不足" in FAILURE_REPLY_RULE


@pytest.mark.parametrize("backend", ["internal", "langgraph"])
def test_failed_tool_with_empty_model_reply_stays_silent_instead_of_hardcoded_fallback(monkeypatch, backend):
    runtime = LoopRuntime()

    async def execute(*args):
        return {"success": False, "message": "权限不足: 此操作需要管理员权限"}

    def create(**kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=None))])

    monkeypatch.setattr(tool_execution_module.tool_registry, "execute_tool", execute)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    result = asyncio.run(runtime._run_tool_loop(
        first_message=make_tool_message("probe", "one"),
        context={"service_config": {"tool_orchestrator": backend}}, model="deepseek-flash", client=client,
        temperature=1.0, exclude_categories=[], tools_enable=True, thinking_enable=False,
    ))
    assert result == ""
    assert "权限" not in result and "暂时" not in result


@pytest.mark.parametrize("backend", ["internal", "langgraph"])
def test_post_tool_api_error_returns_completed_result_without_reexecution(monkeypatch, backend):
    import httpx
    from openai import BadRequestError

    runtime = LoopRuntime()
    executed = []

    async def execute(*args):
        executed.append(1)
        return {"success": True, "message": "已发送合成结果"}

    def create(**kwargs):
        assert_valid_tool_history(kwargs["messages"])
        raise BadRequestError("provider rejected request", response=httpx.Response(400, request=httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions")), body={})

    monkeypatch.setattr(tool_execution_module.tool_registry, "execute_tool", execute)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    result = asyncio.run(runtime._run_tool_loop(first_message=make_tool_message("probe", "one"), context={"service_config": {"tool_orchestrator": backend}}, model="deepseek-flash", client=client, temperature=1.0, exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert result == "已发送合成结果"
    assert executed == [1]
    assert not runtime.feedback
    assert_valid_tool_history(runtime.msg_list)


@pytest.mark.parametrize("backend", ["internal", "langgraph"])
def test_multiple_rounds_and_parallel_results_at_history_boundary(monkeypatch, backend):
    runtime = LoopRuntime()
    monkeypatch.setattr(config, "max_msg_count", 40)
    for index in range(39):
        runtime.add_message({"role": "user" if index % 2 == 0 else "assistant", "content": "旧消息"})
    executed = []
    requests = []

    async def execute(name, args, context):
        executed.append(context["_tool_call_id"])
        runtime.add_message({"role": "user", "content": "执行期间另一条消息"})
        return {"success": True, "message": "完成"}

    def create(**kwargs):
        assert_valid_tool_history(kwargs["messages"])
        requests.append(kwargs)
        message = make_tool_message("probe", "next") if len(requests) == 1 else SimpleNamespace(content="全部完成", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    monkeypatch.setattr(tool_execution_module.tool_registry, "execute_tool", execute)
    message = make_tool_message("probe", "a")
    message.tool_calls.extend(make_tool_message("probe", "b").tool_calls)
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    result = asyncio.run(runtime._run_tool_loop(first_message=message, context={"service_config": {"tool_orchestrator": backend}}, model="deepseek-flash", client=client, temperature=1.0, exclude_categories=[], tools_enable=True, thinking_enable=False))
    assert result == "全部完成"
    assert executed == ["a", "b", "next"]
    assert len(requests) == 2
    assert_valid_tool_history(runtime.msg_list)


@pytest.mark.parametrize("backend", ["internal", "langgraph"])
@pytest.mark.parametrize("entry", ["forced", "stream"])
def test_forced_and_stream_entries_use_atomic_tool_history(monkeypatch, backend, entry):
    runtime = LoopRuntime()
    monkeypatch.setattr(config, "max_msg_count", 5)
    for _ in range(4):
        runtime.add_message({"role": "user", "content": "旧消息"})
    executed = []
    requests = []

    async def execute(name, args, context):
        executed.append((name, args))
        return {"success": True, "message": "完成"}

    async def no_mcp(_context):
        return []

    def create(**kwargs):
        assert_valid_tool_history(kwargs["messages"])
        requests.append(kwargs)
        if len(requests) == 1:
            if entry == "stream":
                return [SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None, tool_calls=[SimpleNamespace(index=0, id="stream_1", function=SimpleNamespace(name="probe", arguments='{"value":'))]))]), SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=None, tool_calls=[SimpleNamespace(index=0, id=None, function=SimpleNamespace(name=None, arguments='1}'))]))])]
            return SimpleNamespace(choices=[SimpleNamespace(message=make_tool_message("probe", "forced_1", '{"value":1}'))])
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="完成", tool_calls=None))])

    monkeypatch.setattr(tool_execution_module.tool_registry, "execute_tool", execute)
    monkeypatch.setattr(runtime, "_get_mcp_tools_schema_for_request", no_mcp)
    monkeypatch.setattr(runtime, "_get_openai_tools_schema", lambda **kwargs: [{"type": "function", "function": {"name": "probe", "parameters": {"type": "object", "properties": {"value": {"type": "integer"}}}}}])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    context = {"service_config": {"tool_orchestrator": backend}}
    if entry == "forced":
        result = asyncio.run(runtime._call_forced_tool_once(model="deepseek-flash", context=context, tool_name="probe", exclude_categories=[], thinking_enable=False, client=client))
    else:
        result = asyncio.run(runtime._call_api_stream({"model": "deepseek-flash", "messages": runtime._build_request_messages()}, context, client, "deepseek-flash", [], True, False))
    assert result == "完成"
    assert executed == [("probe", {"value": 1})]
    assert len(requests) == 2
    assert_valid_tool_history(runtime.msg_list)


@pytest.mark.parametrize("arguments", ["[", "[]", "null", "1", '"text"'])
def test_invalid_tool_arguments_never_execute_handler(monkeypatch, arguments):
    runtime = LoopRuntime()

    async def forbidden(*args):
        pytest.fail("参数无效时不能执行工具")

    monkeypatch.setattr(tool_execution_module.tool_registry, "execute_tool", forbidden)
    result = asyncio.run(runtime._execute_tool_calls(make_tool_message("probe", "invalid", arguments), {}))
    assert result["any_failed"]
    assert_valid_tool_history(runtime.msg_list)


def test_same_call_is_not_executed_twice_after_history_changes(monkeypatch):
    runtime = LoopRuntime()
    count = []

    async def execute(*args):
        count.append(1)
        return {"success": True, "message": "完成"}

    monkeypatch.setattr(tool_execution_module.tool_registry, "execute_tool", execute)
    context = {}
    message = make_tool_message("probe", "same")
    asyncio.run(runtime._execute_tool_calls(message, context))
    runtime.msg_list = [{"role": "system", "content": "system"}]
    asyncio.run(runtime._execute_tool_calls(message, context))
    assert count == [1]
    assert_valid_tool_history(runtime.msg_list)


def test_graph_runtime_error_does_not_restart_tool_execution(monkeypatch):
    runtime = LoopRuntime()

    async def fail(**kwargs):
        raise RuntimeError("模型阶段失败")

    async def forbidden(**kwargs):
        pytest.fail("运行阶段异常不允许重跑另一套工具后端")

    monkeypatch.setattr(runtime, "_run_tool_loop_langgraph", fail)
    assert not hasattr(runtime, "_run_tool_loop_internal")
    with pytest.raises(RuntimeError, match="模型阶段失败"):
        asyncio.run(runtime._run_tool_loop(first_message=make_tool_message("probe", "one"), context={"service_config": {"tool_orchestrator": "langgraph"}}, model="deepseek-flash", client=None, temperature=1.0, exclude_categories=[], tools_enable=True, thinking_enable=False))


def test_all_registered_tool_names_survive_repeated_long_history(monkeypatch):
    import bot  # 与实际启动保持同一插件加载顺序，防止供应商先行加载 datastore。
    from src.services import load_internal_services
    from src.support.core import service_bridge, tool_registry
    load_internal_services()
    service_bridge.init_service_tools()
    schemas = tool_registry.get_openai_tools_schema()
    assert len(schemas) >= 62
    runtime = LoopRuntime()
    monkeypatch.setattr(config, "max_msg_count", 40)
    monkeypatch.setattr(config, "max_total_length", 320)
    calls = []

    async def execute(name, arguments, context):
        assert tool_registry.get_tool(name) is not None
        calls.append(name)
        return {"success": True, "message": "完成", "data": "x" * 80}

    monkeypatch.setattr(tool_registry, "execute_tool", execute)
    for cycle in range(3):
        for index, schema in enumerate(schemas):
            name = schema["function"]["name"]
            runtime.add_message({"role": "user", "content": "新的请求"})
            asyncio.run(runtime._execute_tool_calls(make_tool_message(name, f"{cycle}_{index}"), {}))
            assert_valid_tool_history(runtime._build_request_messages())
    assert len(calls) == len(schemas) * 3
