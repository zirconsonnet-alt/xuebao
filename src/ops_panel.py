"""Tailscale-only operations panel for the bot containers."""

import asyncio
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import socket
import time
from typing import Any
from urllib.parse import quote, urlencode

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
import qrcode

from src.support.llm_policy import DEFAULT_LLM_MODEL, DEEPSEEK_BASE_URL, is_deepseek_llm_model


DEFAULT_ALLOWED_CONTAINERS = {
    "xuebao-bot": "机器人",
    "napcat": "NapCat",
}
DEFAULT_DOCKER_SOCKET = "/var/run/docker.sock"
DEFAULT_AUDIT_PATH = "/app/config/ops-panel-audit.jsonl"
DEFAULT_ALERTS_PATH = "/app/config/ops-panel-alerts.jsonl"
DEFAULT_AI_CONFIG_DIR = "/app/config"
MAX_LOG_TAIL = 2000
MAX_AUDIT_LIMIT = 200
MAX_ALERT_LIMIT = 100
RESTART_COOLDOWN_SECONDS = 30
ANSI_PATTERN = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
URL_PATTERN = re.compile(r"https?://[^\s<>'\"`]+")
ISO_TIME_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}T[0-9:.]+Z?")
LOCAL_TIME_PATTERN = re.compile(r"\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
AI_MODEL_DEFAULTS = {
    "llm_models": [DEFAULT_LLM_MODEL],
}
AI_MODEL_CATEGORY_LABELS = {
    "llm_models": "语言模型",
    "vision_models": "识图模型",
    "image_generation_models": "画图模型",
}
MODEL_ERROR_MARKERS = (
    "未配置可用上游",
    "无效模型 ID",
    "鉴权失败",
    "请求错误",
    "返回无效响应",
    "限速",
    "429",
    "401",
    "403",
)
MODEL_BAD_ERROR_MARKERS = ("未配置可用上游", "无效模型 ID", "鉴权失败", "401", "403")


_restart_cooldowns: dict[str, float] = {}


@dataclass
class DockerResponse:
    status_code: int
    headers: dict[str, str]
    body: bytes


class DockerApiError(RuntimeError):
    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self.body = body
        message = body.decode("utf-8", errors="ignore").strip()
        super().__init__(message or f"Docker API returned HTTP {status_code}")


class DockerApiClient:
    def __init__(self, socket_path: str = DEFAULT_DOCKER_SOCKET, timeout_seconds: float = 10.0):
        self.socket_path = socket_path
        self.timeout_seconds = timeout_seconds

    def _request(
        self,
        method: str,
        path: str,
        query: dict[str, Any] | None = None,
        body: bytes | None = None,
    ) -> DockerResponse:
        target = path
        if query:
            target = f"{target}?{urlencode(query)}"
        payload = body or b""
        request_lines = [
            f"{method.upper()} {target} HTTP/1.1",
            "Host: docker",
            "Connection: close",
            f"Content-Length: {len(payload)}",
        ]
        if payload:
            request_lines.append("Content-Type: application/json")
        request_bytes = ("\r\n".join(request_lines) + "\r\n\r\n").encode("ascii") + payload

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(self.timeout_seconds)
            client.connect(self.socket_path)
            client.sendall(request_bytes)
            response_chunks: list[bytes] = []
            while True:
                chunk = client.recv(65536)
                if not chunk:
                    break
                response_chunks.append(chunk)

        return self._parse_response(b"".join(response_chunks))

    @staticmethod
    def _parse_response(raw_response: bytes) -> DockerResponse:
        header_bytes, separator, body = raw_response.partition(b"\r\n\r\n")
        if not separator:
            raise RuntimeError("Docker API response has no header section")
        header_lines = header_bytes.decode("iso-8859-1", errors="replace").split("\r\n")
        status_parts = header_lines[0].split(" ", 2)
        if len(status_parts) < 2:
            raise RuntimeError(f"Docker API response has invalid status line: {header_lines[0]}")
        status_code = int(status_parts[1])
        headers: dict[str, str] = {}
        for line in header_lines[1:]:
            if ":" not in line:
                continue
            name, value = line.split(":", 1)
            headers[name.strip().lower()] = value.strip()
        if headers.get("transfer-encoding", "").lower() == "chunked":
            body = _decode_chunked_body(body)
        if status_code >= 400:
            raise DockerApiError(status_code, body)
        return DockerResponse(status_code=status_code, headers=headers, body=body)

    def inspect_container(self, container_name: str) -> dict[str, Any]:
        response = self._request("GET", f"/containers/{quote(container_name, safe='')}/json")
        return json.loads(response.body.decode("utf-8"))

    def read_logs(self, container_name: str, *, tail: int = 300) -> str:
        response = self._request(
            "GET",
            f"/containers/{quote(container_name, safe='')}/logs",
            {
                "stdout": "1",
                "stderr": "1",
                "timestamps": "1",
                "tail": str(max(1, min(int(tail), MAX_LOG_TAIL))),
            },
        )
        return _decode_docker_log_bytes(response.body).decode("utf-8", errors="replace")

    def restart_container(self, container_name: str, *, timeout_seconds: int = 10) -> None:
        self._request(
            "POST",
            f"/containers/{quote(container_name, safe='')}/restart",
            {"t": str(max(1, int(timeout_seconds)))},
        )


def _decode_chunked_body(body: bytes) -> bytes:
    position = 0
    chunks: list[bytes] = []
    while position < len(body):
        line_end = body.find(b"\r\n", position)
        if line_end < 0:
            break
        size_text = body[position:line_end].split(b";", 1)[0].strip()
        try:
            size = int(size_text, 16)
        except ValueError:
            return body
        position = line_end + 2
        if size == 0:
            return b"".join(chunks)
        chunks.append(body[position : position + size])
        position += size + 2
    return b"".join(chunks) if chunks else body


def _decode_docker_log_bytes(body: bytes) -> bytes:
    if not body:
        return body

    position = 0
    chunks: list[bytes] = []
    while position + 8 <= len(body):
        stream_type = body[position]
        if stream_type not in (0, 1, 2) or body[position + 1 : position + 4] != b"\x00\x00\x00":
            return body
        size = int.from_bytes(body[position + 4 : position + 8], "big")
        next_position = position + 8 + size
        if size < 0 or next_position > len(body):
            return body
        chunks.append(body[position + 8 : next_position])
        position = next_position

    if position != len(body):
        return body
    return b"".join(chunks)


def _strip_ansi(text: str) -> str:
    return ANSI_PATTERN.sub("", text)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _audit_path() -> Path:
    return Path(os.getenv("OPS_PANEL_AUDIT_PATH", DEFAULT_AUDIT_PATH))


def _alerts_path() -> Path:
    return Path(os.getenv("OPS_PANEL_ALERTS_PATH", DEFAULT_ALERTS_PATH))


def _ai_config_dir() -> Path:
    return Path(os.getenv("OPS_PANEL_AI_CONFIG_DIR", DEFAULT_AI_CONFIG_DIR))


def _request_source(request: Request) -> str:
    forwarded_for = request.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
    if forwarded_for:
        return forwarded_for
    client = getattr(request, "client", None)
    return str(getattr(client, "host", "") or "")


def _short_detail(detail: Any) -> Any:
    if isinstance(detail, dict):
        return {str(key): _short_detail(value) for key, value in detail.items()}
    if isinstance(detail, list):
        return [_short_detail(item) for item in detail[:20]]
    if isinstance(detail, str):
        return detail[:500]
    return detail


def _append_audit_event(event: dict[str, Any]) -> None:
    path = _audit_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file_obj:
        file_obj.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
        file_obj.write("\n")


def _append_alert_event(event: dict[str, Any]) -> None:
    path = _alerts_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file_obj:
        file_obj.write(json.dumps(_short_detail(event), ensure_ascii=False, separators=(",", ":")))
        file_obj.write("\n")


async def _record_audit(
    request: Request,
    *,
    action: str,
    target: str,
    result: str,
    detail: dict[str, Any] | None = None,
) -> None:
    event = {
        "time": _now_iso(),
        "action": action,
        "target": target,
        "result": result,
        "source_ip": _request_source(request),
        "detail": _short_detail(detail or {}),
    }
    try:
        await asyncio.to_thread(_append_audit_event, event)
    except Exception:
        pass


def _read_audit_events(limit: int = 50) -> list[dict[str, Any]]:
    path = _audit_path()
    if not path.exists():
        return []
    safe_limit = max(1, min(int(limit), MAX_AUDIT_LIMIT))
    events: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines[-safe_limit:]:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _read_alert_events(limit: int = 20) -> list[dict[str, Any]]:
    path = _alerts_path()
    if not path.exists():
        return []
    safe_limit = max(1, min(int(limit), MAX_ALERT_LIMIT))
    events: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines[-safe_limit:]:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _normalize_base_url(url: str) -> str:
    value = str(url or "").strip()
    if not value:
        return ""
    if "/v1" in value.lower():
        return value.rstrip("/")
    return value.rstrip("/") + "/v1"


def _model_list(chains: dict[str, Any], key: str) -> tuple[list[str], str]:
    if key not in {"llm_models"}:
        return [], "自动目录"
    raw_models = chains.get(key)
    if isinstance(raw_models, list):
        models = []
        seen = set()
        for item in raw_models:
            model = str(item or "").strip()
            if model and model not in seen:
                if key == "llm_models" and not is_deepseek_llm_model(model):
                    continue
                seen.add(model)
                models.append(model)
        if models:
            return models, "配置"
    defaults = AI_MODEL_DEFAULTS.get(key)
    if defaults:
        return list(defaults), "默认"
    return [], "自动目录"


def _upstream_snapshot(secrets: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        "modelscope": {
            "name": "modelscope",
            "label": "ModelScope",
            "key_configured": bool(str(secrets.get("modelscope_api_key") or "").strip()),
            "base_url": _normalize_base_url(str(secrets.get("modelscope_base_url") or "https://api-inference.modelscope.cn/v1")),
        },
        "deepseek": {
            "name": "deepseek",
            "label": "DeepSeek",
            "key_configured": bool(str(secrets.get("deepseek_api_key") or "").strip()),
            "base_url": _normalize_base_url(str(secrets.get("deepseek_base_url") or "https://api.deepseek.com")),
        },
        "anthropic": {
            "name": "anthropic",
            "label": "Anthropic",
            "key_configured": bool(str(secrets.get("anthropic_api_key") or "").strip()),
            "base_url": _normalize_base_url(str(secrets.get("anthropic_base_url") or "")),
        },
        "generic": {
            "name": "generic",
            "label": "通用兼容",
            "key_configured": bool(str(secrets.get("api_key") or "").strip()),
            "base_url": _normalize_base_url(str(secrets.get("base_url") or "")),
        },
    }


def _resolve_model_upstream(model: str, upstreams: dict[str, dict[str, Any]]) -> dict[str, Any]:
    value = str(model or "").strip()
    if value.startswith("claude-"):
        candidate = upstreams["anthropic"]
        if candidate["key_configured"] and candidate["base_url"]:
            return candidate
    if is_deepseek_llm_model(value):
        candidate = upstreams["deepseek"]
        if candidate["base_url"] != DEEPSEEK_BASE_URL:
            return {**candidate, "key_configured": False}
        return candidate
    if "/" in value:
        candidate = upstreams["modelscope"]
        if candidate["key_configured"] and candidate["base_url"]:
            return candidate
        return candidate
    candidate = upstreams["generic"]
    if candidate["key_configured"] and candidate["base_url"]:
        return candidate
    return candidate


def _latest_model_log(logs: str, model: str) -> dict[str, Any]:
    return _latest_log_predicate(
        logs,
        lambda line: model in line and any(marker in line for marker in MODEL_ERROR_MARKERS),
    )


def _model_status(
    model: str,
    *,
    source: str,
    upstream: dict[str, Any],
    logs: str,
    selected: bool = False,
) -> dict[str, Any]:
    latest_error = _latest_model_log(logs, model)
    upstream_ready = bool(upstream.get("key_configured") and upstream.get("base_url"))
    status = "ok" if upstream_ready else "bad"
    status_text = "已配置上游" if upstream_ready else "未配置上游"
    if latest_error["index"] >= 0:
        is_bad_error = any(marker in latest_error["line"] for marker in MODEL_BAD_ERROR_MARKERS)
        status = "bad" if is_bad_error else "warn"
        status_text = "最近日志异常" if is_bad_error else "最近日志告警"
    return {
        "model": model,
        "source": source,
        "status": status,
        "status_text": status_text,
        "upstream": upstream.get("label", ""),
        "upstream_name": upstream.get("name", ""),
        "upstream_key_configured": bool(upstream.get("key_configured")),
        "upstream_base_url": upstream.get("base_url", ""),
        "last_error": latest_error if latest_error["index"] >= 0 else None,
        "selected": selected,
    }


def _category_summary(models: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "ok": sum(1 for item in models if item.get("status") == "ok"),
        "warn": sum(1 for item in models if item.get("status") == "warn"),
        "bad": sum(1 for item in models if item.get("status") == "bad"),
        "total": len(models),
    }


def _build_model_status(bot_logs: str) -> dict[str, Any]:
    config_dir = _ai_config_dir()
    chains = _read_json_object(config_dir / "ai_model_chains.json")
    catalog = _read_json_object(config_dir / "ai_model_catalog.json")
    runtime_config = _read_json_object(config_dir / "ai_support.json")
    secrets = _read_json_object(config_dir / "ai_support_secrets.json")
    upstreams = _upstream_snapshot(secrets)

    categories: list[dict[str, Any]] = []
    for key, label in AI_MODEL_CATEGORY_LABELS.items():
        catalog_capabilities = {
            "vision_models": {"image_understanding", "video_understanding"},
            "image_generation_models": {"text_to_image", "image_edit"},
        }.get(key)
        catalog_items = [
            item for item in catalog.get("models", [])
            if isinstance(item, dict)
            and item.get("source") != "bootstrap-config"
            and catalog_capabilities
            and catalog_capabilities.intersection(item.get("capabilities", []))
        ]
        if catalog_items:
            catalog_items.sort(
                key=lambda item: (
                    {
                        "healthy": 2,
                        "unknown": 1,
                        "degraded": 0,
                        "unavailable": -1,
                    }.get((item.get("health") or {}).get("status"), 0),
                    int(item.get("downloads") or 0),
                    int(item.get("created") or 0),
                ),
                reverse=True,
            )
            selected_names = [
                str(item.get("model") or "")
                for item in catalog_items
                if (item.get("health") or {}).get("status") != "unavailable"
                and str(item.get("model") or "")
            ][:3]
            models = []
            for item in catalog_items[:20]:
                model_name = str(item.get("model") or "")
                status = _model_status(
                    model_name,
                    source="自动目录",
                    upstream=_resolve_model_upstream(model_name, upstreams),
                    logs=bot_logs,
                )
                health = item.get("health") or {}
                if health.get("status") == "unavailable":
                    status.update(status="bad", status_text="自动目录标记不可用")
                elif health.get("status") == "healthy":
                    status.update(status="ok", status_text="最近调用成功")
                elif health.get("status") == "degraded":
                    status.update(status="warn", status_text="最近调用异常")
                status.update(
                    capabilities=list(item.get("capabilities") or []),
                    downloads=int(item.get("downloads") or 0),
                    created=int(item.get("created") or 0),
                    health=health,
                    selected=model_name in selected_names,
                )
                models.append(status)
            source = "自动目录"
        else:
            model_names, source = _model_list(chains, key)
            selected_names = []
            models = [
                _model_status(
                    model,
                    source=source,
                    upstream=_resolve_model_upstream(model, upstreams),
                    logs=bot_logs,
                )
                for model in model_names
            ]
        categories.append(
            {
                "key": key,
                "label": label,
                "models": models,
                "selected": selected_names,
                "source": source,
                "summary": _category_summary(models),
            }
        )

    fallback_model = str(runtime_config.get("official_llm_fallback_model") or DEFAULT_LLM_MODEL).strip()
    if not is_deepseek_llm_model(fallback_model):
        fallback_model = ""
    fallback_upstream = _resolve_model_upstream(fallback_model, upstreams) if fallback_model else {}
    return {
        "source_dir": str(config_dir),
        "upstreams": list(upstreams.values()),
        "categories": categories,
        "fallback": {
            "model": fallback_model,
            "configured": bool(fallback_upstream.get("key_configured") and fallback_upstream.get("base_url")),
            "upstream": fallback_upstream.get("label", ""),
        },
        "checked_at": _now_iso(),
        "mode": (
            "auto_catalog_and_logs"
            if any(
                isinstance(item, dict)
                and item.get("source") != "bootstrap-config"
                for item in catalog.get("models", [])
            )
            else "config_and_logs"
        ),
        "catalog_checked_at": catalog.get("checked_at", ""),
        "catalog_error": catalog.get("last_error", ""),
    }


def _extract_line_time(line: str) -> str:
    if match := ISO_TIME_PATTERN.search(line):
        return match.group(0)
    if match := LOCAL_TIME_PATTERN.search(line):
        return match.group(0)
    return ""


def _latest_log_marker(logs: str, *markers: str) -> dict[str, Any]:
    result = {"index": -1, "time": "", "line": ""}
    for index, raw_line in enumerate(_strip_ansi(logs).splitlines()):
        if all(marker in raw_line for marker in markers):
            result = {
                "index": index,
                "time": _extract_line_time(raw_line),
                "line": raw_line[-300:],
            }
    return result


def _latest_log_predicate(logs: str, predicate) -> dict[str, Any]:
    result = {"index": -1, "time": "", "line": ""}
    for index, raw_line in enumerate(_strip_ansi(logs).splitlines()):
        if predicate(raw_line):
            result = {
                "index": index,
                "time": _extract_line_time(raw_line),
                "line": raw_line[-300:],
            }
    return result


def _marker_epoch(marker: dict[str, Any]) -> float | None:
    value = str(marker.get("time") or "")
    if not value or "T" not in value:
        return None
    normalized = value
    if "." in normalized:
        head, rest = normalized.split(".", 1)
        fraction = ""
        suffix = ""
        for char in rest:
            if char.isdigit():
                fraction += char
            else:
                suffix = rest[len(fraction) :]
                break
        normalized = f"{head}.{fraction[:6].ljust(6, '0')}{suffix}"
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"
    try:
        return datetime.fromisoformat(normalized).timestamp()
    except ValueError:
        return None


def _marker_after(candidate: dict[str, Any], reference: dict[str, Any]) -> bool:
    if candidate.get("index", -1) < 0:
        return False
    if reference.get("index", -1) < 0:
        return True
    candidate_epoch = _marker_epoch(candidate)
    reference_epoch = _marker_epoch(reference)
    return candidate_epoch is not None and reference_epoch is not None and candidate_epoch > reference_epoch


def _filter_logs(logs: str, *, level: str = "all", query: str = "") -> str:
    normalized_level = str(level or "all").strip().lower()
    normalized_query = str(query or "").strip().lower()
    filtered_lines: list[str] = []
    for line in logs.splitlines():
        cleaned = _strip_ansi(line)
        lowered = cleaned.lower()
        if normalized_query and normalized_query not in lowered:
            continue
        if normalized_level == "error":
            if not any(marker in lowered for marker in ("error", "exception", "traceback", "failed", "失败", "错误", "异常")):
                continue
        elif normalized_level == "warn":
            if not any(marker in lowered for marker in ("warn", "warning", "警告")):
                continue
        elif normalized_level == "info":
            if not any(marker in lowered for marker in ("info", "success", "成功")):
                continue
        filtered_lines.append(line)
    return "\n".join(filtered_lines)


def _cooldown_remaining_seconds(container_name: str) -> int:
    ready_at = _restart_cooldowns.get(container_name, 0)
    remaining = int(ready_at - time.monotonic())
    return max(0, remaining)


def _require_restart_cooldown(container_name: str) -> None:
    remaining = _cooldown_remaining_seconds(container_name)
    if remaining > 0:
        raise HTTPException(status_code=429, detail=f"restart cooldown: {remaining}s")


def _mark_restart_cooldown(container_name: str) -> None:
    _restart_cooldowns[container_name] = time.monotonic() + RESTART_COOLDOWN_SECONDS


def extract_latest_napcat_login_url(logs: str) -> str | None:
    cleaned = _strip_ansi(logs)
    latest_url: str | None = None
    for raw_url in URL_PATTERN.findall(cleaned):
        url = raw_url.rstrip(".,;，。；)")
        lowered = url.lower()
        if "webui" in lowered:
            continue
        if any(marker in lowered for marker in ("txz.qq.com", "ptqrshow", "ptlogin", "qrcode")):
            latest_url = url
    return latest_url


def extract_latest_napcat_webui_url(logs: str) -> str | None:
    cleaned = _strip_ansi(logs)
    latest_url: str | None = None
    for raw_url in URL_PATTERN.findall(cleaned):
        url = raw_url.rstrip(".,;，。；)")
        if "webui" in url.lower():
            latest_url = url
    return latest_url


def _build_qrcode_png_base64(text: str) -> str:
    image = qrcode.make(text)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _allowed_containers() -> dict[str, str]:
    raw_value = os.getenv("OPS_PANEL_ALLOWED_CONTAINERS", "")
    names = [item.strip() for item in raw_value.split(",") if item.strip()]
    if not names:
        return dict(DEFAULT_ALLOWED_CONTAINERS)
    result: dict[str, str] = {}
    for name in names:
        result[name] = DEFAULT_ALLOWED_CONTAINERS.get(name, name)
    return result


def _require_allowed_container(container_name: str) -> None:
    if container_name not in _allowed_containers():
        raise HTTPException(status_code=403, detail="container is not allowed")


def _get_bearer_token(request: Request) -> str:
    auth_header = request.headers.get("authorization", "")
    prefix = "Bearer "
    if auth_header.startswith(prefix):
        return auth_header[len(prefix) :].strip()
    return ""


def _require_auth(request: Request) -> None:
    configured_token = os.getenv("OPS_PANEL_TOKEN", "").strip()
    if not configured_token:
        return
    if _get_bearer_token(request) != configured_token:
        raise HTTPException(status_code=401, detail="invalid ops token")


def _docker_client_from_env() -> DockerApiClient:
    return DockerApiClient(os.getenv("OPS_PANEL_DOCKER_SOCKET", DEFAULT_DOCKER_SOCKET))


_docker_client: DockerApiClient = _docker_client_from_env()
app = FastAPI(title="xuebao ops panel")


def _container_status_payload(name: str, info: dict[str, Any]) -> dict[str, Any]:
    state = info.get("State") if isinstance(info.get("State"), dict) else {}
    config = info.get("Config") if isinstance(info.get("Config"), dict) else {}
    return {
        "name": name,
        "label": _allowed_containers().get(name, name),
        "image": config.get("Image") or info.get("Image") or "",
        "status": state.get("Status") or "",
        "running": bool(state.get("Running")),
        "started_at": state.get("StartedAt") or "",
        "finished_at": state.get("FinishedAt") or "",
        "restart_count": int(info.get("RestartCount") or 0),
        "health": (state.get("Health") or {}).get("Status") if isinstance(state.get("Health"), dict) else "",
    }


async def _inspect_container(name: str) -> dict[str, Any]:
    try:
        info = await asyncio.to_thread(_docker_client.inspect_container, name)
    except DockerApiError as exc:
        if exc.status_code == 404:
            return {
                "name": name,
                "label": _allowed_containers().get(name, name),
                "status": "missing",
                "running": False,
                "error": "container not found",
            }
        raise
    return _container_status_payload(name, info)


async def _read_allowed_container_logs(container_name: str, tail: int) -> str:
    if container_name not in _allowed_containers():
        return ""
    try:
        return await asyncio.to_thread(_docker_client.read_logs, container_name, tail=tail)
    except Exception:
        return ""


def _build_runtime_health(
    containers: list[dict[str, Any]],
    *,
    bot_logs: str,
    napcat_logs: str,
) -> dict[str, Any]:
    container_by_name = {item.get("name"): item for item in containers}
    bot_container = container_by_name.get("xuebao-bot", {})
    napcat_container = container_by_name.get("napcat", {})

    bot_started = _latest_log_marker(bot_logs, "Application startup complete")
    bot_ws_connected = _latest_log_predicate(
        bot_logs,
        lambda line: "Bot " in line and " connected" in line,
    )
    bot_ws_closed = _latest_log_predicate(
        bot_logs,
        lambda line: ("WebSocket for Bot" in line and "closed" in line) or "connection closed" in line,
    )
    bot_message = _latest_log_marker(bot_logs, "OneBot V11", "[message.")

    napcat_ws_error = _latest_log_predicate(
        napcat_logs,
        lambda line: "反向WebSocket" in line and any(marker in line for marker in ("连接错误", "连接意外关闭")),
    )
    napcat_received = _latest_log_marker(napcat_logs, "接收 <-")
    napcat_sent = _latest_log_marker(napcat_logs, "发送 ->")

    bot_connection_marker = bot_ws_connected if bot_ws_connected["index"] >= 0 else bot_message
    bot_activity_index = max(bot_ws_connected["index"], bot_message["index"])
    bot_runtime_index = max(bot_started["index"], bot_activity_index)
    napcat_activity_index = max(napcat_received["index"], napcat_sent["index"])
    bot_channel_connected = bot_activity_index > bot_ws_closed["index"]
    napcat_error_recovered = (
        napcat_ws_error["index"] < 0
        or napcat_activity_index > napcat_ws_error["index"]
        or _marker_after(bot_connection_marker, napcat_ws_error)
    )
    websocket_connected = bool(
        bot_container.get("running")
        and napcat_container.get("running")
        and bot_channel_connected
        and napcat_error_recovered
    )
    application_ready = bool(bot_container.get("running") and bot_runtime_index >= 0)
    napcat_active = bool(napcat_container.get("running") and napcat_activity_index >= 0)
    ready = bool(application_ready and websocket_connected and napcat_container.get("running"))

    checks = [
        {"label": "机器人容器", "ok": bool(bot_container.get("running")), "detail": bot_container.get("status", "")},
        {"label": "NapCat 容器", "ok": bool(napcat_container.get("running")), "detail": napcat_container.get("status", "")},
        {"label": "NoneBot 启动", "ok": application_ready, "detail": bot_started.get("time") or bot_started.get("line") or bot_connection_marker.get("time") or bot_connection_marker.get("line", "")},
        {"label": "OneBot 连接", "ok": websocket_connected, "detail": bot_connection_marker.get("time") or bot_connection_marker.get("line", "")},
        {"label": "NapCat 活动", "ok": napcat_active, "detail": napcat_received.get("time") or napcat_sent.get("time") or ""},
    ]

    return {
        "ready": ready,
        "status": "ready" if ready else "degraded",
        "checks": checks,
        "bot": {
            "application_ready": application_ready,
            "websocket_connected": websocket_connected,
            "last_startup": bot_started,
            "last_websocket_connected": bot_ws_connected,
            "last_websocket_closed": bot_ws_closed,
            "last_message": bot_message,
        },
        "napcat": {
            "active": napcat_active,
            "last_websocket_error": napcat_ws_error,
            "last_received": napcat_received,
            "last_sent": napcat_sent,
            "login_url_found": bool(extract_latest_napcat_login_url(napcat_logs)),
            "webui_url_found": bool(extract_latest_napcat_webui_url(napcat_logs)),
        },
    }


async def _collect_status_payload() -> dict[str, Any]:
    containers = []
    for name in _allowed_containers():
        try:
            containers.append(await _inspect_container(name))
        except Exception as exc:
            containers.append(
                {
                    "name": name,
                    "label": _allowed_containers().get(name, name),
                    "status": "error",
                    "running": False,
                    "error": str(exc),
                }
            )
    bot_logs, napcat_logs = await asyncio.gather(
        _read_allowed_container_logs("xuebao-bot", 500),
        _read_allowed_container_logs("napcat", 500),
    )
    return {
        "containers": containers,
        "runtime": _build_runtime_health(containers, bot_logs=bot_logs, napcat_logs=napcat_logs),
    }


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse("/ops")


@app.get("/ops", response_class=HTMLResponse, include_in_schema=False)
async def ops_page():
    return HTMLResponse(OPS_PANEL_HTML)


@app.get("/api/config")
async def api_config():
    return {
        "containers": [
            {"name": name, "label": label}
            for name, label in _allowed_containers().items()
        ],
        "token_required": bool(os.getenv("OPS_PANEL_TOKEN", "").strip()),
        "max_log_tail": MAX_LOG_TAIL,
    }


@app.get("/api/status")
async def api_status(request: Request):
    _require_auth(request)
    return await _collect_status_payload()


@app.get("/api/model-cost")
async def api_model_cost(request: Request):
    _require_auth(request)
    path = _ai_config_dir() / "model-cost-summary.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf8"))


