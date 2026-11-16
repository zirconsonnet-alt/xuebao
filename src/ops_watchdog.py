"""Independent container watchdog that writes alerts for the ops panel."""

import os
import time
from typing import Any

from src.ops_panel import (
    DEFAULT_DOCKER_SOCKET,
    DockerApiClient,
    DockerApiError,
    _allowed_containers,
    _append_alert_event,
    _build_runtime_health,
    _container_status_payload,
    _now_iso,
    _short_detail,
)


DEFAULT_WATCHDOG_INTERVAL_SECONDS = 30


def _owner_qq() -> str:
    return os.getenv("OPS_ALERT_OWNER_QQ", "").strip()


def _interval_seconds() -> int:
    raw_value = os.getenv("OPS_WATCHDOG_INTERVAL_SECONDS", str(DEFAULT_WATCHDOG_INTERVAL_SECONDS))
    try:
        value = int(raw_value)
    except ValueError:
        return DEFAULT_WATCHDOG_INTERVAL_SECONDS
    return max(10, min(value, 300))


def _inspect_container(client: DockerApiClient, container_name: str) -> dict[str, Any]:
    try:
        info = client.inspect_container(container_name)
    except DockerApiError as exc:
        if exc.status_code == 404:
            return {
                "name": container_name,
                "label": _allowed_containers().get(container_name, container_name),
                "status": "missing",
                "running": False,
                "error": "container not found",
            }
        return {
            "name": container_name,
            "label": _allowed_containers().get(container_name, container_name),
            "status": "error",
            "running": False,
            "error": str(exc),
        }
    except Exception as exc:
        return {
            "name": container_name,
            "label": _allowed_containers().get(container_name, container_name),
            "status": "error",
            "running": False,
            "error": str(exc),
        }
    return _container_status_payload(container_name, info)


def _read_logs(client: DockerApiClient, container_name: str, tail: int) -> str:
    if container_name not in _allowed_containers():
        return ""
    try:
        return client.read_logs(container_name, tail=tail)
    except Exception:
        return ""


def collect_status(client: DockerApiClient) -> dict[str, Any]:
    containers = [_inspect_container(client, name) for name in _allowed_containers()]
    bot_logs = _read_logs(client, "xuebao-bot", 500)
    napcat_logs = _read_logs(client, "napcat", 500)
    return {
        "containers": containers,
        "runtime": _build_runtime_health(containers, bot_logs=bot_logs, napcat_logs=napcat_logs),
    }


def _bad_containers(payload: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item
        for item in payload.get("containers", [])
        if not item.get("running")
    ]


def _failed_checks(runtime: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        item
        for item in runtime.get("checks", [])
        if not item.get("ok")
    ]


def runtime_state_key(payload: dict[str, Any]) -> str:
    bad_containers = _bad_containers(payload)
    if bad_containers:
        names = ",".join(str(item.get("name") or "") for item in bad_containers)
        return f"containers:{names}"
    runtime = payload.get("runtime", {})
    if not runtime.get("ready"):
        labels = ",".join(str(item.get("label") or "") for item in _failed_checks(runtime))
        return f"runtime:{labels}"
    return "ready"


def build_alert(payload: dict[str, Any], *, previous_state: str | None) -> tuple[str, dict[str, Any] | None]:
    state = runtime_state_key(payload)
    if state == previous_state:
        return state, None
    runtime = payload.get("runtime", {})
    bad_containers = _bad_containers(payload)
    failed_checks = _failed_checks(runtime)

    if state == "ready":
        if previous_state and previous_state != "ready":
            return state, {
                "time": _now_iso(),
                "source": "ops-watchdog",
                "owner_qq": _owner_qq(),
                "level": "info",
                "title": "机器人状态恢复",
                "message": "容器与运行通路已恢复正常",
                "state": state,
            }
        return state, None

    if bad_containers:
        message = "、".join(
            f"{item.get('label') or item.get('name')} {item.get('status') or '异常'}"
            for item in bad_containers
        )
        return state, {
            "time": _now_iso(),
            "source": "ops-watchdog",
            "owner_qq": _owner_qq(),
            "level": "critical",
            "title": "机器人容器异常",
            "message": message,
            "state": state,
            "detail": _short_detail({"containers": bad_containers}),
        }

    message = "、".join(str(item.get("label") or "") for item in failed_checks) or "运行体检未通过"
    return state, {
        "time": _now_iso(),
        "source": "ops-watchdog",
        "owner_qq": _owner_qq(),
        "level": "warning",
        "title": "机器人运行状态异常",
        "message": message,
        "state": state,
        "detail": _short_detail({"runtime": runtime}),
    }


def run_once(client: DockerApiClient, *, previous_state: str | None) -> str:
    payload = collect_status(client)
    state, alert = build_alert(payload, previous_state=previous_state)
    if alert:
        _append_alert_event(alert)
        print(f"[ops-watchdog] alert {alert['level']} {alert['title']} {alert.get('message', '')}", flush=True)
    else:
        print(f"[ops-watchdog] state {state}", flush=True)
    return state


def main() -> None:
    client = DockerApiClient(os.getenv("OPS_PANEL_DOCKER_SOCKET", DEFAULT_DOCKER_SOCKET))
    interval_seconds = _interval_seconds()
    previous_state: str | None = None
    print(f"[ops-watchdog] started interval={interval_seconds}s owner_qq={_owner_qq() or '-'}", flush=True)
    while True:
        try:
            previous_state = run_once(client, previous_state=previous_state)
        except Exception as exc:
            state = f"watchdog:{type(exc).__name__}"
            if state != previous_state:
                _append_alert_event(
                    {
                        "time": _now_iso(),
                        "source": "ops-watchdog",
                        "owner_qq": _owner_qq(),
                        "level": "critical",
                        "title": "watchdog 检查失败",
                        "message": str(exc),
                        "state": state,
                    }
                )
                print(f"[ops-watchdog] error {exc}", flush=True)
            previous_state = state
        time.sleep(interval_seconds)


if __name__ == "__main__":
    main()
