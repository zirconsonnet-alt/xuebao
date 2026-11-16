"""AI 工具执行辅助。"""

import json
import re
from typing import Any, Dict, List

from src.support.core import tool_registry

from .tool_rendering import ToolResultRenderMixin
from .message_history import tool_history_blocks


class ToolExecutionMixin(ToolResultRenderMixin):
    @staticmethod
    def _resolve_scheduled_music_selection(arguments: Dict[str, Any], context: Dict[str, Any]) -> Dict[str, Any]:
        if arguments.get("tool_name") not in {"multincm_get_song_url", "multincm_upload_song"}:
            return arguments
        music_args = arguments.get("tool_arguments")
        results = context.get("_music_search_results") or []
        if not isinstance(music_args, dict) or not results:
            return arguments
        try:
            selection = int(music_args.get("song_id"))
            actual_ids = [int(item["id"]) for item in results]
        except (TypeError, ValueError, KeyError):
            return arguments
        # 已是真实 ID 时保持原值；仅把本轮搜索结果中的有效序号固化为真实 ID。
        if selection in actual_ids or not 1 <= selection <= len(actual_ids):
            return arguments
        return {**arguments, "tool_arguments": {**music_args, "song_id": actual_ids[selection - 1]}}

    @staticmethod
    def _normalize_scheduled_target_name(raw_name: Any) -> str:
        return str(raw_name or "").strip()

    def _get_scheduled_tool_targets(self, context: Dict[str, Any]) -> set[str]:
        scheduled_targets = context.get("_scheduled_tool_targets")
        if isinstance(scheduled_targets, set):
            return scheduled_targets
        normalized_targets = {str(item).strip() for item in (scheduled_targets or []) if str(item).strip()}
        context["_scheduled_tool_targets"] = normalized_targets
        return normalized_targets

    def _build_scheduled_tool_skip_result(self, tool_name: str) -> Dict[str, Any]:
        return {
            "success": True,
            "message": f"已创建对应定时任务，本轮跳过即时执行：{tool_name}",
            "data": {
                "tool": tool_name,
                "skipped": True,
                "reason": "scheduled_same_round",
            },
        }

    def _has_recorded_tool_results(self, message) -> bool:
        tool_calls = getattr(message, "tool_calls", None) or []
        if not tool_calls:
            return False

        expected_ids = [tool_call.id for tool_call in tool_calls if getattr(tool_call, "id", None)]
        if not expected_ids:
            return False

        return any(
            block[0].get("role") == "assistant"
            and {call.get("id") for call in block[0].get("tool_calls", [])} == set(expected_ids)
            for block in tool_history_blocks(self.msg_list)
        )

    async def _execute_tool_calls(self, message, context: Dict[str, Any]) -> Dict[str, Any]:
        print(f"[工具调用] 执行 {len(message.tool_calls)} 个工具")

        tool_calls_data = []
        tool_results = []
        user_lines: List[str] = []

        mcp_tool_map = (context or {}).get("mcp_tool_map") or {}
        mcp_sessions = (context or {}).get("mcp_sessions") or {}
        use_mcp_only = bool(mcp_tool_map)
        scheduled_tool_targets = self._get_scheduled_tool_targets(context)
        execution_results = context.setdefault("_tool_execution_results", {})
        image_results = context.setdefault('_image_request_results', [])
        context.setdefault('_image_submission', {})
        numbers = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}
        requested_text = str(context.get('message') or '')
        counts = re.findall(r'(?:画|绘制|生成)(?:出|成|一下|\s)*([一二两三四五六七八九十]|\d+)\s*[张幅]', requested_text)
        image_limit = sum(numbers.get(value, int(value) if value.isdigit() else 1) for value in counts) if counts else 1
        if '各一张' in requested_text:
            image_limit = max(image_limit, 2)

        calls = list(message.tool_calls)
        if any(call.function.name == "schedule_tool_call" for call in calls):
            calls.sort(key=lambda call: call.function.name != "multincm_search_song")
        for tool_call in calls:
            func_name = tool_call.function.name
            try:
                func_args = json.loads(tool_call.function.arguments)
                if not isinstance(func_args, dict):
                    raise ValueError("工具参数必须是 JSON 对象")
            except (ValueError, TypeError) as exc:
                result = {"success": False, "message": f"工具参数无效：{exc}"}
                tool_results.append({"name": func_name, "success": False, "message": result["message"]})
                tool_calls_data.append({"tool_call": tool_call, "result": result})
                execution_results[tool_call.id] = result
                continue

            if tool_call.id in execution_results:
                result = execution_results[tool_call.id]
                tool_results.append({"name": func_name, **{key: result.get(key) for key in ('success', 'message', 'points_refunded', 'refund_failed', 'delivered', 'terminal')}})
                tool_calls_data.append({"tool_call": tool_call, "result": result})
                continue

            if func_name == 'generate_image' and len(image_results) >= image_limit:
                result = {**image_results[-1], 'duplicate': True, 'points_refunded': 0,
                          'message': '本轮已按请求处理绘画任务，不重复生成或扣分。'}
                execution_results[tool_call.id] = result
                tool_results.append({'name': func_name, **{key: result.get(key) for key in ('success', 'message', 'points_refunded', 'refund_failed', 'delivered', 'pending')}})
                tool_calls_data.append({'tool_call': tool_call, 'result': result})
                continue

            if func_name == "schedule_tool_call" and not use_mcp_only:
                normalized_args = self._resolve_scheduled_music_selection(func_args, context)
                if normalized_args is not func_args:
                    func_args = normalized_args
                    tool_call.function.arguments = json.dumps(func_args, ensure_ascii=False)

            print(f"[工具调用] {func_name}: {func_args}")

            if func_name != "schedule_tool_call" and func_name in scheduled_tool_targets:
                result = self._build_scheduled_tool_skip_result(func_name)
                print(f"[工具调用] 跳过即时执行 {func_name}：本轮已创建对应定时任务")
                print(f"[工具结果] {result}")
                tool_results.append(
                    {
                        "name": func_name,
                        "success": result.get("success", False),
                        "message": result.get("message", ""),
                    }
                )
                tool_calls_data.append({"tool_call": tool_call, "result": result})
                execution_results[tool_call.id] = result
                rendered = self._render_tool_result_for_user(tool_name=func_name, result=result)
                if rendered:
                    user_lines.append(rendered)
                continue

            if use_mcp_only:
                mapped = mcp_tool_map.get(func_name) or {}
                server_name = mapped.get("server")
                mcp_tool_name = mapped.get("tool")
                if not server_name or not mcp_tool_name:
                    result = {
                        "success": False,
                        "message": f"未找到 MCP 工具映射: {func_name}",
                        "data": {"tool": func_name},
                    }
                else:
                    session = mcp_sessions.get(server_name)
                    if not session:
                        result = {
                            "success": False,
                            "message": f"MCP session 不存在: {server_name}",
                            "data": {"server": server_name, "tool": mcp_tool_name},
                        }
                    else:
                        try:
                            meta = {
                                "group_id": context.get("group_id"),
                                "user_id": context.get("user_id"),
                                "member_role": context.get("member_role"),
                                "service_config": context.get("service_config") or {},
                                "image_registry": context.get("image_registry") or {},
                                "video_registry": context.get("video_registry") or {},
                                "message": context.get("message") or "",
                                "message_id": context.get("message_id") or 0,
                                "self_id": context.get("self_id") or 0,
                                "reply_text": context.get("reply_text") or "",
                                "reply_message_id": context.get("reply_message_id") or 0,
                            }
                            call_res = await session.call_tool(mcp_tool_name, func_args or {}, meta=meta)
                            result = self._normalize_mcp_call_tool_result(call_res)
                        except Exception as exc:
                            result = {
                                "success": False,
                                "message": f"MCP 工具执行异常: {exc}",
                                "data": {"server": server_name, "tool": mcp_tool_name},
                            }
            else:
                tool_context = dict(context or {})
                tool_context["_tool_call_id"] = getattr(tool_call, "id", "")
                try:
                    result = await tool_registry.execute_tool(func_name, func_args, tool_context)
                except Exception as exc:
                    result = {"success": False, "message": f"工具执行异常：{exc}"}

            execution_results[tool_call.id] = result
            if func_name == 'generate_image':
                image_results.append(result)
            if func_name == "multincm_search_song" and not use_mcp_only:
                data = result.get("data") or {}
                context["_music_search_results"] = data.get("results", []) if result.get("success") and isinstance(data, dict) else []
            print(f"[工具结果] {result}")
            if func_name == "schedule_tool_call" and result.get("success", False):
                target_tool_name = self._normalize_scheduled_target_name(func_args.get("tool_name"))
                if target_tool_name:
                    scheduled_tool_targets.add(target_tool_name)
            tool_results.append(
                {
                    "name": func_name,
                    "success": result.get("success", False),
                    "message": result.get("message", ""),
                    "points_refunded": result.get("points_refunded", 0),
                    "refund_failed": result.get("refund_failed", False),
                    "delivered": result.get("delivered", False),
                    "terminal": result.get("terminal", False),
                }
            )
            tool_calls_data.append({"tool_call": tool_call, "result": result})
            rendered = self._render_tool_result_for_user(tool_name=func_name, result=result)
            if rendered:
                user_lines.append(rendered)

        assistant_record = {
            "role": "assistant",
            "content": message.content or "",
            "tool_calls": [
                {
                    "id": tc["tool_call"].id,
                    "type": "function",
                    "function": {
                        "name": tc["tool_call"].function.name,
                        "arguments": tc["tool_call"].function.arguments,
                    }
                }
                for tc in tool_calls_data
            ],
        }
        if getattr(message, "reasoning_content", None):
            assistant_record["reasoning_content"] = message.reasoning_content
        records = [assistant_record]
        for tc in tool_calls_data:
            records.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["tool_call"].id,
                    "content": json.dumps(tc["result"], ensure_ascii=False),
                }
            )
        if not self._has_recorded_tool_results(message):
            self.add_messages(records)
        any_failed = any(not result.get("success", False) for result in tool_results)
        context.setdefault('_task_tool_results', []).extend([
            {'name': item['tool_call'].function.name, 'result': item['result']}
            for item in tool_calls_data
        ])
        delivery_complete = not any_failed and bool(tool_results) and (
            any(result.get('terminal') for result in tool_results)
            or any(result.get('delivered') for result in tool_results) and all(
                result.get('delivered') or result['name'] == 'multincm_search_song' for result in tool_results
            )
        )
        user_text = "\n\n".join(user_lines).strip()
        return {"tool_results": tool_results, "user_text": user_text, "any_failed": any_failed, 'delivery_complete': delivery_complete}

__all__ = ["ToolExecutionMixin"]