@app.get("/api/healthcheck")
async def api_healthcheck(request: Request):
    _require_auth(request)
    return (await _collect_status_payload())["runtime"]


@app.get("/api/logs")
async def api_logs(
    request: Request,
    container: str = "xuebao-bot",
    tail: int = 300,
    level: str = "all",
    query: str = "",
):
    _require_auth(request)
    _require_allowed_container(container)
    safe_tail = max(1, min(int(tail), MAX_LOG_TAIL))
    try:
        logs = await asyncio.to_thread(_docker_client.read_logs, container, tail=safe_tail)
    except DockerApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    filtered_logs = _filter_logs(logs, level=level, query=query)
    return {"container": container, "tail": safe_tail, "level": level, "query": query, "logs": filtered_logs}


@app.get("/api/audit")
async def api_audit(request: Request, limit: int = 50):
    _require_auth(request)
    return {"events": await asyncio.to_thread(_read_audit_events, limit)}


@app.get("/api/alerts")
async def api_alerts(request: Request, limit: int = 20):
    _require_auth(request)
    return {"events": await asyncio.to_thread(_read_alert_events, limit)}


@app.get("/api/models")
async def api_models(request: Request):
    _require_auth(request)
    bot_logs = await _read_allowed_container_logs("xuebao-bot", 1200)
    return await asyncio.to_thread(_build_model_status, bot_logs)


