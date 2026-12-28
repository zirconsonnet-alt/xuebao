import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai.model_requests import ModelRun
from src.services._vision import image_jobs
from src.services._vision import image_generation_api as api
from src.services._vision import model_catalog
from src.services._vision.image_generation_api import ImageGenerationApiMixin
from src.support.ai import config, model_chains
from src.support.db import GroupDatabase
import src.ops_panel as ops_panel


def _write_catalog(path, models, **extra):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"models": models, **extra}, ensure_ascii=False),
        encoding="utf-8",
    )


def _model(name, *, capabilities, health="unknown", downloads=0, created=0, source="modelscope-online"):
    return {
        "model": name,
        "source": source,
        "capabilities": capabilities,
        "health": {"status": health},
        "downloads": downloads,
        "created": created,
    }


def test_catalog_capability_filter_sorting_and_bootstrap_exclusion(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    monkeypatch.setattr(model_catalog, "CATALOG_PATH", path)
    _write_catalog(
        path,
        [
            _model(
                "legacy/manual",
                capabilities=["image_understanding"],
                health="healthy",
                downloads=999999,
                source="bootstrap-config",
            ),
            _model(
                "online/unavailable",
                capabilities=["image_understanding"],
                health="unavailable",
                downloads=99999,
            ),
            _model(
                "online/degraded",
                capabilities=["image_understanding"],
                health="degraded",
                downloads=1000,
            ),
            _model(
                "online/unknown",
                capabilities=["image_understanding"],
                health="unknown",
                downloads=100,
            ),
            _model(
                "online/healthy",
                capabilities=["image_understanding"],
                health="healthy",
                downloads=1,
            ),
            _model(
                "online/video",
                capabilities=["video_understanding"],
                health="healthy",
                downloads=500,
            ),
        ],
    )
    assert model_catalog.get_candidates("image_understanding", limit=3) == [
        "online/healthy",
        "online/unknown",
        "online/degraded",
    ]
    assert model_catalog.get_candidates("video_understanding", limit=3) == [
        "online/video",
    ]
    snapshot = model_catalog.get_catalog_snapshot("image_understanding")
    assert snapshot["selected"]["image_understanding"] == [
        "online/healthy",
        "online/unknown",
        "online/degraded",
    ]


def test_refresh_removes_manual_bootstrap_and_never_fabricates_candidates(
    tmp_path,
    monkeypatch,
):
    path = tmp_path / "catalog.json"
    monkeypatch.setattr(model_catalog, "CATALOG_PATH", path)
    monkeypatch.setattr(config, "modelscope_api_key", "test-key")
    monkeypatch.setattr(config, "modelscope_base_url", "https://modelscope.invalid/v1")
    _write_catalog(
        path,
        [
            _model(
                "legacy/manual",
                capabilities=["text_to_image"],
                health="healthy",
                source="bootstrap-config",
            )
        ],
        bootstrap_migrated=True,
    )

    async def fake_fetch(_session, url, _headers, _timeout):
        if url.endswith("/models"):
            return {
                "data": [
                    {"id": "org/auto-image", "created": 123},
                    {"id": "org/text-only", "created": 456},
                ]
            }
        model_id = url.split("/models/", 1)[-1]
        if model_id == "org/auto-image":
            return {
                "Data": {
                    "Name": "Auto Image",
                    "ReadMeContent": "text-to-image diffusion pipeline",
                    "Downloads": 321,
                    "CreatedTime": 123,
                }
            }
        return {"Data": {"Name": "Text", "ReadMeContent": "纯文本模型"}}

    monkeypatch.setattr(model_catalog, "_fetch_json", fake_fetch)
    asyncio.run(model_catalog.refresh_catalog(force=True, reason="test-refresh"))
    assert model_catalog.get_candidates("text_to_image") == ["org/auto-image"]
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert all(item.get("source") != "bootstrap-config" for item in persisted["models"])
    assert persisted["refresh_needed"] is False

    path.unlink()
    monkeypatch.setattr(config, "modelscope_api_key", "")
    asyncio.run(model_catalog.refresh_catalog(force=True, reason="no-credentials"))
    assert model_catalog.get_candidates("text_to_image") == []
    assert asyncio.run(
        model_catalog.ensure_candidates(
            "text_to_image",
            run=ModelRun(None, "normal"),
            limit=3,
        )
    ) == []


def test_candidate_shortage_forces_one_refresh_per_run(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    monkeypatch.setattr(model_catalog, "CATALOG_PATH", path)
    _write_catalog(
        path,
        [_model("online/only", capabilities=["image_understanding"], health="healthy")],
    )
    calls = []

    async def fake_refresh(*, force=False, reason=""):
        calls.append((force, reason))
        return model_catalog.get_catalog_snapshot()

    monkeypatch.setattr(model_catalog, "refresh_catalog", fake_refresh)
    run = ModelRun(None, "normal")
    assert asyncio.run(
        model_catalog.ensure_candidates("image_understanding", run=run, limit=3)
    ) == ["online/only"]
    assert len(calls) == 1 and calls[0][0] is True
    asyncio.run(
        model_catalog.ensure_candidates("image_understanding", run=run, limit=3)
    )
    assert len(calls) == 1
    neighbor = ModelRun(None, "normal")
    asyncio.run(
        model_catalog.ensure_candidates("image_understanding", run=neighbor, limit=3)
    )
    assert len(calls) == 2

    catalog = json.loads(path.read_text(encoding="utf-8"))
    catalog["models"] = [
        _model(f"online/{index}", capabilities=["image_understanding"], health="healthy")
        for index in range(3)
    ]
    catalog["refresh_needed"] = True
    _write_catalog(path, catalog["models"], refresh_needed=True)
    forced = ModelRun(None, "normal")
    asyncio.run(
        model_catalog.ensure_candidates("image_understanding", run=forced, limit=3)
    )
    assert len(calls) == 3 and calls[-1][0] is True


def test_mark_model_result_records_health_and_refresh_signal(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    monkeypatch.setattr(model_catalog, "CATALOG_PATH", path)
    _write_catalog(
        path,
        [
            _model("online/first", capabilities=["image_understanding"], downloads=10),
            _model("online/second", capabilities=["image_understanding"], downloads=5),
            _model("online/third", capabilities=["image_understanding"], downloads=1),
        ],
    )
    model_catalog.mark_model_result("online/first", status="unavailable", error="model offline")
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["refresh_needed"] is True
    assert model_catalog.get_candidates("image_understanding") == [
        "online/second",
        "online/third",
    ]
    model_catalog.mark_model_result("online/third", status="healthy")
    assert model_catalog.get_candidates("image_understanding")[0] == "online/third"


def test_media_model_chains_are_inert_and_ops_panel_has_no_manual_fallback(
    tmp_path,
    monkeypatch,
):
    chains_path = tmp_path / "ai_model_chains.json"
    chains_path.write_text(
        json.dumps(
            {
                "llm_models": ["deepseek-flash"],
                "vision_models": ["legacy/vision"],
                "image_generation_models": ["legacy/image"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(model_chains, "AI_MODEL_CHAINS_CONFIG_PATH", chains_path)
    loaded = model_chains.load_ai_model_chains()
    assert loaded["llm_models"] == ["deepseek-flash"]
    assert "vision_models" not in loaded
    assert "image_generation_models" not in loaded
    assert model_chains.get_vision_model_chain() == []
    assert model_chains.get_image_generation_model_chain() == []

    config_dir = tmp_path / "ops-config"
    config_dir.mkdir()
    (config_dir / "ai_model_chains.json").write_text(
        chains_path.read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (config_dir / "ai_support_secrets.json").write_text(
        json.dumps({"modelscope_api_key": "secret"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(ops_panel, "_ai_config_dir", lambda: config_dir)
    without_catalog = ops_panel._build_model_status("")
    categories = {item["key"]: item for item in without_catalog["categories"]}
    assert categories["vision_models"]["models"] == []
    assert categories["image_generation_models"]["models"] == []
    assert categories["vision_models"]["selected"] == []
    assert categories["image_generation_models"]["selected"] == []

    (config_dir / "ai_model_catalog.json").write_text(
        json.dumps(
            {
                "models": [
                    _model(
                        "legacy/manual",
                        capabilities=["text_to_image"],
                        health="healthy",
                        downloads=99999,
                        source="bootstrap-config",
                    ),
                    _model(
                        "online/image",
                        capabilities=["text_to_image"],
                        health="healthy",
                        downloads=20,
                    ),
                    _model(
                        "online/offline",
                        capabilities=["text_to_image"],
                        health="unavailable",
                        downloads=30,
                    ),
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    with_catalog = ops_panel._build_model_status("")
    image_category = next(
        item
        for item in with_catalog["categories"]
        if item["key"] == "image_generation_models"
    )
    assert image_category["selected"] == ["online/image"]
    assert [item["model"] for item in image_category["models"]] == [
        "online/image",
        "online/offline",
    ]
    assert image_category["models"][0]["selected"] is True


class _ErrorResponse:
    def __init__(self, status, body):
        self.status = status
        self.body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def text(self):
        return self.body


class _Session:
    def __init__(self, responses):
        self.responses = responses
        self.posted = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    def post(self, _url, **kwargs):
        payload = json.loads(kwargs["data"].decode("utf-8"))
        model = payload["model"]
        self.posted.append(model)
        return self.responses(model)


def test_image_generation_switches_records_rate_limit_and_caps_at_three_models(
    monkeypatch,
):
    async def candidates(capability, **_kwargs):
        if capability == "text_to_image":
            return ["m1", "m2", "m3", "m4"]
        return []

    recorded = []
    health = []
    monkeypatch.setattr(api, "ensure_candidates", candidates)
    monkeypatch.setattr(api, "has_upstream_for_model", lambda _model: True)
    monkeypatch.setattr(
        api,
        "get_upstream_context",
        lambda _model: SimpleNamespace(
            base_url="https://provider.invalid",
            headers={},
        ),
    )
    monkeypatch.setattr(api, "estimate_call", lambda *_args, **_kwargs: {"timeout": 5})
    monkeypatch.setattr(
        api,
        "record_call",
        lambda *args, **kwargs: recorded.append((args, kwargs)),
    )
    monkeypatch.setattr(
        api,
        "mark_model_result",
        lambda model, **kwargs: health.append((model, kwargs["status"])),
    )
    session = _Session(lambda _model: _ErrorResponse(500, "upstream temporary"))
    monkeypatch.setattr(api.aiohttp, "ClientSession", lambda: session)
    ok, message = asyncio.run(ImageGenerationApiMixin()._generate_image_api("cat"))
    assert ok is False and message
    assert session.posted == ["m1", "m2", "m3"]
    assert [item[0][0] for item in recorded] == ["m1", "m2", "m3"]
    assert all(item[1]["outcome"] == "failure" for item in recorded)
    assert health == [
        ("m1", "degraded"),
        ("m2", "degraded"),
        ("m3", "degraded"),
    ]


def test_rate_limit_switches_and_records_result_variant_with_stages(monkeypatch):
    responses = {
        "m1": _ErrorResponse(429, "too many requests"),
    }

    class SuccessResponse:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def json(self):
            return {
                "size": "1024x768",
                "data": [{"url": "https://example.invalid/image.png"}],
            }

    class MixedSession(_Session):
        def post(self, _url, **kwargs):
            payload = json.loads(kwargs["data"].decode("utf-8"))
            model = payload["model"]
            self.posted.append(model)
            return responses.get(model, SuccessResponse())

    recorded = []
    health = []

    async def candidates(capability, **_kwargs):
        return ["m1", "m2", "m3"] if capability == "text_to_image" else []

    monkeypatch.setattr(api, "ensure_candidates", candidates)
    monkeypatch.setattr(api, "has_upstream_for_model", lambda _model: True)
    monkeypatch.setattr(
        api,
        "get_upstream_context",
        lambda _model: SimpleNamespace(
            base_url="https://provider.invalid",
            headers={},
        ),
    )
    monkeypatch.setattr(api, "estimate_call", lambda *_args, **_kwargs: {"timeout": 5})
    monkeypatch.setattr(
        api,
        "record_call",
        lambda *args, **kwargs: recorded.append((args, kwargs)),
    )
    monkeypatch.setattr(
        api,
        "mark_model_result",
        lambda model, **kwargs: health.append((model, kwargs["status"])),
    )
    session = MixedSession(responses)
    monkeypatch.setattr(api.aiohttp, "ClientSession", lambda: session)
    ok, url = asyncio.run(ImageGenerationApiMixin()._generate_image_api("cat"))
    assert ok is True and url.endswith("image.png")
    assert session.posted == ["m1", "m2"]
    assert [item[1]["outcome"] for item in recorded] == ["rate_limit", "success"]
    success = recorded[-1][1]
    assert success["variant"] == "size=1024x768;count=1"
    assert set(success["stages"]) == {"submit", "upstream", "generation"}
    assert health == [("m1", "degraded"), ("m2", "healthy")]


def test_job_backed_success_records_variant_delivery_and_sends_once(
    tmp_path,
    monkeypatch,
):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    db.insert_ledger(
        user_id=7,
        currency="points",
        delta=5,
        reason="seed",
        idempotency_key="seed",
    )
    db.apply_points_cost(
        user_id=7,
        cost_points=1,
        reason="image",
        idempotency_key="integration-job",
    )
    sent = []

    async def send(message):
        sent.append(message)
        return {"message_id": 100 + len(sent)}

    group = SimpleNamespace(group_id=123, self_id=99, db=db, send_msg=send)

    class SuccessResponse:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def json(self):
            return {
                "size": "1024x768",
                "data": [{"url": "https://example.invalid/one.png"}],
            }

    class IntegrationSession(_Session):
        def post(self, _url, **kwargs):
            payload = json.loads(kwargs["data"].decode("utf-8"))
            self.posted.append(payload["model"])
            return SuccessResponse()

    calls = []
    deliveries = []
    health = []

    async def candidates(capability, **_kwargs):
        return ["m1"] if capability == "text_to_image" else []

    async def download(_url):
        return b"image"

    monkeypatch.setattr(api, "ensure_candidates", candidates)
    monkeypatch.setattr(api, "has_upstream_for_model", lambda _model: True)
    monkeypatch.setattr(
        api,
        "get_upstream_context",
        lambda _model: SimpleNamespace(
            base_url="https://provider.invalid",
            headers={},
        ),
    )
    monkeypatch.setattr(api, "estimate_call", lambda *_args, **_kwargs: {"timeout": 5})
    monkeypatch.setattr(api, "_start_image_observation", lambda *_args: (None, None))
    monkeypatch.setattr(api, "_finish_image_observation", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        api,
        "record_call",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )
    monkeypatch.setattr(
        api,
        "mark_model_result",
        lambda model, **kwargs: health.append((model, kwargs["status"])),
    )
    monkeypatch.setattr(
        image_jobs,
        "record_delivery",
        lambda *args, **kwargs: deliveries.append((args, kwargs)) or True,
    )
    monkeypatch.setattr(image_jobs, "download_generated_image", download)
    session = IntegrationSession({})
    monkeypatch.setattr(api.aiohttp, "ClientSession", lambda: session)

    async def run():
        service = ImageGenerationApiMixin()
        result = await image_jobs.submit_image_job(
            group,
            user_id=7,
            self_id=99,
            message_id=42,
            prompt="cat",
            charge_key="integration-job",
            generate=service._generate_image_api,
            submission={},
        )
        assert result["pending"] and result["message"] == ""
        await asyncio.gather(*list(image_jobs._workers.values()))
        await asyncio.sleep(0)

    try:
        asyncio.run(run())
        assert session.posted == ["m1"]
        assert len(sent) == 1
        assert sent[0][0].type == "reply" and sent[0][0].data["id"] == "42"
        assert "image" in [part.type for part in sent[0]]
        assert len(calls) == 1
        assert calls[0][1]["variant"] == "size=1024x768;count=1"
        assert set(calls[0][1]["stages"]) == {"submit", "upstream", "generation"}
        assert len(deliveries) == 1
        assert deliveries[0][1]["variant"] == "size=1024x768;count=1"
        assert health == [("m1", "healthy")]
        stored = db.get_service_state_entry(
            "vision",
            "image_jobs",
            image_jobs.hashlib.sha256(b"integration-job").hexdigest()[:32],
        )
        assert stored["status"] == "succeeded"
        assert stored["variant"] == "size=1024x768;count=1"
    finally:
        db.conn.close()


def test_unavailable_model_refreshes_candidates_and_switches(monkeypatch):
    candidate_calls = [0]
    recorded = []
    health = []

    async def candidates(capability, **_kwargs):
        if capability != "text_to_image":
            return []
        candidate_calls[0] += 1
        if candidate_calls[0] == 1:
            return ["m1", "m2"]
        return ["m2", "m3"]

    class SuccessResponse:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def json(self):
            return {
                "size": "512x512",
                "data": [{"url": "https://example.invalid/ok.png"}],
            }

    class RefreshingSession(_Session):
        def post(self, _url, **kwargs):
            payload = json.loads(kwargs["data"].decode("utf-8"))
            model = payload["model"]
            self.posted.append(model)
            if model == "m1":
                return _ErrorResponse(404, "model not found")
            return SuccessResponse()

    monkeypatch.setattr(api, "ensure_candidates", candidates)
    monkeypatch.setattr(api, "has_upstream_for_model", lambda _model: True)
    monkeypatch.setattr(
        api,
        "get_upstream_context",
        lambda _model: SimpleNamespace(
            base_url="https://provider.invalid",
            headers={},
        ),
    )
    monkeypatch.setattr(api, "estimate_call", lambda *_args, **_kwargs: {"timeout": 5})
    monkeypatch.setattr(
        api,
        "record_call",
        lambda *args, **kwargs: recorded.append((args, kwargs)),
    )
    monkeypatch.setattr(
        api,
        "mark_model_result",
        lambda model, **kwargs: health.append((model, kwargs["status"])),
    )
    session = RefreshingSession({})
    monkeypatch.setattr(api.aiohttp, "ClientSession", lambda: session)
    ok, url = asyncio.run(ImageGenerationApiMixin()._generate_image_api("cat"))
    assert ok is True and url.endswith("ok.png")
    assert candidate_calls[0] >= 2
    assert session.posted == ["m1", "m2"]
    assert health == [("m1", "unavailable"), ("m2", "healthy")]
    assert [item[1]["outcome"] for item in recorded] == ["failure", "success"]


def test_account_quota_stops_immediately_and_refunds_once(tmp_path, monkeypatch):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    db.insert_ledger(
        user_id=7,
        currency="points",
        delta=5,
        reason="seed",
        idempotency_key="seed",
    )
    db.apply_points_cost(
        user_id=7,
        cost_points=1,
        reason="image",
        idempotency_key="quota-job",
    )
    sent = []

    async def send(message):
        sent.append(message)
        return {"message_id": 100 + len(sent)}

    group = SimpleNamespace(group_id=123, self_id=99, db=db, send_msg=send)
    posted = []
    recorded = []
    health = []

    class QuotaSession(_Session):
        def post(self, _url, **kwargs):
            payload = json.loads(kwargs["data"].decode("utf-8"))
            posted.append(payload["model"])
            return _ErrorResponse(429, "account quota balance 余额不足")

    async def candidates(capability, **_kwargs):
        return ["m1", "m2", "m3"] if capability == "text_to_image" else []

    monkeypatch.setattr(api, "ensure_candidates", candidates)
    monkeypatch.setattr(api, "has_upstream_for_model", lambda _model: True)
    monkeypatch.setattr(
        api,
        "get_upstream_context",
        lambda _model: SimpleNamespace(
            base_url="https://provider.invalid",
            headers={},
        ),
    )
    monkeypatch.setattr(api, "estimate_call", lambda *_args, **_kwargs: {"timeout": 5})
    monkeypatch.setattr(
        api,
        "record_call",
        lambda *args, **kwargs: recorded.append((args, kwargs)),
    )
    monkeypatch.setattr(
        api,
        "mark_model_result",
        lambda *args, **kwargs: health.append((args, kwargs)),
    )
    session = QuotaSession({})
    monkeypatch.setattr(api.aiohttp, "ClientSession", lambda: session)

    async def run():
        service = ImageGenerationApiMixin()
        result = await image_jobs.submit_image_job(
            group,
            user_id=7,
            self_id=99,
            message_id=42,
            prompt="cat",
            charge_key="quota-job",
            generate=service._generate_image_api,
            submission={},
        )
        assert result["pending"]
        await asyncio.gather(*list(image_jobs._workers.values()))
        await asyncio.sleep(0)

    try:
        asyncio.run(run())
        assert posted == ["m1"]
        assert len(recorded) == 1 and recorded[0][1]["outcome"] == "failure"
        assert health == []
        assert len(sent) == 1
        assert db.get_balance(user_id=7, currency="points") == 5
        stored = db.get_service_state_entry("vision", "image_jobs", image_jobs.hashlib.sha256(b"quota-job").hexdigest()[:32])
        assert stored["status"] == "failed"
        assert stored["points_refunded"] == 1
        job = image_jobs.ImageJob(group, "quota-job", stored)
        job.refund()
        assert db.conn.execute(
            "SELECT COUNT(*) FROM points_ledger WHERE ref_type='points_refund'"
        ).fetchone()[0] == 1
    finally:
        db.conn.close()
