"""分层工具目录回归：模型先选类别、按需加载真实工具 schema。"""

import asyncio
from dataclasses import replace
import inspect
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


_BOOTED = False


@pytest.fixture(scope="module", autouse=True)
def _reset_vendor_activation_flags_after_module():
    yield
    import src.services.bison as bison_module
    import src.services.multincm as multincm_module
    import src.services.resolver as resolver_module

    bison_module._RUNTIME_ACTIVATED = False
    multincm_module._RUNTIME_ACTIVATED = False
    resolver_module._RUNTIME_ACTIVATED = False


def _boot():
    global _BOOTED
    if _BOOTED:
        return
    import bot  # noqa: F401
    from src.services import load_internal_services
    from src.services._ai.tool_catalog import ensure_tool_catalog_tools
    from src.support.core import service_bridge

    load_internal_services()
    service_bridge.init_service_tools()
    ensure_tool_catalog_tools()
    _BOOTED = True


def test_catalog_covers_all_registered_tools_without_duplicates():
    _boot()
    from src.services._ai.tool_catalog import NAV_TOOL_NAMES, TOOL_CATEGORIES, TOOL_CATEGORY_MAP
    from src.support.core import tool_registry

    mapped = [name for item in TOOL_CATEGORIES for name in item.tools]
    assert len(mapped) == len(set(mapped)) == len(TOOL_CATEGORY_MAP)
    registered = set(tool_registry.tools) - set(NAV_TOOL_NAMES) - {"get_current_time"}
    assert registered == set(TOOL_CATEGORY_MAP)
    assert all(item.key and item.title and item.description and item.tools for item in TOOL_CATEGORIES)


def test_all_service_tool_schemas_cover_declared_input_models():
    _boot()
    from src.support.core import service_bridge, tool_parameters_from_model, tool_registry

    drift = []
    for name, meta in service_bridge._service_tools.items():
        if meta.input_model is None:
            continue
        model_schema = tool_parameters_from_model(meta.input_model) or {}
        tool = tool_registry.get_tool(name)
        parameters = tool.parameters if tool is not None else {}
        properties = set(parameters.get("properties", {}))
        model_properties = set(model_schema.get("properties", {}))
        required = parameters.get("required", [])
        model_required = set(model_schema.get("required", []))
        if properties != model_properties:
            drift.append((
                name,
                "properties",
                sorted(properties - model_properties),
                sorted(model_properties - properties),
            ))
        if len(required) != len(set(required)) or set(required) != model_required:
            drift.append((
                name,
                "required",
                required,
                sorted(model_required),
            ))
    assert drift == []


def test_all_registered_tool_schemas_and_openai_projection_match():
    _boot()
    from src.support.core import tool_registry

    registered = tool_registry.tools
    assert len(registered) >= 100
    assert "suno_get_generation_progress" in registered

    for name, tool in registered.items():
        assert name == tool.name
        assert isinstance(tool.description, str) and tool.description.strip()
        assert isinstance(tool.parameters, dict)
        assert tool.parameters.get("type") == "object", name
        properties = tool.parameters.get("properties")
        required = tool.parameters.get("required", [])
        assert isinstance(properties, dict), name
        assert isinstance(required, list), name
        assert len(required) == len(set(required)), name
        assert set(required) <= set(properties), name
        assert callable(tool.handler), name
        assert inspect.iscoroutinefunction(tool.handler), name
        inspect.signature(tool.handler).bind({}, {})

    schemas = tool_registry.get_openai_tools_schema()
    names = [item["function"]["name"] for item in schemas]
    assert len(names) == len(set(names))
    assert set(names) == set(registered)
    for item in schemas:
        function = item["function"]
        tool = registered[function["name"]]
        assert item["type"] == "function"
        assert function["name"] == tool.name
        assert function["description"] == tool.description
        assert function["parameters"] == tool.parameters