@app.post("/api/restart")
async def api_restart(request: Request):
    _require_auth(request)
    payload = await request.json()
    container = str(payload.get("container") or "").strip()
    if container not in _allowed_containers():
        await _record_audit(
            request,
            action="restart_container",
            target=container,
            result="denied",
            detail={"reason": "container_not_allowed"},
        )
        raise HTTPException(status_code=403, detail="container is not allowed")
    _require_allowed_container(container)
    expected_confirm = f"restart {container}"
    if str(payload.get("confirm") or "") != expected_confirm:
        await _record_audit(
            request,
            action="restart_container",
            target=container,
            result="denied",
            detail={"reason": "invalid_confirm"},
        )
        raise HTTPException(status_code=400, detail=f"confirm must be {expected_confirm}")
    try:
        _require_restart_cooldown(container)
    except HTTPException as exc:
        await _record_audit(
            request,
            action="restart_container",
            target=container,
            result="denied",
            detail={"reason": exc.detail},
        )
        raise
    try:
        await asyncio.to_thread(_docker_client.restart_container, container, timeout_seconds=10)
    except DockerApiError as exc:
        await _record_audit(
            request,
            action="restart_container",
            target=container,
            result="failed",
            detail={"error": str(exc)},
        )
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    _mark_restart_cooldown(container)
    await _record_audit(
        request,
        action="restart_container",
        target=container,
        result="success",
    )
    return {"status": "ok", "container": container}


