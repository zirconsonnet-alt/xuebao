"""AI 工具 schema 获取辅助。"""

from contextlib import AsyncExitStack
from typing import Any, Dict, Iterable, List

from src.support.ai import build_mcp_tooling, coerce_server_configs, config
from src.support.core import tool_registry

from .task_policy import plan_schema
from .common import _default_excluded_tool_names
from .tool_catalog import (
    NAV_TOOL_NAMES,
    available_catalog,
    build_catalog_prompt,
    catalog_state,
    ensure_tool_catalog_tools,
)

# 私聊只能直接使用个人范围的会话/记忆/历史能力；群游戏、群提醒、群表情库等不在私聊目录暴露。
PRIVATE_TOOL_NAMES = frozenset(NAV_TOOL_NAMES) | frozenset({
    "find_messages", "search_chat_history", "inspect_message_media",
    "search_long_term_memory", "remember_long_term_memory",
    "forget_long_term_memory", "update_long_term_memory",
})


class ToolSchemaMixin:
    @classmethod
    def _apply_effective_tool_prompt(cls, request_messages, tools):
        if not request_messages or not isinstance(request_messages[0], dict):
            return
        content = str(request_messages[0].get('content') or '')
        start = '【可用工具清单开始】'
        end = '【可用工具清单结束】'
        if start not in content or end not in content:
            return
        before, rest = content.split(start, 1)
        _, after = rest.split(end, 1)
        request_messages[0] = {**request_messages[0], "content": before + after}

    def _filter_openai_tools_schema(
        self,
        tools: Iterable[Dict[str, Any]],
        exclude_tool_names: List[str] = None,
    ) -> List[Dict[str, Any]]:
        excluded = set(_default_excluded_tool_names)
        excluded.update(exclude_tool_names or [])
        if not excluded:
            return list(tools or [])

        filtered_tools: List[Dict[str, Any]] = []
        for tool in tools or []:
            function = tool.get("function") or {}
            if function.get("name") in excluded:
                continue
            filtered_tools.append(tool)
        return filtered_tools

    @classmethod
    def _append_tool_catalog_prompt(cls, request_messages, context):
        if not request_messages:
            return request_messages
        prompt = build_catalog_prompt(context or {})
        if not prompt:
            return request_messages
        return [*request_messages, {"role": "system", "content": prompt}]

    def _available_tool_schemas(
        self,
        *,
        exclude_categories: List[str],
        exclude_tool_names: List[str],
        context: Dict[str, Any],
    ) -> List[Dict[str, Any]]:
        ensure_tool_catalog_tools()
        effective_exclude_tool_names = list(_default_excluded_tool_names)
        effective_exclude_tool_names.extend(exclude_tool_names or [])
        mcp_tools = (context or {}).get("mcp_tools_schema") or []
        schemas = tool_registry.get_openai_tools_schema(exclude_categories, effective_exclude_tool_names)
        manager, group_id = (context or {}).get('service_manager'), (context or {}).get('group_id')
        if manager is not None and group_id:
            from src.services.feature_catalog import feature_for_tool, feature_enabled
            group = manager.get_group(group_id, self_id=context.get('self_id'))
            schemas = [schema for schema in schemas if (feature := feature_for_tool(tool_registry.get_tool(schema['function']['name']))) is None or feature_enabled(group, feature, manager)]
        schemas.extend(item for item in self._filter_openai_tools_schema(mcp_tools, effective_exclude_tool_names)
                       if not tool_registry.get_tool(item["function"]["name"]))
        if (context or {}).get("_native_parts"):
            schemas = [item for item in schemas if item["function"]["name"] != "describe_image"]
        if context.get("event") is not None and not int(context.get("group_id") or 0):
            schemas = [item for item in schemas if item["function"]["name"] in PRIVATE_TOOL_NAMES]
        # 只做硬权限/功能开关过滤，所有保留下来的工具都进入目录，不再按关键词隐藏。
        deduped: List[Dict[str, Any]] = []
        seen = set()
        for item in schemas:
            name = item["function"]["name"]
            if name in seen:
                continue
            seen.add(name)
            deduped.append(item)
        return deduped

    def _get_openai_tools_schema(
        self,
        *,
        exclude_categories: List[str],
        tools_enable: bool,
        context: Dict[str, Any],
        exclude_tool_names: List[str] = None,
    ) -> List[Dict[str, Any]]:
        if not tools_enable:
            return [tool for tool in tool_registry.get_openai_tools_schema() if tool['function']['name'] == 'show_feature_menu']
        context = context if isinstance(context, dict) else {}
        pool = self._available_tool_schemas(
            exclude_categories=exclude_categories,
            exclude_tool_names=exclude_tool_names,
            context=context,
        )
        context["_tool_catalog_available"] = [item["function"]["name"] for item in pool]
        context["_tool_catalog_descriptions"] = {
            item["function"]["name"]: str((item.get("function") or {}).get("description") or "")
            for item in pool
        }
        state = catalog_state(context)
        selected_names = set(NAV_TOOL_NAMES) | set(state["loaded"])
        for item, names in available_catalog(context["_tool_catalog_available"]):
            if item.key in state["opened"]:
                selected_names.update(names)
        required = str(context.get("_required_tool") or "")
        if required:
            selected_names.add(required)
        selected = [item for item in pool if item["function"]["name"] in selected_names]
        return plan_schema(selected, context)

    async def _get_mcp_tools_schema_for_request(self, context: Dict[str, Any]) -> List[Dict[str, Any]]:
        service_config = (context or {}).get("service_config") or {}
        raw_mcp_servers = service_config.get("mcp_servers", getattr(config, "mcp_servers", []))
        mcp_servers = coerce_server_configs(raw_mcp_servers)
        if not mcp_servers:
            return []

        try:
            async with AsyncExitStack() as stack:
                tooling = await build_mcp_tooling(servers=mcp_servers, exit_stack=stack)
                return list(tooling.get("mcp_tools_schema") or [])
        except Exception as exc:
            print(f"[MCP] 获取 tools schema 失败：{exc}")
            return []


__all__ = ["ToolSchemaMixin"]
