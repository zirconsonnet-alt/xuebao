"""AI 工具执行后端。"""

import json
from typing import Any, Dict, List, TypedDict

from openai import APIError, OpenAI

from src.support.ai import get_official_llm_fallback_upstream_context, has_official_llm_fallback_upstream
from src.support.core import make_dict

from .common import (
    InvalidModelResponseError,
    _strip_model_thought,
    extract_completion_message,
    reset_model_invalid_response_state,
)
from .tool_execution import ToolExecutionMixin
from .tool_schema import ToolSchemaMixin
from .model_requests import create_completion


class _ToolLoopState(TypedDict):
    current_message: Any
    tool_summaries: List[str]
    rounds_used: int
    any_failed: bool
    tool_results: List[Dict[str, Any]]
    failure_facts: List[Dict[str, Any]]
    delivery_complete: bool
    answered_directly: bool
    parameter_retry_tool: str
    parameter_retry_message: str
    parameter_retry_stage: int


FAILURE_REPLY_RULE = (
    "上一轮工具调用没有成功。不要声称已经办成，也不要把“权限不足”“success=False”“HTTP 500”这类内部报错原样念给用户；"
    "用雪豹平时说话的自然口吻简短说明这件事没办成、实际原因是什么（例如本群共享表情库需要群主或管理员来加、"
    "功能还没开、没找到对应内容、积分不够等），必要时补一句下一步可以怎么做。"
    "如果工具结果显示积分已退回，要如实说明退回了多少积分；如果显示积分退回失败，要如实说明需要管理员处理。"
    "不要主动邀请用户再试一次或说“再让我…”，不要机械道歉、反复解释规则或强调自己是机器人；"
    "不要重复调用刚刚已经失败且条件未变的操作。"
)

DELIVERY_REPLY_RULE = (
    "工具已经成功执行并完成交付。如果用户本轮还明确要求了其他未完成步骤，可以继续调用相应工具完成；"
    "否则不要重复发送媒体或再次调用已完成的工具，用雪豹平时说话的自然口吻简短告诉用户已经办好了，"
    "不要照念工具名、系统字段或固定回执。"
)

FINAL_REPLY_RULE = (
    "本轮工具调用次数已到上限，不要再调用工具。请直接根据已经拿到的工具结果，"
    "用雪豹平时说话的自然口吻告诉用户哪些已经办好、哪些还没办成；不要使用系统模板句。"
)

UNSAFE_REPLY_RULE = (
    "你上一次回复里有内部报错、工具名、漏掉的积分退回事实或不合适的模板话术。"
    "请重写一条给用户的自然回复：用雪豹平时说话的口吻，保留真实结果和必要事实，不复述内部报错，不提及工具名，"
    "不主动邀请用户再试，不声称没办成的事已经办成。"
)

PARAMETER_RETRY_RULE = (
    "上一轮工具调用因为缺少必填参数或参数格式不符合工具定义，校验没有通过，尚未提交执行，"
    "也没有产生任何操作、发送或扣费。不要直接告诉用户失败，也不要让用户重新发起；"
    "请根据该工具的参数定义补齐或修正参数，立即重新调用工具 {tool}。"
    "如果缺少的值必须从真实数据获得，先调用对应的只读查询工具。"
)

RELAY_RESULT_RULE = (
    "上一条模型输出为空，用户还没有得到自然语言回复。请直接根据本轮已有的真实工具结果和已知事实，"
    "用雪豹平时说话的自然口吻简短回复用户：说明已核实的结果、尚未完成的事项和原因。"
    "不要再调用工具，不要重复发送媒体，不要提及工具名，不编造未核实的信息。"
)


