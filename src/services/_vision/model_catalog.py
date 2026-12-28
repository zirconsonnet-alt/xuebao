"""ModelScope 在线模型目录、能力筛选和健康状态。"""

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import threading

import aiohttp

from src.support.ai import config


CATALOG_PATH = Path("config") / "ai_model_catalog.json"
CATALOG_TTL_SECONDS = 6 * 60 * 60
MAX_REMOTE_DETAILS = 80
_catalog_lock = asyncio.Lock()
_health_lock = threading.RLock()


def _now():
    return datetime.now(timezone.utc).isoformat()


def _read_catalog():
    try:
        value = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _write_catalog(value):
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = CATALOG_PATH.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(CATALOG_PATH)


def classify_capabilities(item, detail=None):
    detail = detail or {}
    identity = " ".join(
        str(value or "")
        for value in (
            item.get("id", ""),
            detail.get("Name", ""),
            detail.get("ChineseName", ""),
            detail.get("ModelType", ""),
            detail.get("Architectures", ""),
            detail.get("Tags", ""),
            detail.get("Tasks", ""),
        )
    ).lower()
    readme = str(detail.get("ReadMeContent") or "")[:6000].lower()
    model_infos = detail.get("ModelInfos") or {}
    try:
        chat_template = str(
            ((model_infos.get("safetensor") or {}).get("chat_template") or "")
        ).lower()
    except Exception:
        chat_template = ""
    capabilities = []
    vision_identity = any(
        token in identity
        for token in (
            "vision",
            "visual",
            "multimodal",
            "multimodal",
            "-vl",
            "vl_",
            "vl-",
            "internvl",
            "image understanding",
        )
    )
    template_vision = any(
        token in chat_template
        for token in ("image_pad", "image_url", "'image'", '"image"', "vision_start")
    )
    explicit_vision = any(
        token in readme
        for token in (
            "natively multimodal",
            "native multimodal",
            "multimodal model",
            "vision-language model",
            "natively processes images",
            "image understanding capabilities",
            "supports image understanding",
        )
    )
    image_understanding = bool(vision_identity or template_vision or explicit_vision)
    if image_understanding:
        capabilities.append("image_understanding")
    template_video = any(
        token in chat_template
        for token in ("video_pad", "video_url", "'video'", '"video"')
    )
    explicit_video = any(
        token in readme
        for token in (
            "video understanding",
            "images and videos",
            "image and video",
            "text, image, and video",
        )
    )
    if image_understanding and (template_video or explicit_video):
        capabilities.append("video_understanding")
    if any(
        token in f"{identity} {readme}"
        for token in (
            "text-to-image",
            "text to image",
            "文生图",
            "image generation",
            "image-generation",
            "diffusers",
            "stable diffusion",
            "diffusion pipeline",
            "生成图片",
        )
    ):
        capabilities.append("text_to_image")
    if any(
        token in f"{identity} {readme}"
        for token in (
            "image edit",
            "image editing",
            "图像编辑",
            "图片编辑",
            "inpaint",
            "image-to-image",
            "img2img",
        )
    ):
        capabilities.append("image_edit")
    return tuple(dict.fromkeys(capabilities))


def _normalize_model(item, detail=None):
    detail = detail or {}
    capabilities = classify_capabilities(item, detail)
    created = item.get("created") or detail.get("CreatedTime") or 0
    try:
        created = int(created)
    except (TypeError, ValueError):
        created = 0
    try:
        downloads = int(detail.get("Downloads") or 0)
    except (TypeError, ValueError):
        downloads = 0
    return {
        "model": str(item.get("id") or "").strip(),
        "online": True,
        "capabilities": list(capabilities),
        "downloads": downloads,
        "created": created,
        "name": str(detail.get("Name") or item.get("id") or ""),
        "description": str(detail.get("Description") or "")[:1000],
        "source": "modelscope-online",
        "checked_at": _now(),
        "health": {
            "status": "unknown",
            "consecutive_failures": 0,
            "last_error": "",
            "last_checked": "",
            "successes": 0,
            "failures": 0,
        },
    }