def test_every_registered_business_tool_is_discoverable_through_catalog():
    _boot()
    from src.services._ai.tool_catalog import (
        NAV_TOOL_NAMES,
        TOOL_CATEGORIES,
        TOOL_CATEGORY_MAP,
        open_tool_category_handler,
    )
    from src.services._ai.tool_schema import ToolSchemaMixin
    from src.support.core import tool_registry

    business = set(tool_registry.tools) - set(NAV_TOOL_NAMES) - {"get_current_time"}
    assert business == set(TOOL_CATEGORY_MAP)
    assert len(business) >= 101
    assert TOOL_CATEGORY_MAP["suno_get_generation_progress"] == "music"

    covered = set()
    for category in TOOL_CATEGORIES:
        context = {}
        initial = ToolSchemaMixin()._get_openai_tools_schema(
            exclude_categories=[], tools_enable=True, context=context,
        )
        assert {item["function"]["name"] for item in initial} == set(NAV_TOOL_NAMES)

        opened = asyncio.run(open_tool_category_handler({"category": category.key}, context))
        assert opened["success"] is True, category.key
        assert opened["data"]["opened"] == [category.key]
        rows = opened["data"]["tools"]
        assert [row["name"] for row in rows] == list(category.tools)
        assert all(row["category"] == category.key for row in rows)
        covered.update(row["name"] for row in rows)

        loaded = ToolSchemaMixin()._get_openai_tools_schema(
            exclude_categories=[], tools_enable=True, context=context,
        )
        assert {item["function"]["name"] for item in loaded} == (
            set(NAV_TOOL_NAMES) | set(category.tools)
        )
    assert covered == business


def test_tool_permission_scope_and_schedule_metadata_are_consistent():
    _boot()
    from src.services._ai.tool_catalog import CATEGORY_BY_KEY, NAV_TOOL_NAMES
    from src.services._ai.tool_schema import PRIVATE_TOOL_NAMES
    from src.services._schedule.capabilities import get_tool_schedule_capability
    from src.services.feature_catalog import feature_for_tool
    from src.support.core import READ_ONLY_TOOL_NAMES, Services, service_bridge, tool_registry

    registered = tool_registry.tools
    assert set(READ_ONLY_TOOL_NAMES) <= set(registered)
    assert PRIVATE_TOOL_NAMES == set(NAV_TOOL_NAMES) | set(CATEGORY_BY_KEY["context"].tools)
    assert set(service_bridge._service_tools) <= set(registered)

    service_values = {item.value for item in Services}
    for name, tool in registered.items():
        assert isinstance(tool.category, str) and tool.category
        assert isinstance(tool.require_admin, bool)
        assert isinstance(tool.require_owner, bool)
        assert tool.service_type is None or tool.service_type in service_values
        assert type(tool.points_cost) is int and tool.points_cost >= 0
        if tool.points_cost:
            assert str(tool.points_reason).strip()
            assert str(tool.points_insufficient_message).strip()

        capability = get_tool_schedule_capability(name, tool=tool)
        assert isinstance(capability["enabled"], bool)
        assert capability["mode"] and capability["delivery_mode"] and capability["risk_level"]
        expected_risk = "protected" if tool.require_admin or tool.require_owner else "normal"
        assert capability["risk_level"] == expected_risk, name

        meta = service_bridge._service_tools.get(name)
        if meta is None:
            assert feature_for_tool(tool) is None
            continue
        assert tool.service_type == meta.service_type
        assert tool.description == meta.desc
        assert tool.parameters == meta.parameters
        assert tool.require_admin == meta.require_admin
        assert tool.require_owner == meta.require_owner
        assert tool.points_cost == meta.points_cost
        assert tool.points_reason == meta.points_reason
        assert tool.points_insufficient_message == meta.points_insufficient_message
        feature = feature_for_tool(tool)
        assert feature is not None and feature.service.value == meta.service_type

    assert {
        name for name, tool in registered.items() if tool_registry.is_read_only(tool)
    } == set(READ_ONLY_TOOL_NAMES)

    async def check_permissions():
        for name, tool in registered.items():
            if tool.require_owner:
                allowed, _ = await tool_registry.check_permission(
                    tool, {"group_id": 123, "user_id": 7, "member_role": "admin"},
                )
                assert allowed is False, name
                allowed, _ = await tool_registry.check_permission(
                    tool, {"group_id": 123, "user_id": 7, "member_role": "owner"},
                )
                assert allowed is True, name
            elif tool.require_admin:
                allowed, _ = await tool_registry.check_permission(
                    tool, {"group_id": 123, "user_id": 7, "member_role": "member"},
                )
                assert allowed is False, name
                for role in ("admin", "owner"):
                    allowed, _ = await tool_registry.check_permission(
                        tool, {"group_id": 123, "user_id": 7, "member_role": role},
                    )
                    assert allowed is True, (name, role)
            else:
                allowed, _ = await tool_registry.check_permission(
                    tool, {"group_id": 123, "user_id": 7, "member_role": "member"},
                )
                assert allowed is True, name

            allowed, message = await tool_registry.check_permission(tool, {"user_id": 7})
            if tool.require_admin or tool.require_owner:
                assert allowed is False and "群聊" in message, name
            else:
                assert allowed is True, name

    asyncio.run(check_permissions())


