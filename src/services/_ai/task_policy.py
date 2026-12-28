"""统一的工具候选、执行限制、结果投影与交付判据。"""

import asyncio
from dataclasses import dataclass, field
import json
import re


def _terms(text):
    tokens = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", text.lower())
    return {w for word in tokens for w in ([word] if word.isascii() else
            [word[i:i+2] for i in range(len(word)-1)])}


def model_projection(result):
    from src.services._memory.runtime import count_tokens, truncate_tokens
    data = result.get("data")
    compact = dict(result)
    for key in ("exception", "traceback", "reasoning_content"):
        compact.pop(key, None)
    if isinstance(data, dict) and isinstance(data.get("results"), list) and len(data["results"]) > 5:
        compact["data"] = {**data, "results": data["results"][:5], "total_results": len(data["results"])}
    if isinstance(data, dict) and data.get("catalog"):
        limit = 1000
    elif result.get("pending") or isinstance(data, dict) and "steps" in data:
        limit = 800
    elif data:
        limit = 400
    else:
        limit = 150
    raw = json.dumps(compact, ensure_ascii=False, default=str)
    if count_tokens(raw) <= limit:
        return raw
    safe = {k: v for k, v in compact.items() if k in (
        "success", "message", "pending", "waiting_confirmation", "delivered", "terminal", "error_code",
        "points_refunded", "refund_failed", "cost", "not_submitted", "parameter_error", "answered",
        "partial", "processed", "total", "stage", "notified")}
    safe["partial"] = True
    if isinstance(data, dict):
        meta_keys = ("source", "returned", "tokens", "complete", "has_more", "coverage",
                     "next_cursor", "gap", "total_results", "count")
        page_meta = {key: data[key] for key in meta_keys if key in data}
        if page_meta:
            safe["data_page"] = page_meta
    if data:
        safe["excerpt"] = truncate_tokens(json.dumps(compact["data"], ensure_ascii=False, default=str),
                                          max(0, limit - count_tokens(json.dumps(safe, ensure_ascii=False)) - 20))
    return json.dumps(safe, ensure_ascii=False)


def answered(result):
    from src.support.tool_delivery import has_answer
    return has_answer(result)


@dataclass
class Execution:
    rounds: int = 0
    calls: int = 0
    replans: int = 0
    failures: set = field(default_factory=set)
    failure_results: dict = field(default_factory=dict)
    recoveries: dict = field(default_factory=dict)

    async def invoke(self, handler, name, args, *, readonly=False):
        for attempt in range(3):
            if self.calls >= 16:
                return {"success": False, "message": "达到本次工具调用上限，未继续执行。", "not_submitted": True}
            self.calls += 1
            result = await handler(name, args)
            if (result.get("success") or result.get("delivered") or result.get("pending")
                    or not (readonly or result.get("not_submitted"))
                    or not result.get("retryable") or attempt == 2):
                return result
            await asyncio.sleep(0.05 * (attempt + 1))


def complex_request(context):
    cfg = context.get("service_config") or {}
    text = str(context.get("message") or "")
    return bool(re.search(r"如果|先.+再|然后|同时|顺便|并且|另外|要是|分别|之后|依据|对比|比较|规划", text)
                or (cfg.get("_resolved_task") or {}).get("goals"))


def plan_schema(schemas, context):
    """元数据只属于本轮编排。业务工具仍接收其原本的参数。"""
    if not complex_request(context):
        return schemas
    step = {"type": "object", "description": "复杂任务为每项填写目标、限制、完成条件。after 只引用本批前序步骤号，从1开始。需要看结果才能决定时分批调用。",
            "properties": {"goal": {"type": "string"}, "constraints": {"type": "string"},
                           "after": {"type": "array", "items": {"type": "integer", "minimum": 1}},
                           "requires": {"type": "string", "enum": ["success", "answer", "data"]}},
            "required": ["goal", "after", "requires"], "additionalProperties": False}
    result = []
    for schema in schemas:
        func = schema["function"]
        params = func.get("parameters") or {"type": "object"}
        props = params.get("properties") or {}
        if "_step" in props or params.get("type") != "object":
            result.append(schema)
            continue
        params = {**params, "properties": {**props, "_step": step}}
        result.append({**schema, "function": {**func, "parameters": params}})
    return result


@dataclass(frozen=True)
class PlanStep:
    goal: str
    constraints: str
    after: tuple
    requires: str

    @classmethod
    def parse(cls, call, number):
        try:
            args = json.loads(call.function.arguments)
        except (ValueError, TypeError):
            return None
        if not isinstance(args, dict) or "_step" not in args:
            return None
        meta = args["_step"]
        if not isinstance(meta, dict):
            raise ValueError()
        goal, constraints = meta.get("goal"), meta.get("constraints", "")
        after, requires = meta.get("after"), meta.get("requires")
        if (not isinstance(goal, str) or not goal.strip() or len(goal) > 240
                or not isinstance(constraints, str) or len(constraints) > 400
                or not isinstance(after, list) or any(type(n) is not int or not 1 <= n < number for n in after)
                or requires not in ("success", "answer", "data")):
            raise ValueError()
        return cls(goal, constraints, tuple(after), requires)

    def complete(self, result):
        if not result.get("success") or result.get("pending") or result.get("not_submitted"):
            return False
        if self.requires == "answer":
            return bool(answered(result))
        if self.requires == "data":
            return result.get("data") not in (None, [], {}, "")
        return True