@app.post("/api/napcat/login")
async def api_napcat_login(request: Request):
    _require_auth(request)
    _require_allowed_container("napcat")
    payload = await request.json()
    if str(payload.get("confirm") or "") != "restart napcat":
        await _record_audit(
            request,
            action="napcat_login",
            target="napcat",
            result="denied",
            detail={"reason": "invalid_confirm"},
        )
        raise HTTPException(status_code=400, detail="confirm must be restart napcat")
    try:
        _require_restart_cooldown("napcat")
    except HTTPException as exc:
        await _record_audit(
            request,
            action="napcat_login",
            target="napcat",
            result="denied",
            detail={"reason": exc.detail},
        )
        raise
    try:
        await asyncio.to_thread(_docker_client.restart_container, "napcat", timeout_seconds=10)
        _mark_restart_cooldown("napcat")
        await asyncio.sleep(3)
        logs = await asyncio.to_thread(_docker_client.read_logs, "napcat", tail=600)
    except DockerApiError as exc:
        await _record_audit(
            request,
            action="napcat_login",
            target="napcat",
            result="failed",
            detail={"error": str(exc)},
        )
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    login_url = extract_latest_napcat_login_url(logs)
    webui_url = extract_latest_napcat_webui_url(logs)
    await _record_audit(
        request,
        action="napcat_login",
        target="napcat",
        result="success",
        detail={"qrcode_found": bool(login_url), "webui_found": bool(webui_url)},
    )
    return {
        "status": "ok",
        "container": "napcat",
        "login_url": login_url,
        "login_qrcode_png_base64": _build_qrcode_png_base64(login_url) if login_url else None,
        "webui_url": webui_url,
        "logs": logs,
    }