def test_every_registered_tool_has_stable_result_shell_without_real_handler_call():
    _boot()
    from src.support.core import ToolRegistry, tool_registry

    class PointsDB:
        def get_points_refund(self, **kwargs):
            return False

        def apply_points_cost(self, **kwargs):
            return True, 100, False

        def refund_points_cost(self, **kwargs):
            return 0

    async def get_group_member_info(*args, **kwargs):
        return {"role": "owner"}

    probes = ToolRegistry()
    calls = []
    for name, tool in tool_registry.tools.items():
        async def stub(args, context, _name=name):
            calls.append((_name, context.get("_contract_failure", False)))
            if context.get("_contract_failure"):
                return {"success": False, "message": f"{_name} contract failure"}
            return {"success": True, "message": f"{_name} contract success"}

        probes.register(replace(tool, handler=stub))

    event = NS(self_id=99, group_id=123, user_id=7, message_id=42)
    context = {
        "event": event,
        "bot": NS(get_group_member_info=get_group_member_info),
        "group_db": PointsDB(),
        "group_id": 123,
        "user_id": 7,
        "self_id": 99,
        "message_id": 42,
        "message": "请执行测试",
        "member_role": "owner",
        "service_config": {"tools_enable": True},
    }

    async def run_probes():
        for name in probes.tools:
            success = await probes.execute_tool(name, {}, context, _approved=True)
            assert success.get("success") is True, (name, success)
            assert isinstance(success.get("message"), str) and success["message"].strip()
            assert isinstance(success.get("data"), dict), (name, success)

            failure = await probes.execute_tool(
                name, {}, {**context, "_contract_failure": True}, _approved=True,
            )
            assert failure.get("success") is False, (name, failure)
            assert isinstance(failure.get("message"), str) and failure["message"].strip()
            assert isinstance(failure.get("data"), dict), (name, failure)

    asyncio.run(run_probes())
    assert calls == [
        (name, expected)
        for name in probes.tools
        for expected in (False, True)
    ]


def test_farm_tools_expose_input_model_schema_to_model():
    _boot()
    from src.support.core import tool_registry

    plan = tool_registry.get_tool("plan_farm")
    assert "steps" in plan.parameters.get("properties", {})
    assert "steps" in plan.parameters.get("required", [])
    assert "经营步骤" in plan.parameters["properties"]["steps"].get("description", "")
    query = tool_registry.get_tool("query_farm")
    assert "view" in query.parameters.get("properties", {})


def test_initial_request_only_has_catalog_navigation_and_directory_prompt():
    _boot()
    from src.services._ai.tool_catalog import NAV_TOOL_NAMES, build_catalog_prompt
    from src.services._ai.tool_schema import ToolSchemaMixin

    context = {
        "message": "雪豹你点一首钢琴曲，随便点一首，然后你把它扒下来",
        "service_config": {"_resolved_task": {"request": "点一首钢琴曲并扒谱"}},
    }
    schemas = ToolSchemaMixin()._get_openai_tools_schema(
        exclude_categories=[], tools_enable=True, context=context,
    )
    assert {item["function"]["name"] for item in schemas} == set(NAV_TOOL_NAMES)
    prompt = build_catalog_prompt(context)
    for key in ("context", "music", "image", "memes", "farm", "games", "schedule", "group", "help"):
        assert f"- {key}｜" in prompt
    assert "open_tool_category" in prompt and "search_tools" in prompt
    assert "点一首钢琴曲并扒谱" in prompt