class ToolBackendMixin(ToolExecutionMixin, ToolSchemaMixin):
    @staticmethod
    def _failure_fact_note(results):
        failed = list(results or [])
        if any(item.get("refund_failed") for item in failed):
            return "事实提示：本次操作的积分退回未完成，必须在回复中如实说明退回失败、需要管理员处理。"
        refunded = sum(int(item.get("points_refunded") or 0) for item in failed)
        if refunded:
            return f"事实提示：本次失败已退回 {refunded} 积分，回复中必须如实说明已退回 {refunded} 积分；不要邀请用户再试一次。"
        return ""

    @staticmethod
    def _failure_reply_is_safe(reply, failure_results=None, refund_facts=None):
        text = str(reply or "").strip()
        if not text:
            return False
        if any(token in text for token in ("Traceback", "request_id", "Error code:", "❌", "success=False")):
            return False
        for item in failure_results or []:
            name = str(item.get("name") or "")
            if len(name) >= 4 and name in text:
                return False
        refund_items = list(refund_facts) if refund_facts else list(failure_results or [])
        if any(item.get("refund_failed") for item in refund_items):
            return "退回" in text and "管理员" in text
        refunded = sum(int(item.get("points_refunded") or 0) for item in refund_items)
        if refunded:
            return "退回" in text and str(refunded) in text
        return True

    @staticmethod
    def _make_fake_tool_loop_message(content: str):
        return type("FakeMessage", (), {"content": content, "tool_calls": None, "_transport_failed": True})()

    def _get_last_successful_tool_result_text(self) -> str:
        for record in reversed(self.msg_list):
            if record.get("role") != "tool":
                continue

            raw_content = str(record.get("content") or "").strip()
            if not raw_content:
                continue

            try:
                payload = json.loads(raw_content)
            except Exception:
                continue

            if not isinstance(payload, dict) or not payload.get("success", False):
                continue
            data_value = payload.get("data")
            if isinstance(data_value, dict) and data_value.get("catalog"):
                # 目录/搜索工具只是中间加载步骤，不能当成给用户的最终回复。
                continue

            message = str(payload.get("message") or "").strip()
            if message and message != "执行成功":
                return _strip_model_thought(message)

            data = payload.get("data")
            if data is None:
                continue
            data_text = self._format_tool_data_for_user(data).strip()
            if data_text:
                return _strip_model_thought(data_text)

        return ""

    def _build_tool_loop_failure_reply(self) -> str:
        # 模型调用失败时不编造系统话术：只保留已验证的工具结果原文（若有），否则保持沉默。
        return self._get_last_successful_tool_result_text()

    async def _call_tool_loop_model_once(
        self,
        *,
        model: str,
        client: OpenAI,
        request_params: Dict[str, Any],
    ):
        response = await create_completion(client, **request_params)
        if isinstance(response, str):
            reset_model_invalid_response_state(model)
            return self._make_fake_tool_loop_message(response)

        current_message = extract_completion_message(response)
        reset_model_invalid_response_state(model)
        return current_message

    async def _recover_tool_loop_after_invalid_response(
        self,
        *,
        failed_model: str,
        request_params: Dict[str, Any],
    ):
        fallback_model = self._get_official_fallback_model()
        if (
            not fallback_model
            or fallback_model == failed_model
            or not has_official_llm_fallback_upstream()
        ):
            print("[工具调用] DeepSeek 官方兜底未配置可用上游，无法接管这次工具循环")
            return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())

        print(f"[工具调用] 模型 {failed_model} 连续无效响应，切换到 DeepSeek 官方兜底 {fallback_model}")
        fallback_params = dict(request_params)
        fallback_params["model"] = fallback_model
        fallback_params["extra_body"] = {"thinking": {"type": "disabled"}}

        try:
            fallback_client = get_official_llm_fallback_upstream_context(fallback_model).client
            return await self._call_tool_loop_model_once(
                model=fallback_model,
                client=fallback_client,
                request_params=fallback_params,
            )
        except InvalidModelResponseError as exc:
            self._log_invalid_model_response(fallback_model, exc, prefix="[工具调用]")
            return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())
        except Exception as exc:
            print(f"[工具调用] DeepSeek 官方兜底调用失败: {type(exc).__name__}")
            return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())

    async def _request_tool_loop_message_with_recovery(
        self,
        *,
        model: str,
        client: OpenAI,
        request_params: Dict[str, Any],
        log_label: str,
    ):
        for attempt in range(2):
            try:
                if attempt == 1:
                    print(f"[工具调用] 模型 {model} {log_label}上一次返回无效响应，立即重试 1 次")
                return await self._call_tool_loop_model_once(
                    model=model,
                    client=client,
                    request_params=request_params,
                )
            except InvalidModelResponseError as exc:
                if attempt == 0:
                    print(f"[工具调用] 模型 {model} {log_label}返回无效响应，准备立即重试: {exc.reason}")
                    if exc.summary:
                        print(f"[API DEBUG] 模型 {model} 无效响应摘要: {exc.summary}")
                    continue

                self._log_invalid_model_response(model, exc, prefix="[工具调用]")
                return await self._recover_tool_loop_after_invalid_response(
                    failed_model=model,
                    request_params=request_params,
                )
            except APIError as exc:
                print(f"[工具调用] 工具执行后的模型请求失败 {type(exc).__name__}")
                return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())
            except Exception as exc:
                print(f"[工具调用] 工具执行后的模型请求异常 {type(exc).__name__}")
                return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())

        return self._make_fake_tool_loop_message(self._build_tool_loop_failure_reply())

    def _finalize_tool_loop_reply(self, reply: str, reasoning_content: str = "") -> str:
        final_text = _strip_model_thought((reply or "").strip())
        if final_text:
            record = make_dict("assistant", final_text)
            if reasoning_content:
                record["reasoning_content"] = reasoning_content
            self.add_message(record)
        return final_text

    async def _run_tool_loop_langgraph(
        self,
        *,
        first_message,
        context: Dict[str, Any],
        model: str,
        client: OpenAI,
        temperature: float,
        exclude_categories: List[str],
        tools_enable: bool,
        thinking_enable: bool,
    ) -> str:
        from langgraph.graph import END, StateGraph

        from .model_requests import current_model_run
        from .task_policy import Execution
        budget = context.setdefault("_execution", getattr(current_model_run(), "execution", None) or Execution())
        max_rounds = 6
        if budget.rounds >= max_rounds or budget.calls >= 16:
            return ""
        def _current_tools_schema():
            return self._get_openai_tools_schema(
                exclude_categories=exclude_categories,
                tools_enable=tools_enable,
                context=context,
            )

        def _request_messages(state: _ToolLoopState, extra_rules=(), tools_schema=None):
            from .native_media import attach_native
            request_messages = self._build_request_messages()
            if state.get("any_failed"):
                request_messages.append(make_dict("system", FAILURE_REPLY_RULE))
                fact_note = self._failure_fact_note(state.get("failure_facts"))
                if fact_note:
                    request_messages.append(make_dict("system", fact_note))
            for rule in extra_rules:
                if rule:
                    request_messages.append(make_dict("system", rule))
            request_messages = attach_native(request_messages, context.get("_native_parts"))
            self._apply_effective_tool_prompt(request_messages, tools_schema)
            if tools_schema:
                request_messages = self._append_tool_catalog_prompt(request_messages, context)
            return request_messages

        async def _node_tools(state: _ToolLoopState) -> Dict[str, Any]:
            message = state["current_message"]
            budget.rounds += 1
            executed = await self._execute_tool_calls(message, context)
            results = executed.get("tool_results") or []
            failures = [
                item for item in results
                if not item.get("success") and not item.get("pending") and not item.get("waiting_confirmation")
            ]
            recoverable = [
                item for item in failures
                if item.get("parameter_error")
                or str(item.get("message", "")).startswith("工具参数无效")
            ]
            retry_tool, retry_message, retry_stage = "", "", 0
            if failures and len(recoverable) == len(failures):
                previous_tool = str(state.get("parameter_retry_tool") or "")
                names = {str(item.get("name") or "") for item in results}
                if previous_tool and previous_tool not in names and len(recoverable) == 1:
                    # 模型先调用只读查询补齐真实数据，原参数错误仍保留待重试。
                    retry_tool = previous_tool
                    retry_message = str(state.get("parameter_retry_message") or "")
                    retry_stage = 1
                    executed["any_failed"] = False
                elif len(recoverable) == 1:
                    first = recoverable[0]
                    tool_key = f"param:{first.get('name') or ''}"
                    used = int(budget.recoveries.get(tool_key) or 0)
                    if used < 2 and budget.rounds < max_rounds:
                        budget.recoveries[tool_key] = used + 1
                        executed["any_failed"] = False
                        retry_tool = str(first.get("name") or "")
                        retry_message = str(first.get("message") or "")[:400]
                        retry_stage = 1
            elif not failures and state.get("parameter_retry_tool"):
                previous_tool = str(state.get("parameter_retry_tool") or "")
                names = {str(item.get("name") or "") for item in results}
                if previous_tool and previous_tool not in names:
                    retry_tool = previous_tool
                    retry_message = str(state.get("parameter_retry_message") or "")
                    retry_stage = 1
            summaries = list(state.get("tool_summaries") or [])
            if executed.get("user_text"):
                summaries.append(executed["user_text"])
            prior_facts = list(state.get("failure_facts") or [])
            new_facts = [
                item for item in results if not item.get("success")
                and not item.get("pending") and not item.get("waiting_confirmation")
                and (item.get("refund_failed") or item.get("points_refunded"))
            ]
            answered_directly = bool(results) and all(
                item.get("answered") or item.get("pending") or item.get("waiting_confirmation")
                for item in results
            )
            return {
                "tool_summaries": summaries,
                "rounds_used": budget.rounds,
                "any_failed": bool(executed.get("any_failed")),
                "tool_results": results,
                "failure_facts": [*prior_facts, *new_facts],
                'delivery_complete': bool(executed.get('delivery_complete')),
                "answered_directly": answered_directly,
                "parameter_retry_tool": retry_tool,
                "parameter_retry_message": retry_message,
                "parameter_retry_stage": retry_stage,
            }

        async def _node_model(state: _ToolLoopState) -> Dict[str, Any]:
            from .model_requests import current_model_run
            run = current_model_run()
            level = getattr(run, "budget_level", 0)
            exhausted = budget.rounds >= max_rounds or budget.calls >= 16
            final_round = exhausted
            extra_rules = []
            replan_exhausted = bool(state.get("any_failed")) and budget.replans >= 2
            if state.get("any_failed") and not replan_exhausted:
                # TA06：失败后允许模型重新制定完整方案，最多 2 次。
                budget.replans += 1
            allow_tools = not final_round and level < 90 and not replan_exhausted
            if replan_exhausted:
                extra_rules.append(FINAL_REPLY_RULE)
            retry_tool = str(state.get("parameter_retry_tool") or "") if allow_tools else ""
            retry_stage = int(state.get("parameter_retry_stage") or 0) if retry_tool else 0
            if retry_tool:
                extra_rules.append(PARAMETER_RETRY_RULE.format(tool=retry_tool))
                retry_message = str(state.get("parameter_retry_message") or "").strip()
                if retry_message:
                    extra_rules.append(f"上次参数错误信息：{retry_message}")
            if state.get("delivery_complete"):
                extra_rules.append(DELIVERY_REPLY_RULE)
            elif exhausted:
                extra_rules.append(FINAL_REPLY_RULE)
            tools_schema = _current_tools_schema() if allow_tools else []
            print(
                f"[工具目录] 本轮请求附带 {len(tools_schema)} 个工具: "
                f"{[tool['function']['name'] for tool in tools_schema]}"
            )
            request_messages = _request_messages(state, extra_rules, tools_schema)
            request_params = {
                "model": model,
                "messages": request_messages,
                "temperature": temperature,
            }
            if level >= 70:
                request_params["max_tokens"] = min(512, run.max_tokens)
            request_params["extra_body"] = {"thinking": {"type": "enabled" if thinking_enable else "disabled"}}
            if tools_schema and allow_tools:
                request_params["tools"] = tools_schema
                request_params["tool_choice"] = "auto"
                if retry_tool and retry_stage >= 2 and any(
                    tool["function"]["name"] == retry_tool for tool in tools_schema
                ):
                    # 第一次纠参允许模型先调用只读查询；若它仍只回文字，再强制调用同一工具。
                    request_params["tool_choice"] = {
                        "type": "function",
                        "function": {"name": retry_tool},
                    }
                    request_params["extra_body"] = {"thinking": {"type": "disabled"}}
            current_message = await self._request_tool_loop_message_with_recovery(
                model=model,
                client=client,
                request_params=request_params,
                log_label="在 LangGraph 工具循环中",
            )
            return {
                "current_message": current_message,
                "parameter_retry_stage": (retry_stage + 1) if retry_tool else 0,
            }

        def _should_continue(state: _ToolLoopState) -> str:
            message = state.get("current_message")
            rounds_used = int(state.get("rounds_used", 0))
            if rounds_used >= max_rounds or budget.calls >= 16:
                return "end"
            if not tools_enable:
                return "end"
            if getattr(message, "tool_calls", None):
                return "continue"
            if (state.get("parameter_retry_tool")
                    and int(state.get("parameter_retry_stage") or 0) < 3):
                return "model"
            return "end"

        graph = StateGraph(_ToolLoopState)
        graph.add_node("tools", _node_tools)
        graph.add_node("model", _node_model)
        graph.set_entry_point("tools")
        graph.add_conditional_edges(
            "tools",
            lambda state: "end" if state.get("answered_directly") else "model",
            {"model": "model", "end": END},
        )
        graph.add_conditional_edges(
            "model", _should_continue, {"continue": "tools", "model": "model", "end": END},
        )
        app = graph.compile()

        state = await app.ainvoke(
            {
                "current_message": first_message,
                "tool_summaries": [],
                "rounds_used": 0,
                "any_failed": False,
                "tool_results": [],
                "failure_facts": [],
                "delivery_complete": False,
                "answered_directly": False,
                "parameter_retry_tool": "",
                "parameter_retry_message": "",
                "parameter_retry_stage": 0,
            }
        )

        if state.get("answered_directly"):
            # 工具已经直接把完整回答/确认方案发给用户，不再追加第二条模型回复。
            return ""
        current_message = state.get("current_message")
        if getattr(current_message, "tool_calls", None):
            # 轮数用尽时模型还在要工具：去掉工具再请求一次，让模型自己转述已有结果，不发系统模板句。
            from .model_requests import current_model_run
            run = current_model_run()
            level = getattr(run, "budget_level", 0)
            request_params = {
                "model": model,
                "messages": _request_messages(state, [FINAL_REPLY_RULE]),
                "temperature": temperature,
                "extra_body": {"thinking": {"type": "enabled" if thinking_enable else "disabled"}},
            }
            if level >= 70:
                request_params["max_tokens"] = min(512, run.max_tokens)
            current_message = await self._request_tool_loop_message_with_recovery(
                model=model,
                client=client,
                request_params=request_params,
                log_label="在工具轮数用尽后的自然回复中",
            )
        final_text = (getattr(current_message, "content", "") or "").strip()
        if (not final_text and not state.get("answered_directly")
                and not getattr(current_message, "_transport_failed", False)
                and (state.get("tool_results") or state.get("tool_summaries"))
                and budget.rounds < max_rounds):
            # 模型空输出时再请求模型依据已有事实自然转述，绝不用系统模板代替或静默丢答。
            from .model_requests import current_model_run
            run = current_model_run()
            level = getattr(run, "budget_level", 0)
            retry_params = {
                "model": model,
                "messages": _request_messages(state, [RELAY_RESULT_RULE]),
                "temperature": temperature,
                "extra_body": {"thinking": {"type": "enabled" if thinking_enable else "disabled"}},
            }
            if level >= 70:
                retry_params["max_tokens"] = min(512, run.max_tokens)
            try:
                relay_message = await self._request_tool_loop_message_with_recovery(
                    model=model, client=client, request_params=retry_params,
                    log_label="在工具结果空回复后重试自然转述中",
                )
                relay_text = (getattr(relay_message, "content", "") or "").strip()
                if relay_text:
                    final_text = relay_text
                    current_message = relay_message
            except Exception as exc:
                print(f"[工具调用] 空回复后的自然转述未完成 {type(exc).__name__}")
        failures = [
            item for item in (state.get("tool_results") or [])
            if not item.get("success") and not item.get("answered")
            and not item.get("pending") and not item.get("waiting_confirmation")
        ]
        if final_text and (failures or state.get("failure_facts")) and not self._failure_reply_is_safe(
            final_text, failures, state.get("failure_facts"),
        ):
            # 不拿系统兜底句顶替：让模型按约束重写一次，仍不合格就保持沉默。
            from .model_requests import current_model_run
            run = current_model_run()
            level = getattr(run, "budget_level", 0)
            extra_rules = [UNSAFE_REPLY_RULE]
            if state.get("delivery_complete"):
                extra_rules.append(DELIVERY_REPLY_RULE)
            request_params = {
                "model": model,
                "messages": _request_messages(state, extra_rules),
                "temperature": temperature,
                "extra_body": {"thinking": {"type": "enabled" if thinking_enable else "disabled"}},
            }
            if level >= 70:
                request_params["max_tokens"] = min(512, run.max_tokens)
            try:
                corrected = await self._call_tool_loop_model_once(
                    model=model, client=client, request_params=request_params,
                )
            except Exception as exc:
                print(f"[工具调用] 失败回复改写未完成 {type(exc).__name__}")
                return ""
            corrected_text = (getattr(corrected, "content", "") or "").strip()
            if not corrected_text or not self._failure_reply_is_safe(
                corrected_text, failures, state.get("failure_facts"),
            ):
                return ""
            final_text = corrected_text
        if not final_text:
            return ""
        return self._finalize_tool_loop_reply(final_text, getattr(current_message, "reasoning_content", "") or "")


__all__ = ["ToolBackendMixin"]