@app.get("/api/napcat/qrcode")
async def api_napcat_qrcode(request: Request):
    _require_auth(request)
    _require_allowed_container("napcat")
    try:
        logs = await asyncio.to_thread(_docker_client.read_logs, "napcat", tail=800)
    except DockerApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    login_url = extract_latest_napcat_login_url(logs)
    webui_url = extract_latest_napcat_webui_url(logs)
    return {
        "login_url": login_url,
        "login_qrcode_png_base64": _build_qrcode_png_base64(login_url) if login_url else None,
        "webui_url": webui_url,
    }


OPS_PANEL_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>雪豹运维</title>
  <style>
    :root {
      color-scheme: light;
      --bg: #f6f7f9;
      --panel: #ffffff;
      --text: #18181b;
      --muted: #656d76;
      --line: #d8dee4;
      --accent: #2f6f73;
      --danger: #b42318;
      --ok: #1f7a4d;
      --warn: #9a6700;
      --shadow: 0 8px 24px rgba(20, 28, 38, 0.08);
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font: 14px/1.5 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    main {
      width: min(1180px, calc(100vw - 32px));
      margin: 24px auto 40px;
    }
    header {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      margin-bottom: 18px;
    }
    h1 {
      font-size: 24px;
      line-height: 1.2;
      margin: 0;
      letter-spacing: 0;
    }
    h2 {
      font-size: 16px;
      margin: 0 0 12px;
      letter-spacing: 0;
    }
    button, input, select {
      font: inherit;
    }
    button {
      border: 1px solid var(--line);
      background: #fff;
      color: var(--text);
      border-radius: 6px;
      padding: 7px 10px;
      cursor: pointer;
      min-height: 36px;
    }
    button.primary {
      background: var(--accent);
      border-color: var(--accent);
      color: #fff;
    }
    button.danger {
      color: var(--danger);
      border-color: #e6b8b2;
    }
    button:disabled {
      cursor: not-allowed;
      opacity: .58;
    }
    input, select {
      min-height: 36px;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: #fff;
      color: var(--text);
      padding: 7px 9px;
    }
    .actions {
      display: flex;
      align-items: center;
      gap: 8px;
      flex-wrap: wrap;
    }
    .grid {
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 16px;
      align-items: start;
    }
    section {
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 16px;
      box-shadow: var(--shadow);
    }
    .status-list {
      display: grid;
      gap: 10px;
    }
    .health-list, .audit-list, .alert-list {
      display: grid;
      gap: 8px;
      margin-top: 12px;
      border-top: 1px solid var(--line);
      padding-top: 12px;
    }
    .health-row, .audit-row, .alert-row {
      display: grid;
      grid-template-columns: auto 1fr;
      gap: 8px;
      align-items: start;
      min-width: 0;
    }
    .audit-row {
      grid-template-columns: 132px 1fr;
      padding: 7px 0;
      border-top: 1px solid var(--line);
    }
    .audit-row:first-child {
      border-top: 0;
      padding-top: 0;
    }
    .alert-row {
      grid-template-columns: auto 1fr;
      padding: 8px 0;
      border-top: 1px solid var(--line);
    }
    .alert-row:first-child {
      border-top: 0;
      padding-top: 0;
    }
    .model-list, .upstream-list {
      display: grid;
      gap: 10px;
    }
    .model-category {
      display: grid;
      gap: 8px;
      border-top: 1px solid var(--line);
      padding-top: 12px;
    }
    .model-category:first-child {
      border-top: 0;
      padding-top: 0;
    }
    .model-row, .upstream-row {
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 12px;
      align-items: start;
      min-width: 0;
      padding: 7px 0;
      border-top: 1px solid var(--line);
    }
    .model-row:first-child, .upstream-row:first-child {
      border-top: 0;
    }
    .model-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 10px;
      flex-wrap: wrap;
    }
    .check-dot {
      width: 10px;
      height: 10px;
      margin-top: 6px;
      border-radius: 999px;
      background: var(--danger);
    }
    .check-dot.ok {
      background: var(--ok);
    }
    .service-row {
      display: grid;
      grid-template-columns: 1fr auto;
      gap: 12px;
      align-items: center;
      padding: 10px 0;
      border-top: 1px solid var(--line);
    }
    .service-row:first-child {
      border-top: 0;
      padding-top: 0;
    }
    .name {
      font-weight: 650;
    }
    .meta {
      color: var(--muted);
      font-size: 13px;
      margin-top: 2px;
      word-break: break-all;
    }
    .pill {
      display: inline-flex;
      align-items: center;
      min-height: 24px;
      border: 1px solid var(--line);
      border-radius: 999px;
      padding: 2px 8px;
      font-size: 12px;
      color: var(--muted);
      background: #fff;
    }
    .pill.ok {
      color: var(--ok);
      border-color: #a6d7b8;
    }
    .pill.warn {
      color: var(--warn);
      border-color: #d9c28b;
    }
    .pill.bad {
      color: var(--danger);
      border-color: #e6b8b2;
    }
    .token-panel {
      display: none;
      gap: 8px;
      align-items: center;
      margin-bottom: 16px;
      background: #fff;
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px;
    }
    .token-panel.visible {
      display: flex;
    }
    .token-panel input {
      flex: 1;
      min-width: 180px;
    }
    .log-tools {
      display: flex;
      gap: 8px;
      align-items: center;
      flex-wrap: wrap;
      margin-bottom: 10px;
    }
    .log-tools input {
      min-width: 180px;
      flex: 1;
    }
    .check-control {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      min-height: 36px;
      color: var(--muted);
    }
    .check-control input {
      min-height: 0;
    }
    pre {
      margin: 0;
      min-height: 420px;
      max-height: 64vh;
      overflow: auto;
      white-space: pre-wrap;
      word-break: break-word;
      background: #101418;
      color: #e9edf0;
      border-radius: 6px;
      padding: 12px;
      font: 12px/1.55 ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace;
    }
    .login-result {
      display: grid;
      grid-template-columns: 220px 1fr;
      gap: 12px;
      align-items: start;
      margin-top: 12px;
    }
    .qr-box {
      min-height: 220px;
      border: 1px dashed var(--line);
      border-radius: 8px;
      display: grid;
      place-items: center;
      background: #fafbfc;
    }
    .qr-box img {
      width: 200px;
      height: 200px;
      image-rendering: pixelated;
    }
    .notice {
      color: var(--muted);
      margin: 0;
    }
    .message {
      min-height: 20px;
      margin: 0 0 12px;
      color: var(--muted);
    }
    .message.error {
      color: var(--danger);
    }
    @media (max-width: 820px) {
      main {
        width: min(100vw - 20px, 1180px);
        margin-top: 14px;
      }
      header, .grid, .login-result {
        grid-template-columns: 1fr;
      }
      header {
        align-items: stretch;
      }
      .service-row {
        grid-template-columns: 1fr;
      }
      .actions {
        width: 100%;
      }
      button, select {
        flex: 1;
      }
    }
  </style>