def test_open_tool_category_loads_full_schemas_on_next_request():
    _boot()
    from src.services._ai.tool_catalog import NAV_TOOL_NAMES, open_tool_category_handler
    from src.services._ai.tool_schema import ToolSchemaMixin

    context = {"message": "雪豹你点一首钢琴曲，随便点一首，然后你把它扒下来"}
    ToolSchemaMixin()._get_openai_tools_schema(
        exclude_categories=[], tools_enable=True, context=context,
    )
    result = asyncio.run(open_tool_category_handler({"category": "music"}, context))
    assert result["success"] is True
    assert "audio2midi_transcribe" in result["message"]
    schemas = ToolSchemaMixin()._get_openai_tools_schema(
        exclude_categories=[], tools_enable=True, context=context,
    )
    names = {item["function"]["name"] for item in schemas}
    assert set(NAV_TOOL_NAMES) | {
        "audio2midi_transcribe", "multincm_search_song", "multincm_get_song_url", "multincm_upload_song",
        "suno_generate_music", "suno_generate_lyrics",
    } <= names
    assert "query_farm" not in names
    audio = next(item for item in schemas if item["function"]["name"] == "audio2midi_transcribe")
    assert audio["function"]["parameters"]["properties"]


def test_search_tools_matches_natural_language_and_loads_schema():
    _boot()
    from src.services._ai.tool_catalog import open_tool_category_handler, search_tools_handler
    from src.services._ai.tool_schema import ToolSchemaMixin

    context = {"message": "随便"}
    ToolSchemaMixin()._get_openai_tools_schema(
        exclude_categories=[], tools_enable=True, context=context,
    )
    result = asyncio.run(search_tools_handler({"query": "把音频扒下来转成 MIDI"}, context))
    matched = [row["name"] for row in result["data"]["matches"]]
    assert matched and matched[0] == "audio2midi_transcribe"
    names = {
        item["function"]["name"] for item in ToolSchemaMixin()._get_openai_tools_schema(
            exclude_categories=[], tools_enable=True, context=context,
        )
    }
    assert "audio2midi_transcribe" in names

    farm = asyncio.run(search_tools_handler({"query": "作物还要多久成熟"}, context))
    assert "query_farm" in {row["name"] for row in farm["data"]["matches"]}
    image = asyncio.run(search_tools_handler({"query": "画一张图生成图片"}, context))
    assert "generate_image" in {row["name"] for row in image["data"]["matches"]}

    unknown = asyncio.run(open_tool_category_handler({"category": "not_a_category"}, context))
    assert unknown["success"] is True and unknown["data"]["opened"] == []
    assert "audio2midi_transcribe" in unknown["message"] or "music" in unknown["message"]