def _model_sort_key(item):
    health = item.get("health") or {}
    status = health.get("status")
    health_rank = 2 if status == "healthy" else (1 if status in {"unknown", "degraded"} else 0)
    return (
        health_rank,
        int(item.get("downloads") or 0),
        int(item.get("created") or 0),
    )


def get_catalog_snapshot(capability=""):
    catalog = _read_catalog()
    models = list(catalog.get("models") or [])
    if capability:
        models = [
            item for item in models
            if capability in (item.get("capabilities") or [])
            and (item.get("health") or {}).get("status") != "unavailable"
        ]
        models.sort(key=_model_sort_key, reverse=True)
    return {
        **catalog,
        "models": models,
        "selected": {capability: [item.get("model") for item in models[:3]]} if capability else {},
    }


def get_candidates(capability, limit=3):
    snapshot = get_catalog_snapshot(capability)
    healthy = [
        item for item in snapshot["models"]
        if (item.get("health") or {}).get("status") != "unavailable"
    ]
    return [item.get("model") for item in healthy[: max(1, int(limit or 3))]]


async def _fetch_json(session, url, headers, timeout):
    async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as response:
        if response.status != 200:
            body = await response.text()
            raise RuntimeError(f"HTTP {response.status}: {body[:300]}")
        return await response.json()


async def _fetch_detail(session, model_id, headers):
    url = f"https://modelscope.cn/api/v1/models/{model_id}"
    payload = await _fetch_json(session, url, headers, 20)
    return payload.get("Data") or payload.get("data") or {}


async def refresh_catalog(*, force=False, reason=""):
    """刷新在线目录；失败时保留旧目录，不生成虚构候选。"""
    async with _catalog_lock:
        previous = _read_catalog()
        checked = previous.get("checked_at", "")
        try:
            checked_at = datetime.fromisoformat(checked)
            age = (datetime.now(timezone.utc) - checked_at).total_seconds()
        except Exception:
            age = 10**9
        if not force and previous.get("models") and age < CATALOG_TTL_SECONDS:
            return get_catalog_snapshot()

        base_url = str(config.modelscope_base_url or "").rstrip("/")
        key = str(config.modelscope_api_key or "").strip()
        if not base_url or not key:
            previous["last_error"] = "ModelScope 凭据或 base_url 未配置"
            previous["last_attempt"] = _now()
            _write_catalog(previous)
            return get_catalog_snapshot()
        headers = {"Authorization": f"Bearer {key}"}
        try:
            async with aiohttp.ClientSession() as session:
                online_payload = await _fetch_json(
                    session,
                    f"{base_url}/models",
                    headers,
                    30,
                )
                listed = online_payload.get("data") or online_payload.get("models") or []
                listed = [
                    item for item in listed
                    if isinstance(item, dict) and str(item.get("id") or "").strip()
                ][:MAX_REMOTE_DETAILS]
                details = {}

                async def fetch(item):
                    model_id = str(item["id"])
                    try:
                        details[model_id] = await _fetch_detail(session, model_id, headers)
                    except Exception:
                        details[model_id] = {}

                await asyncio.gather(*(fetch(item) for item in listed))
        except Exception as exc:
            previous["last_error"] = f"{type(exc).__name__}: {exc}"
            previous["last_attempt"] = _now()
            _write_catalog(previous)
            return get_catalog_snapshot()

        old_health = {
            item.get("model"): item.get("health", {})
            for item in previous.get("models", [])
            if isinstance(item, dict)
        }
        models = [
            _normalize_model(item, details.get(str(item.get("id"))))
            for item in listed
        ]
        online_names = {item["model"] for item in models}
        models.extend(
            item for item in previous.get("models", [])
            if isinstance(item, dict)
            and item.get("source") == "bootstrap-config"
            and item.get("model") not in online_names
        )
        for item in models:
            item["health"] = old_health.get(item["model"], item["health"])
        if not previous.get("bootstrap_migrated"):
            configured = _bootstrap_models()
            existing = {item["model"] for item in models}
            for model_id in configured:
                if model_id in existing:
                    continue
                try:
                    async with aiohttp.ClientSession() as session:
                        detail = await _fetch_detail(session, model_id, headers)
                except Exception:
                    detail = {}
                bootstrap = _normalize_model(
                    {"id": model_id, "created": detail.get("CreatedTime", 0)},
                    detail,
                )
                if bootstrap["capabilities"]:
                    bootstrap["source"] = "bootstrap-config"
                    models.append(bootstrap)
                    existing.add(model_id)
        catalog = {
            "generated_at": _now(),
            "last_attempt": _now(),
            "checked_at": _now(),
            "reason": reason,
            "models": models,
            "last_error": "",
            "bootstrap_migrated": True,
        }
        _write_catalog(catalog)
        return get_catalog_snapshot()


