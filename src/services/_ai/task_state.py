"""需求级持久状态：连接模型尝试、工具步骤、授权和最终交付。"""

import copy
from time import time


_private_store = None
_TERMINAL_STATUSES = {"delivered", "completed", "failed", "cancelled", "expired"}


def _get_private_store():
    global _private_store
    if _private_store is None:
        from src.support.db import AIAssistantStateDatabase

        _private_store = AIAssistantStateDatabase()
    return _private_store


def _group_db_from_context(context):
    db = (context or {}).get("group_db")
    required = ("get_service_state_entry", "upsert_service_state_entry")
    return db if db is not None and all(hasattr(db, name) for name in required) else None


def _backend_group(context):
    db = _group_db_from_context(context)
    if db is None:
        return None
    return (
        "group",
        db,
    )


def _backend_private():
    return "private", _get_private_store()


def _load(backend, task_id):
    kind, store = backend
    if kind == "group":
        return store.get_service_state_entry("ai", "requirement_state", str(task_id))
    return store.get_requirement_state(str(task_id))


def _save(backend, task_id, state):
    kind, store = backend
    if kind == "group":
        store.upsert_service_state_entry("ai", "requirement_state", str(task_id), state)
    else:
        store.upsert_requirement_state(str(task_id), state, time())


def _merge(existing, patch, *, attempt_delta=0):
    state = copy.deepcopy(existing) if isinstance(existing, dict) else {}
    for key, value in (patch or {}).items():
        if value is None:
            continue
        if key in {"delivery", "authorization"} and isinstance(value, dict):
            current = state.get(key) if isinstance(state.get(key), dict) else {}
            state[key] = {**current, **value}
        elif key == "steps" and isinstance(value, list):
            state["steps"] = (value or [])[-30:]
        else:
            state[key] = value
    state["attempts"] = int(state.get("attempts") or 0) + max(0, int(attempt_delta or 0))
    state["updated_at"] = time()
    return state


def update_task_state(
    task_id,
    *,
    context=None,
    private=False,
    attempt_delta=0,
    **fields,
):
    if not task_id:
        return None
    backend = _backend_group(context)
    if backend is None and private:
        backend = _backend_private()
    if backend is None:
        return None
    try:
        existing = _load(backend, task_id)
        state = _merge(existing, {"task_id": str(task_id), **fields}, attempt_delta=attempt_delta)
        _save(backend, task_id, state)
        return state
    except Exception:
        return None


def update_task_state_for_run(run, *, attempt_delta=0, **fields):
    if run is None or not getattr(run, "task_id", None):
        return None
    state = getattr(run, "state", None)
    db = getattr(state, "db", None)
    context = {"group_db": db} if db is not None else None
    private = bool(getattr(run, "persistent_private", False))
    patch = {
        "bot_id": str(
            getattr(state, "self_id", "")
            or getattr(run, "bot_id", "")
            or ""
        ),
        "group_id": int(
            getattr(state, "group_id", 0)
            or getattr(run, "group_id", 0)
            or 0
        ),
        "user_id": int(getattr(run, "user_id", 0) or 0),
        "requirement": str(getattr(run, "text", "") or "")[:1000],
        **fields,
    }
    return update_task_state(
        run.task_id,
        context=context,
        private=private,
        attempt_delta=attempt_delta,
        **patch,
    )


def update_task_state_for_context(context, *, task_id=None, **fields):
    task_id = task_id or (context or {}).get("_task_id")
    return update_task_state(
        task_id,
        context=context,
        private=bool((context or {}).get("_task_state_private")),
        **fields,
    )


def get_task_state(task_id, *, group_db=None, private=False):
    backend = _backend_group({"group_db": group_db})
    if backend is None and private:
        backend = _backend_private()
    if backend is None:
        return None
    return _load(backend, task_id)


def recent_task_states(
    *,
    group_db=None,
    private=False,
    bot_id=None,
    group_id=None,
    user_id=None,
    limit=6,
    include_terminal=False,
):
    """按当前主体读取非终态需求摘要，不恢复执行闭包，也不自动重放。"""
    rows = []
    backend = _backend_group({"group_db": group_db})
    if backend is not None:
        for item in backend[1].list_service_state_entries("ai", "requirement_state"):
            value = item.get("value") if isinstance(item, dict) else None
            if isinstance(value, dict):
                rows.append({
                    "task_id": str(item.get("entry_key") or value.get("task_id") or ""),
                    "state": value,
                    "updated_at": float(value.get("updated_at") or 0),
                })
    elif private:
        store = _backend_private()[1]
        lister = getattr(store, "list_requirement_states", None)
        if callable(lister):
            rows = list(lister(max(24, int(limit) * 4)))
    result = []
    seen = set()
    for item in sorted(rows, key=lambda row: float(row.get("updated_at") or 0), reverse=True):
        state = item.get("state") if isinstance(item.get("state"), dict) else {}
        if (
            bot_id not in (None, "")
            and str(state.get("bot_id") or "") != str(bot_id)
        ):
            continue
        if (
            group_id not in (None, "")
            and int(state.get("group_id") or 0) != int(group_id)
        ):
            continue
        if (
            user_id not in (None, "")
            and int(state.get("user_id") or 0) != int(user_id)
        ):
            continue
        status = str(state.get("status") or "unknown")
        if not include_terminal and status in _TERMINAL_STATUSES:
            continue
        task_id = str(item.get("task_id") or state.get("task_id") or "")
        if not task_id or task_id in seen:
            continue
        seen.add(task_id)
        authorization = state.get("authorization")
        delivery = state.get("delivery")
        result.append({
            "task_id": task_id,
            "status": status,
            "updated_at": float(item.get("updated_at") or state.get("updated_at") or 0),
            "requirement": str(state.get("requirement") or "")[:180],
            "goal": str(state.get("goal") or "")[:120],
            "attempts": int(state.get("attempts") or 0),
            "authorization": (
                str(authorization.get("state") or "")
                if isinstance(authorization, dict)
                else ""
            ),
            "delivery_complete": bool(
                isinstance(delivery, dict) and delivery.get("complete")
            ),
        })
        if len(result) >= max(1, int(limit)):
            break
    return result


__all__ = [
    "get_task_state",
    "recent_task_states",
    "update_task_state",
    "update_task_state_for_context",
    "update_task_state_for_run",
]