</head>
<body>
  <main>
    <header>
      <h1>雪豹运维</h1>
      <div class="actions">
        <button id="refreshStatus" class="primary">刷新状态</button>
        <button id="refreshLogs">刷新日志</button>
      </div>
    </header>

    <div id="tokenPanel" class="token-panel">
      <input id="tokenInput" type="password" autocomplete="current-password" placeholder="OPS_PANEL_TOKEN">
      <button id="saveToken">保存</button>
      <button id="clearToken">清除</button>
    </div>

    <p id="message" class="message"></p>

    <section style="margin-bottom:16px">
      <div class="actions" style="justify-content:space-between;margin-bottom:12px">
        <h2 style="margin:0">提醒</h2>
        <button id="refreshAlerts">刷新提醒</button>
      </div>
      <div id="alertList" class="alert-list" style="border-top:0;padding-top:0;margin-top:0"></div>
    </section>

    <section style="margin-bottom:16px">
      <div class="actions" style="justify-content:space-between;margin-bottom:12px">
        <h2 style="margin:0">模型</h2>
        <button id="refreshModels">刷新模型</button>
      </div>
      <details id="costReport" hidden>
        <summary id="costSummary"></summary>
        <pre id="costDetails"></pre>
      </details>
      <div id="modelSummary" class="upstream-list" style="margin-bottom:12px"></div>
      <div id="modelList" class="model-list"></div>
    </section>

    <div class="grid">
      <section>
        <h2>容器</h2>
        <div id="statusList" class="status-list"></div>
        <div id="runtimeHealth" class="health-list"></div>
      </section>

      <section>
        <h2>登录</h2>
        <div class="actions">
          <button id="restartNapcatLogin" class="danger">重启 NapCat 并获取二维码</button>
          <button id="loadQr">读取二维码</button>
        </div>
        <div class="login-result">
          <div id="qrBox" class="qr-box"><p class="notice">暂无二维码</p></div>
          <div>
            <p id="loginUrl" class="meta"></p>
            <p id="webuiUrl" class="meta"></p>
            <p class="notice">二维码无法识别时，看下面 NapCat 日志。</p>
          </div>
        </div>
      </section>
    </div>

    <section style="margin-top:16px">
      <div class="actions" style="justify-content:space-between;margin-bottom:12px">
        <h2 style="margin:0">审计</h2>
        <button id="refreshAudit">刷新审计</button>
      </div>
      <div id="auditList" class="audit-list" style="border-top:0;padding-top:0;margin-top:0"></div>
    </section>

    <section style="margin-top:16px">
      <h2>日志</h2>
      <div class="log-tools">
        <select id="logContainer"></select>
        <select id="logTail">
          <option value="100">最近 100 行</option>
          <option value="300" selected>最近 300 行</option>
          <option value="800">最近 800 行</option>
          <option value="2000">最近 2000 行</option>
        </select>
        <select id="logLevel">
          <option value="all">全部</option>
          <option value="error">错误</option>
          <option value="warn">警告</option>
          <option value="info">信息</option>
        </select>
        <input id="logQuery" type="search" placeholder="关键词">
        <label class="check-control"><input id="autoRefresh" type="checkbox">自动刷新</label>
        <select id="refreshInterval">
          <option value="5">5 秒</option>
          <option value="10" selected>10 秒</option>
          <option value="30">30 秒</option>
        </select>
        <button id="loadBotLogs">xuebao-bot</button>
        <button id="loadNapcatLogs">NapCat</button>
        <button id="copyLogs">复制日志</button>
      </div>
      <pre id="logs">等待加载。</pre>
    </section>
  </main>

  <script>
    const state = {
      token: localStorage.getItem("opsToken") || "",
      containers: [],
      autoRefreshTimer: null,
      lastLogs: "",
      latestStatus: null
    };

    const $ = (id) => document.getElementById(id);

    function setMessage(text, isError = false) {
      $("message").textContent = text || "";
      $("message").className = isError ? "message error" : "message";
    }

    function authHeaders() {
      return state.token ? { "Authorization": `Bearer ${state.token}` } : {};
    }

    async function api(path, options = {}) {
      const headers = {
        "Accept": "application/json",
        ...authHeaders(),
        ...(options.headers || {})
      };
      let body = options.body;
      if (body && typeof body !== "string") {
        body = JSON.stringify(body);
        headers["Content-Type"] = "application/json";
      }
      const response = await fetch(path, { ...options, headers, body });
      const text = await response.text();
      let payload = {};
      if (text) {
        try { payload = JSON.parse(text); } catch (_) { payload = { detail: text }; }
      }
      if (!response.ok) {
        const detail = payload.detail || `HTTP ${response.status}`;
        throw new Error(detail);
      }
      return payload;
    }

    function renderContainers(containers) {
      const root = $("statusList");
      root.textContent = "";
      for (const item of containers) {
        const row = document.createElement("div");
        row.className = "service-row";

        const left = document.createElement("div");
        const name = document.createElement("div");
        name.className = "name";
        name.textContent = `${item.label || item.name} (${item.name})`;
        const meta = document.createElement("div");
        meta.className = "meta";
        meta.textContent = item.error || `${item.status || "unknown"} · ${item.image || ""}`;
        left.append(name, meta);

        const right = document.createElement("div");
        right.className = "actions";
        const pill = document.createElement("span");
        pill.className = item.running ? "pill ok" : (item.status === "missing" ? "pill warn" : "pill bad");
        pill.textContent = item.running ? "运行中" : (item.status || "异常");
        const logs = document.createElement("button");
        logs.textContent = "日志";
        logs.onclick = () => loadLogs(item.name);
        const restart = document.createElement("button");
        restart.className = "danger";
        restart.textContent = "重启";
        restart.onclick = () => restartContainer(item.name);
        right.append(pill, logs, restart);

        row.append(left, right);
        root.append(row);
      }
    }

    function renderRuntimeHealth(runtime) {
      const root = $("runtimeHealth");
      root.textContent = "";
      if (!runtime || !Array.isArray(runtime.checks)) {
        return;
      }
      const title = document.createElement("div");
      title.className = runtime.ready ? "pill ok" : "pill bad";
      title.textContent = runtime.ready ? "真实状态正常" : "真实状态异常";
      root.append(title);
      for (const check of runtime.checks) {
        const row = document.createElement("div");
        row.className = "health-row";
        const dot = document.createElement("span");
        dot.className = check.ok ? "check-dot ok" : "check-dot";
        const content = document.createElement("div");
        const name = document.createElement("div");
        name.className = "name";
        name.textContent = check.label || "";
        const detail = document.createElement("div");
        detail.className = "meta";
        detail.textContent = check.detail || "";
        content.append(name, detail);
        row.append(dot, content);
        root.append(row);
      }
    }

    function renderAudit(events) {
      const root = $("auditList");
      root.textContent = "";
      if (!events.length) {
        const empty = document.createElement("p");
        empty.className = "notice";
        empty.textContent = "暂无审计记录。";
        root.append(empty);
        return;
      }
      for (const event of events.slice().reverse()) {
        const row = document.createElement("div");
        row.className = "audit-row";
        const time = document.createElement("div");
        time.className = "meta";
        time.textContent = event.time || "";
        const content = document.createElement("div");
        const title = document.createElement("div");
        title.className = "name";
        title.textContent = `${event.action || ""} · ${event.target || ""} · ${event.result || ""}`;
        const detail = document.createElement("div");
        detail.className = "meta";
        const detailParts = [];
        if (event.source_ip) detailParts.push(`来源 ${event.source_ip}`);
        if (event.detail && Object.keys(event.detail).length) detailParts.push(JSON.stringify(event.detail));
        detail.textContent = detailParts.join(" · ");
        content.append(title, detail);
        row.append(time, content);
        root.append(row);
      }
    }

    function renderAlerts(events) {
      const root = $("alertList");
      root.textContent = "";
      if (!events.length) {
        const empty = document.createElement("p");
        empty.className = "notice";
        empty.textContent = "暂无提醒。";
        root.append(empty);
        return;
      }
      for (const event of events.slice().reverse()) {
        const row = document.createElement("div");
        row.className = "alert-row";
        const dot = document.createElement("span");
        dot.className = event.level === "info" ? "check-dot ok" : "check-dot";
        const content = document.createElement("div");
        const title = document.createElement("div");
        title.className = "name";
        title.textContent = event.title || "运维提醒";
        const detail = document.createElement("div");
        detail.className = "meta";
        const detailParts = [];
        if (event.time) detailParts.push(event.time);
        if (event.message) detailParts.push(event.message);
        if (event.owner_qq) detailParts.push(`通知 ${event.owner_qq}`);
        detail.textContent = detailParts.join(" · ");
        content.append(title, detail);
        row.append(dot, content);
        root.append(row);
      }
    }

    function renderModels(data) {
      const summaryRoot = $("modelSummary");
      const listRoot = $("modelList");
      summaryRoot.textContent = "";
      listRoot.textContent = "";

      const meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = `来源 ${data.source_dir || ""} · ${data.checked_at || ""}`;
      summaryRoot.append(meta);

      for (const upstream of data.upstreams || []) {
        const row = document.createElement("div");
        row.className = "upstream-row";
        const left = document.createElement("div");
        const name = document.createElement("div");
        name.className = "name";
        name.textContent = upstream.label || upstream.name || "";
        const detail = document.createElement("div");
        detail.className = "meta";
        detail.textContent = upstream.base_url || "未设置 base_url";
        left.append(name, detail);
        const pill = document.createElement("span");
        pill.className = upstream.key_configured && upstream.base_url ? "pill ok" : "pill bad";
        pill.textContent = upstream.key_configured ? "已配 key" : "缺 key";
        row.append(left, pill);
        summaryRoot.append(row);
      }

      if (data.fallback && data.fallback.model) {
        const fallback = document.createElement("div");
        fallback.className = "meta";
        fallback.textContent = `语言兜底：${data.fallback.model} · ${data.fallback.configured ? "已配置" : "未配置"}`;
        summaryRoot.append(fallback);
      }

      for (const category of data.categories || []) {
        const section = document.createElement("div");
        section.className = "model-category";
        const head = document.createElement("div");
        head.className = "model-head";
        const title = document.createElement("div");
        title.className = "name";
        const summary = category.summary || {};
        title.textContent = `${category.label || ""} · ${summary.ok || 0}/${summary.total || 0} 可用`;
        head.append(title);
        section.append(head);

        for (const item of category.models || []) {
          const row = document.createElement("div");
          row.className = "model-row";
          const left = document.createElement("div");
          const name = document.createElement("div");
          name.className = "name";
          name.textContent = item.model || "";
          const detail = document.createElement("div");
          detail.className = "meta";
          const detailParts = [];
          detailParts.push(item.source || "");
          detailParts.push(item.upstream || "未知上游");
          if (item.selected) detailParts.push("优先候选");
          if (item.capabilities && item.capabilities.length) detailParts.push(`能力 ${item.capabilities.join("/")}`);
          if (item.downloads) detailParts.push(`下载 ${item.downloads}`);
          if (item.upstream_base_url) detailParts.push(item.upstream_base_url);
          if (item.last_error && item.last_error.line) detailParts.push(item.last_error.line);
          detail.textContent = detailParts.filter(Boolean).join(" · ");
          left.append(name, detail);
          const pill = document.createElement("span");
          pill.className = item.status === "ok" ? "pill ok" : (item.status === "warn" ? "pill warn" : "pill bad");
          pill.textContent = item.status_text || "";
          row.append(left, pill);
          section.append(row);
        }
        listRoot.append(section);
      }
    }

    function renderContainerOptions(containers) {
      const select = $("logContainer");
      const current = select.value;
      select.textContent = "";
      for (const item of containers) {
        const option = document.createElement("option");
        option.value = item.name;
        option.textContent = `${item.label} (${item.name})`;
        select.append(option);
      }
      if (current) select.value = current;
    }

    async function loadConfig() {
      const config = await api("/api/config");
      state.containers = config.containers || [];
      renderContainerOptions(state.containers);
      $("tokenPanel").classList.toggle("visible", !!config.token_required);
      $("tokenInput").value = state.token;
    }

    async function refreshStatus() {
      try {
        const data = await api("/api/status");
        state.latestStatus = data;
        api("/api/model-cost").then(report => {
          $("costReport").hidden = !report.day;
          if (!report.day) return;
          const balance = report.balance ? "余额 ¥" + report.balance.value.toFixed(2) : "余额未知";
          const sim = report.simulation;
          const quality = report.quality && report.quality.today;
          let extra = "";
          if (sim && sim.totals) {
            extra += " · 七日模拟 " + sim.window.elapsed_days + "/7 天" +
              " · 受影响调用 " + sim.totals.affected_calls + " · 本轮会拦截 " + sim.totals.blocked_calls +
              " · 节省估计 ¥" + sim.totals.estimate_saved_cny.toFixed(4) +
              " · 疑似误拦 " + sim.totals.possible_false_blocks + " · 未知费用 " + sim.totals.unknown_calls;
          }
          if (quality) {
            extra += " · 已交付需求 " + quality.delivered_tasks + "/" + quality.tasks +
              " · 每成功需求成本 " + (quality.cost_per_delivered == null ? "—" : "¥" + quality.cost_per_delivered.toFixed(4));
          }
          $("costSummary").textContent = report.day + " · " + balance + " · 核算费用（含估算） 今日 ¥" +
            report.today.toFixed(4) + " / 本月 ¥" + report.month.toFixed(4) + " · 预算" + report.mode + extra;
          $("costDetails").textContent = report.details.map(x =>
            [x.day, x.provider, x.model, x.flow, x.stage, x.calls + " 次", "失败 " + x.failures,
              "有发送回执 " + x.delivered + "/" + x.tasks, "平均耗时 " + (x.seconds ?? 0).toFixed(2) + " 秒",
              "缺用量 " + x.missing_usage, "候选 " + x.schemas, "工具定义估计 " + x.definitions,
              "系统/当前/历史/工具估计 " + [x.system_input,x.user_input,x.history_input,x.tool_input].join("/"),
              "推理 " + (x.reasoning ?? "未知"), "视觉 " + (x.visual ?? "未知"), "金额未知 " + x.unknown,
              "估算 " + x.estimates, "待核实 ¥" + x.pending.toFixed(4), "核算 ¥" + x.cny.toFixed(4),
              "缓存 " + (x.cache_input ? (100*x.hits/x.cache_input).toFixed(1) + "%" : "未知")].join(" · ")
          ).join("\\n");
        }).catch(() => { $("costReport").hidden = true; });
        renderContainers(data.containers || []);
        renderRuntimeHealth(data.runtime || null);
        setMessage("状态已刷新。");
      } catch (error) {
        setMessage(`状态读取失败：${error.message}`, true);
      }
    }

    async function loadAudit() {
      try {
        const data = await api("/api/audit?limit=50");
        renderAudit(data.events || []);
      } catch (error) {
        setMessage(`审计读取失败：${error.message}`, true);
      }
    }

    async function loadAlerts() {
      try {
        const data = await api("/api/alerts?limit=20");
        renderAlerts(data.events || []);
      } catch (error) {
        setMessage(`提醒读取失败：${error.message}`, true);
      }
    }

    async function loadModels() {
      try {
        const data = await api("/api/models");
        renderModels(data);
      } catch (error) {
        setMessage(`模型读取失败：${error.message}`, true);
      }
    }

    async function loadLogs(container) {
      const selected = container || $("logContainer").value || "xuebao-bot";
      const tail = $("logTail").value || "300";
      const level = $("logLevel").value || "all";
      const query = $("logQuery").value || "";
      try {
        const params = new URLSearchParams({ container: selected, tail, level, query });
        const data = await api(`/api/logs?${params.toString()}`);
        state.lastLogs = data.logs || "";
        $("logs").textContent = state.lastLogs;
        $("logContainer").value = selected;
        setMessage(`${selected} 日志已刷新。`);
      } catch (error) {
        setMessage(`日志读取失败：${error.message}`, true);
      }
    }

    async function watchRestart(container) {
      const deadline = Date.now() + 120000;
      while (Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 5000));
        const data = await api("/api/status");
        state.latestStatus = data;
        renderContainers(data.containers || []);
        renderRuntimeHealth(data.runtime || null);
        if (data.runtime && data.runtime.ready) {
          setMessage(`${container} 已重启，体检通过。`);
          return true;
        }
        setMessage(`${container} 已重启，等待连接恢复。`);
      }
      setMessage(`${container} 已重启，但体检还未完全通过。`, true);
      return false;
    }

    async function restartContainer(container) {
      const expected = `restart ${container}`;
      const confirmText = window.prompt(`输入 ${expected} 确认重启`);
      if (confirmText !== expected) {
        setMessage("已取消重启。");
        return;
      }
      try {
        await api("/api/restart", {
          method: "POST",
          body: { container, confirm: expected }
        });
        setMessage(`${container} 已发送重启命令。`);
        await loadAudit();
        await watchRestart(container);
      } catch (error) {
        setMessage(`重启失败：${error.message}`, true);
      }
    }

    function renderQr(data) {
      const qrBox = $("qrBox");
      qrBox.textContent = "";
      if (data.login_qrcode_png_base64) {
        const img = document.createElement("img");
        img.alt = "NapCat 登录二维码";
        img.src = `data:image/png;base64,${data.login_qrcode_png_base64}`;
        qrBox.append(img);
      } else {
        const empty = document.createElement("p");
        empty.className = "notice";
        empty.textContent = "未找到二维码";
        qrBox.append(empty);
      }
      $("loginUrl").textContent = data.login_url ? `登录二维码链接：${data.login_url}` : "";
      $("webuiUrl").textContent = data.webui_url ? `NapCat WebUI：${data.webui_url}` : "";
    }

    async function loadQr() {
      try {
        const data = await api("/api/napcat/qrcode");
        renderQr(data);
        setMessage(data.login_qrcode_png_base64 ? "二维码已读取。" : "日志里暂未找到二维码。");
      } catch (error) {
        setMessage(`二维码读取失败：${error.message}`, true);
      }
    }

    async function restartNapcatForLogin() {
      const confirmText = window.prompt("输入 restart napcat 确认重启 NapCat");
      if (confirmText !== "restart napcat") {
        setMessage("已取消重启。");
        return;
      }
      try {
        const data = await api("/api/napcat/login", {
          method: "POST",
          body: { confirm: "restart napcat" }
        });
        renderQr(data);
        $("logs").textContent = data.logs || "";
        $("logContainer").value = "napcat";
        setMessage(data.login_qrcode_png_base64 ? "NapCat 已重启，二维码已生成。" : "NapCat 已重启，日志里暂未找到二维码。");
        await loadAudit();
        await watchRestart("napcat");
      } catch (error) {
        setMessage(`登录准备失败：${error.message}`, true);
      }
    }

    function refreshAutoRefresh() {
      if (state.autoRefreshTimer) {
        clearInterval(state.autoRefreshTimer);
        state.autoRefreshTimer = null;
      }
      if (!$("autoRefresh").checked) {
        return;
      }
      const intervalMs = Math.max(5, Number($("refreshInterval").value || 10)) * 1000;
      state.autoRefreshTimer = setInterval(() => {
        refreshStatus();
        loadAlerts();
        loadModels();
        loadLogs();
      }, intervalMs);
    }

    $("refreshStatus").onclick = refreshStatus;
    $("refreshLogs").onclick = () => loadLogs();
    $("refreshAlerts").onclick = loadAlerts;
    $("refreshModels").onclick = loadModels;
    $("refreshAudit").onclick = loadAudit;
    $("loadBotLogs").onclick = () => loadLogs("xuebao-bot");
    $("loadNapcatLogs").onclick = () => loadLogs("napcat");
    $("restartNapcatLogin").onclick = restartNapcatForLogin;
    $("loadQr").onclick = loadQr;
    $("logLevel").onchange = () => loadLogs();
    $("logQuery").onkeydown = (event) => {
      if (event.key === "Enter") loadLogs();
    };
    $("autoRefresh").onchange = refreshAutoRefresh;
    $("refreshInterval").onchange = refreshAutoRefresh;
    $("copyLogs").onclick = async () => {
      try {
        await navigator.clipboard.writeText(state.lastLogs || $("logs").textContent || "");
        setMessage("日志已复制。");
      } catch (error) {
        setMessage(`复制失败：${error.message}`, true);
      }
    };
    $("saveToken").onclick = () => {
      state.token = $("tokenInput").value.trim();
      localStorage.setItem("opsToken", state.token);
      setMessage("访问令牌已保存。");
      refreshStatus();
    };
    $("clearToken").onclick = () => {
      state.token = "";
      localStorage.removeItem("opsToken");
      $("tokenInput").value = "";
      setMessage("访问令牌已清除。");
    };

    loadConfig()
      .then(refreshStatus)
      .then(loadAlerts)
      .then(loadModels)
      .then(loadAudit)
      .then(() => loadLogs("xuebao-bot"))
      .catch((error) => setMessage(`初始化失败：${error.message}`, true));
  </script>
</body>
</html>
"""