def _bootstrap_models():
    path = Path("config") / "ai_model_chains.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    return [
        str(item).strip()
        for key in ("vision_models", "image_generation_models")
        for item in (value.get(key) or [])
        if "/" in str(item)
    ][:10]


async def ensure_candidates(capability, run=None, limit=3):
    limit = max(1, int(limit or 3))
    values = get_candidates(capability, limit=limit)
    if len(values) >= limit:
        return values
    if run is None:
        await refresh_catalog()
        values = get_candidates(capability, limit=limit)
    elif run.reserve_catalog_refresh():
        await refresh_catalog(force=True, reason=f"候选不足：{capability}")
        values = get_candidates(capability, limit=limit)
    if values:
        return values
    # 首次部署尚无自动目录时，用当前配置完成一次迁移；目录一旦生成便不再作为选择入口。
    if not CATALOG_PATH.exists():
        from src.support.ai.model_chains import (
            get_image_generation_model_chain,
            get_vision_model_chain,
        )
        if capability in {"image_understanding", "video_understanding"}:
            return get_vision_model_chain()[:limit]
        return get_image_generation_model_chain()[:limit]
    return []


def mark_model_result(model, *, status, error="", capability=""):
    with _health_lock:
        catalog = _read_catalog()
        models = list(catalog.get("models") or [])
        changed = False
        for item in models:
            if item.get("model") != model:
                continue
            health = dict(item.get("health") or {})
            health["last_checked"] = _now()
            health["last_error"] = str(error or "")[:500]
            if status == "healthy":
                health["status"] = "healthy"
                health["consecutive_failures"] = 0
                health["successes"] = int(health.get("successes") or 0) + 1
            elif status == "unavailable":
                health["status"] = "unavailable"
                health["consecutive_failures"] = int(health.get("consecutive_failures") or 0) + 1
                health["failures"] = int(health.get("failures") or 0) + 1
            else:
                health["consecutive_failures"] = int(health.get("consecutive_failures") or 0) + 1
                health["failures"] = int(health.get("failures") or 0) + 1
                health["status"] = "degraded" if health["consecutive_failures"] >= 2 else "unknown"
            item["health"] = health
            changed = True
        if changed:
            catalog["models"] = models
            _write_catalog(catalog)


def classify_upstream_error(status, text):
    value = str(text or "").lower()
    if status in (401, 403):
        return "authentication"
    if status == 400 and any(
        token in value for token in ("invalid image", "image url", "prompt", "parameter", "输入")
    ):
        return "input"
    if status == 404 or any(token in value for token in ("model not found", "invalid model", "模型不存在", "模型已下线")):
        return "model_unavailable"
    if any(token in value for token in ("account quota", "balance", "余额", "账号额度", "魔粒不足", "quota exceeded")):
        return "account_quota"
    if any(token in value for token in ("daily limit", "model quota", "模型额度", "今日额度")):
        return "model_quota"
    if status == 429 or any(token in value for token in ("rate limit", "too many requests", "限流", "繁忙")):
        return "rate_limit"
    if status in (500, 502, 503, 504):
        return "upstream_temporary"
    return "unknown"


__all__ = [
    "CATALOG_PATH",
    "CATALOG_TTL_SECONDS",
    "classify_capabilities",
    "classify_upstream_error",
    "ensure_candidates",
    "get_candidates",
    "get_catalog_snapshot",
    "mark_model_result",
    "refresh_catalog",
]