def test_tool_loop_refreshes_tools_after_open_category():
    _boot()
    from src.services._ai.api_runtime import AIAssistantApiRuntimeMixin
    from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
    from src.services._ai.tool_runtime import AIAssistantToolRuntimeMixin

    class Runtime(AIAssistantDialogRuntimeMixin, AIAssistantApiRuntimeMixin, AIAssistantToolRuntimeMixin):
        tools_enable = True
        temperature = 1.0

        def __init__(self):
            self.msg_list = [
                {"role": "system", "content": "system"},
                {"role": "user", "content": "雪豹你点一首钢琴曲，然后把它扒下来"},
            ]

    runtime = Runtime()
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        message = NS(content="已经找到扒谱工具了。", tool_calls=None)
        return NS(choices=[NS(message=message)])

    client = NS(chat=NS(completions=NS(create=create)))
    first = NS(content="", tool_calls=[NS(
        id="call_open",
        function=NS(name="open_tool_category", arguments=json.dumps({"category": "music"})),
    )])
    context = {
        "message": "雪豹你点一首钢琴曲，然后把它扒下来",
        "user_id": 7, "group_id": 123, "self_id": 99,
        "service_config": {"tool_orchestrator": "langgraph"},
    }
    initial = runtime._get_openai_tools_schema(
        exclude_categories=[], tools_enable=True, context=context,
    )
    assert {item["function"]["name"] for item in initial} == {"open_tool_category", "search_tools"}
    reply = asyncio.run(runtime._run_tool_loop(
        first_message=first, context=context,
        model="deepseek-flash", client=client, temperature=1.0,
        exclude_categories=[], tools_enable=True, thinking_enable=False,
    ))
    assert reply == "已经找到扒谱工具了。"
    assert len(requests) == 1
    sent_tools = {item["function"]["name"] for item in requests[0]["tools"]}
    assert {"open_tool_category", "search_tools", "audio2midi_transcribe",
            "multincm_search_song", "multincm_get_song_url"} <= sent_tools
    assert "query_farm" not in sent_tools
    system_texts = [item.get("content") or "" for item in requests[0]["messages"] if item.get("role") == "system"]
    assert any("【工具目录（分层按需加载）】" in text and "（已打开）" in text for text in system_texts)


def test_private_catalog_only_exposes_personal_tools_and_identity_check_accepts_private_event():
    _boot()
    from types import SimpleNamespace as NS
    from src.services._ai.tool_schema import PRIVATE_TOOL_NAMES, ToolSchemaMixin
    from src.services.operations import guard_tool
    from src.support.core import tool_registry

    from src.services._ai.tool_catalog import NAV_TOOL_NAMES, build_catalog_prompt, open_tool_category_handler

    private_event = NS(self_id=99, user_id=7, message_id=5, reply=None)
    context = {"event": private_event, "group_id": 0, "self_id": 99, "user_id": 7, "message": "查一下之前说过什么"}
    schemas = ToolSchemaMixin()._get_openai_tools_schema(
        exclude_categories=[], tools_enable=True, context=context,
    )
    assert {item["function"]["name"] for item in schemas} == set(NAV_TOOL_NAMES)
    prompt = build_catalog_prompt(context)
    assert "context｜上下文与记忆" in prompt
    assert "games｜" not in prompt and "farm｜" not in prompt and "memes｜" not in prompt
    opened = asyncio.run(open_tool_category_handler({"category": "context"}, context))
    assert opened["success"] is True
    loaded = {row["name"] for row in opened["data"]["tools"]}
    assert loaded == set(PRIVATE_TOOL_NAMES) - set(NAV_TOOL_NAMES)
    blocked = asyncio.run(open_tool_category_handler({"category": "games"}, context))
    assert blocked["data"]["opened"] == []
    schema_after = ToolSchemaMixin()._get_openai_tools_schema(
        exclude_categories=[], tools_enable=True, context=context,
    )
    names = {item["function"]["name"] for item in schema_after}
    assert names == set(PRIVATE_TOOL_NAMES)
    assert "query_farm" not in names and "start_werewolf_game" not in names and "save_meme" not in names
    open_tool = tool_registry.get_tool("open_tool_category")
    assert asyncio.run(guard_tool(tool_registry, open_tool, {"category": "context"}, context)) is None
    group_event = NS(self_id=99, user_id=7, group_id=123, message_id=5, reply=None)
    bad = asyncio.run(guard_tool(tool_registry, open_tool, {"category": "context"},
                                 {"event": group_event, "group_id": 456, "self_id": 99, "user_id": 7}))
    assert bad and "身份不一致" in bad["message"]


def test_save_meme_and_progress_tool_parameter_contracts():
    _boot()
    from src.support.core import tool_registry

    save_params = tool_registry.get_tool("save_meme").parameters
    assert "target_message_id" in save_params.get("properties", {})
    assert "message_id" not in save_params.get("properties", {})
    progress = tool_registry.get_tool("get_image_generation_progress").parameters
    assert "message_id" in progress.get("properties", {})
    inspect = tool_registry.get_tool("inspect_message_media").parameters
    assert "message_id" in inspect.get("properties", {}) and "message_id" in inspect.get("required", [])
