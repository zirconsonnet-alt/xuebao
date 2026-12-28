import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
import pytest

from src.services._ai.model_requests import ModelRun, model_run
from src.services._vision import image_generation_api as image_api
from src.services._vision import image_jobs
from src.services._vision.image_generation_api import ImageGenerationApiMixin
from src.services.suno import SunoService
from src.support import ai as ai_support
from src.support.ai import ApiSpeechGenerator
from src.support.db import GroupDatabase
from src.support.model_cost import CostLedger, UNIT
from src.support.timezone import BOT_TIMEZONE


def _native_rows(root, sql="SELECT * FROM native_attempts ORDER BY at,id"):
    ledger = CostLedger(root)
    with ledger.connection() as db:
        return [dict(row) for row in db.execute(sql).fetchall()]


def test_native_ledger_separates_units_unknown_costs_and_archives_history(tmp_path):
    ledger = CostLedger(tmp_path)
    now = datetime(2026, 12, 28, 12, tzinfo=BOT_TIMEZONE)
    common = dict(
        task_id="task:stable",
        job_id="job-1",
        bot_id="99",
        group_id="123",
        user_id="7",
    )
    image = ledger.start_native(
        provider="modelscope",
        model="vendor/image-model",
        flow="image_generation",
        operation="image_generations_submit",
        unit="image_request",
        units=1,
        dedupe_key="image:job-1",
        when=now,
        **common,
    )
    duplicate = ledger.start_native(
        provider="modelscope",
        model="vendor/image-model",
        flow="image_generation",
        operation="image_generations_submit",
        unit="image_request",
        units=1,
        dedupe_key="image:job-1",
        when=now,
        **common,
    )
    assert duplicate == image
    ledger.finish_native(image, status="success", provider_job_id="provider-task")

    tts_ok = ledger.start_native(
        provider="tts_api",
        model="voice-a",
        flow="tts",
        operation="speech_slice",
        unit="character",
        units=10,
        job_id="req:1",
        task_id="task:tts",
        when=now,
        **{key: common[key] for key in ("bot_id", "group_id", "user_id")},
    )
    ledger.finish_native(tts_ok, status="success")
    tts_failed = ledger.start_native(
        provider="tts_api",
        model="voice-a",
        flow="tts",
        operation="speech_slice",
        unit="character",
        units=5,
        job_id="req:2",
        task_id="task:tts",
        when=now,
        **{key: common[key] for key in ("bot_id", "group_id", "user_id")},
    )
    ledger.finish_native(tts_failed, status="failed", error_type="http_500")

    suno_known = ledger.start_native(
        provider="suno",
        flow="suno_generation",
        unit="music_generation",
        units=1,
        task_id="task:suno",
        job_id="suno:known",
        credits=5,
        credits_source="provider_response",
        when=now,
        **{key: common[key] for key in ("bot_id", "group_id", "user_id")},
    )
    ledger.finish_native(suno_known, status="success")
    suno_unknown = ledger.start_native(
        provider="suno",
        flow="suno_generation",
        unit="music_generation",
        units=1,
        task_id="task:suno",
        job_id="suno:unknown",
        when=now,
        **{key: common[key] for key in ("bot_id", "group_id", "user_id")},
    )
    ledger.finish_native(suno_unknown, status="timeout", error_type="TimeoutError")

    report = ledger.report(now)
    assert report["today"] == 0 and report["details"] == []
    native = report["native"]
    assert native["today"]["calls"] == 5
    assert native["today"]["successes"] == 3
    assert native["today"]["failures"] == 1
    assert native["today"]["timeouts"] == 1
    assert native["today"]["native_units"] == {
        "image_request": 1.0,
        "character": 15.0,
        "music_generation": 2.0,
    }
    assert native["today"]["known_costs"] == 0
    assert native["today"]["unknown_costs"] == 5
    assert native["today"]["amount_cny"] is None
    assert native["today"]["credits"] == 5.0
    assert native["today"]["credits_reported"] == 1
    assert native["today"]["credits_unknown"] == 4
    assert all(row["amount_cny"] is None for row in native["details"])

    with ledger.connection() as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0

    old_time = now - timedelta(days=91)
    old = ledger.start_native(
        provider="old-provider",
        flow="old-flow",
        unit="call",
        units=1,
        task_id="task:old",
        when=old_time,
    )
    ledger.finish_native(old, status="success")
    expired = ledger.start_native(
        provider="expired-provider",
        flow="old-flow",
        unit="call",
        units=1,
        task_id="task:expired",
        when=now - timedelta(days=400),
    )
    ledger.finish_native(expired, status="success")
    archived = ledger.report(now)["native"]
    assert any(row["provider"] == "old-provider" for row in archived["history"])
    assert not any(row["provider"] == "expired-provider" for row in archived["history"])
    with ledger.connection() as db:
        assert db.execute(
            "SELECT count(*) FROM native_attempts WHERE provider='old-provider'"
        ).fetchone()[0] == 0
        assert db.execute(
            "SELECT attempts FROM native_monthly WHERE provider='old-provider'"
        ).fetchone()[0] == 1


def test_ops_panel_model_cost_exposes_native_report(tmp_path, monkeypatch):
    import src.ops_panel as ops_panel

    summary_dir = tmp_path / "ops-ai"
    summary_dir.mkdir()
    (summary_dir / "model-cost-summary.json").write_text(
        json.dumps({"native": {"today": {"calls": 2, "unknown_costs": 2}}}),
        encoding="utf8",
    )
    monkeypatch.setenv("OPS_PANEL_AI_CONFIG_DIR", str(summary_dir))
    monkeypatch.delenv("OPS_PANEL_TOKEN", raising=False)
    response = TestClient(ops_panel.app).get("/api/model-cost")
    assert response.status_code == 200
    assert response.json()["native"]["today"]["calls"] == 2


def _group_db(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    sent = []

    async def send_msg(message):
        sent.append(message)
        return {"message_id": 100 + len(sent)}

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        db=db,
        send_msg=send_msg,
        temp_path=tmp_path,
    )
    return db, group, sent


async def _drain_image_jobs():
    await asyncio.gather(*list(image_jobs._workers.values()))
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_image_generation_records_one_native_submission_across_resume(
    tmp_path,
    monkeypatch,
):
    db, group, _sent = _group_db(tmp_path)
    counts = {"post": 0, "get": 0}

    class Response:
        def __init__(self, payload):
            self.status = 200
            self.payload = payload

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def json(self):
            return self.payload

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def post(self, *_args, **_kwargs):
            counts["post"] += 1
            return Response({"task_id": "provider-task", "request_id": "provider-request"})

        def get(self, *_args, **_kwargs):
            counts["get"] += 1
            if counts["get"] == 1:
                return Response({"task_status": "RUNNING"})
            return Response({
                "task_status": "SUCCEED",
                "output_images": ["https://example.invalid/image.png"],
            })

    async def candidates(*_args, **_kwargs):
        return ["vendor/image-model"]

    async def download(_url):
        return b"image"

    real_asyncio = asyncio

    async def no_sleep(*_args):
        await real_asyncio.sleep(0)

    monkeypatch.setattr(image_api.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(image_api, "ensure_candidates", candidates)
    monkeypatch.setattr(image_api, "has_upstream_for_model", lambda _model: True)
    monkeypatch.setattr(
        image_api,
        "get_upstream_context",
        lambda _model: SimpleNamespace(base_url="https://provider.invalid", headers={}),
    )
    monkeypatch.setattr(image_api, "estimate_call", lambda *_args, **_kwargs: {"timeout": 5})
    monkeypatch.setattr(image_api, "record_call", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(image_api, "mark_model_result", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(image_api, "asyncio", SimpleNamespace(sleep=no_sleep, TimeoutError=real_asyncio.TimeoutError))
    monkeypatch.setattr(image_api.config, "image_gen_poll_interval", 0, raising=False)
    monkeypatch.setattr(image_jobs, "download_generated_image", download)

    service = ImageGenerationApiMixin()
    try:
        job_id = image_jobs.hashlib.sha256(
            b"native-image-success",
        ).hexdigest()[:32]
        await image_jobs.submit_image_job(
            group,
            user_id=7,
            self_id=99,
            message_id=42,
            prompt="rain",
            charge_key="native-image-success",
            generate=service._generate_image_api,
        )
        await _drain_image_jobs()
        stored = db.get_service_state_entry("vision", "image_jobs", job_id)
        assert stored["status"] == "succeeded"
        assert counts == {"post": 1, "get": 2}

        job = image_jobs.ImageJob(group, job_id, stored)
        token = image_jobs._current_job.set(job)
        try:
            ok, value = await service._generate_image_api("rain")
        finally:
            image_jobs._current_job.reset(token)
        assert ok and value.endswith("image.png")
        assert counts["post"] == 1

        rows = _native_rows(tmp_path)
        assert len(rows) == 1
        row = rows[0]
        assert row["provider"] == "modelscope"
        assert row["model"] == "vendor/image-model"
        assert row["flow"] == "image_generation"
        assert row["operation"] == "image_generations_submit"
        assert row["unit"] == "image_request"
        assert row["units"] == 1.0
        assert row["task"] == stored["task_id"]
        assert row["job_id"] == job_id
        assert row["provider_job_id"] == "provider-task"
        assert row["provider_request_id"] == "provider-request"
        assert (row["bot"], row["gid"], row["uid"]) == ("99", "123", "7")
        assert row["status"] == "success"
        assert row["credits"] is None and row["credits_source"] == "unknown"
        assert row["amount"] is None and row["cost_source"] == "unknown"
        assert "rain" not in json.dumps(row, ensure_ascii=False)
        ledger = CostLedger(tmp_path)
        with ledger.connection() as cost_db:
            assert cost_db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0
    finally:
        db.conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("behavior", "expected_status"),
    [
        pytest.param("http_500", "failed", id="failure"),
        pytest.param("timeout", "timeout", id="timeout"),
    ],
)
async def test_image_generation_records_failure_and_timeout(
    tmp_path,
    monkeypatch,
    behavior,
    expected_status,
):
    db, group, _sent = _group_db(tmp_path)

    class Response:
        status = 500

        async def __aenter__(self):
            if behavior == "timeout":
                raise asyncio.TimeoutError()
            return self

        async def __aexit__(self, *_args):
            return None

        async def text(self):
            return "upstream failed"

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def post(self, *_args, **_kwargs):
            return Response()

    async def candidates(*_args, **_kwargs):
        return ["vendor/image-model"]

    monkeypatch.setattr(image_api.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(image_api, "ensure_candidates", candidates)
    monkeypatch.setattr(image_api, "has_upstream_for_model", lambda _model: True)
    monkeypatch.setattr(
        image_api,
        "get_upstream_context",
        lambda _model: SimpleNamespace(base_url="https://provider.invalid", headers={}),
    )
    monkeypatch.setattr(image_api, "estimate_call", lambda *_args, **_kwargs: {"timeout": 5})
    monkeypatch.setattr(image_api, "record_call", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(image_api, "mark_model_result", lambda *_args, **_kwargs: None)

    job = image_jobs.ImageJob(
        group,
        f"job-{behavior}",
        {
            "task_id": f"task-{behavior}",
            "self_id": 99,
            "user_id": 7,
            "group_id": 123,
            "prompt": "cat",
        },
    )
    token = image_jobs._current_job.set(job)
    try:
        ok, _message = await ImageGenerationApiMixin()._generate_image_api("cat")
    finally:
        image_jobs._current_job.reset(token)
    assert ok is False
    row = _native_rows(tmp_path)[0]
    assert row["status"] == expected_status
    assert row["unit"] == "image_request" and row["units"] == 1.0
    assert row["task"] == f"task-{behavior}"
    assert row["amount"] is None and row["cost_source"] == "unknown"
    db.conn.close()


def _suno_service(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)

    async def send_msg(_message):
        return {"message_id": 1}

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        db=db,
        send_msg=send_msg,
        temp_path=tmp_path,
    )
    service = SunoService.__new__(SunoService)
    service.group = group
    service._config = {
        "enabled": True,
        "base_url": "http://127.0.0.1:3000",
        "request_timeout_seconds": 30,
        "poll_interval_seconds": 0,
        "max_wait_seconds": 10,
    }
    return db, service


@pytest.mark.asyncio
async def test_suno_generation_and_lyrics_submit_once_with_native_units(tmp_path):
    db, service = _suno_service(tmp_path)
    posts = []
    item = {"id": "clip-1", "status": "streaming", "title": "雪山", "model_name": "chirp-v3-5"}

    async def request_json(method, path, *, payload=None, params=None):
        if method == "GET":
            return {"credits_left": 10}
        posts.append((path, payload))
        if path == "/api/generate_lyrics":
            if payload["prompt"] == "雪山歌词":
                return {
                    "lyrics": "雪山之上",
                    "credits_used": 4,
                    "request_id": "lyrics-request",
                }
            return "另一首歌词内容"
        if payload["prompt"] == "未知额度":
            return [dict(item)]
        return {
            "clips": [dict(item)],
            "credits_used": 4,
            "request_id": "sun-request",
        }

    async def audio_info(_clip_ids):
        return [dict(item)]

    async def poll_audio(_clip_ids):
        return [dict(item)]

    service._request_json = request_json
    service._get_audio_information = audio_info
    service._poll_audio_information = poll_audio
    context = {
        "self_id": 99,
        "group_id": 123,
        "user_id": 7,
        "message_id": 42,
        "message": "写一首雪山",
        "_task_id": "suno-task-42",
    }
    try:
        first = await service._generate_music_request(
            prompt="雪山",
            send_output=False,
            request_context=context,
        )
        assert first["data"]["job_id"]
        assert len(posts) == 1
        await service._generate_music_request(
            prompt="雪山",
            send_output=False,
            request_context=context,
        )
        await service._get_limit_request(send_output=False)
        assert len(posts) == 1

        second = await service._generate_music_request(
            prompt="未知额度",
            send_output=False,
            request_context={**context, "message_id": 43, "_task_id": "suno-task-43"},
        )
        assert second["success"] is True
        assert len(posts) == 2

        lyrics = await service._generate_lyrics_request(
            prompt="雪山歌词",
            send_output=False,
            request_context={**context, "message_id": 44, "_task_id": "lyrics-task-44"},
        )
        assert lyrics["success"] is True
        unknown_lyrics = await service._generate_lyrics_request(
            prompt="另一首歌词",
            send_output=False,
            request_context={**context, "message_id": 45, "_task_id": "lyrics-task-45"},
        )
        assert unknown_lyrics["success"] is True

        rows = _native_rows(tmp_path)
        assert len(rows) == 4
        music = [row for row in rows if row["flow"] == "suno_generation"]
        lyric_rows = [row for row in rows if row["flow"] == "suno_lyrics"]
        assert len(music) == 2 and len(lyric_rows) == 2
        assert all(row["provider"] == "suno" for row in rows)
        assert all(row["unit"] == "music_generation" and row["units"] == 1.0 for row in music)
        assert all(row["unit"] == "lyrics_request" and row["units"] == 1.0 for row in lyric_rows)
        assert music[0]["task"] == "suno-task-42"
        assert music[0]["job_id"] == first["data"]["job_id"]
        assert music[0]["provider_job_id"] == "clip-1"
        assert music[0]["model"] == "chirp-v3-5"
        assert music[0]["credits"] == 4.0
        assert music[0]["credits_source"] == "provider_response"
        assert music[0]["amount"] is None and music[0]["cost_source"] == "unknown"
        assert music[1]["task"] == "suno-task-43"
        assert music[1]["credits"] is None and music[1]["credits_source"] == "unknown"
        assert lyric_rows[0]["task"] == "lyrics-task-44"
        assert lyric_rows[0]["job_id"].startswith("suno_lyrics:")
        assert lyric_rows[0]["credits"] == 4.0
        assert lyric_rows[1]["task"] == "lyrics-task-45"
        assert lyric_rows[1]["credits"] is None
        ledger = CostLedger(tmp_path)
        with ledger.connection() as cost_db:
            assert cost_db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0
    finally:
        db.conn.close()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("message", "expected_status"),
    [
        ("Suno API 请求超时：timeout", "timeout"),
        ("Suno API 请求失败（HTTP 500）：failed", "failed"),
    ],
)
async def test_suno_submission_failure_and_timeout_are_native_unknown(
    tmp_path,
    message,
    expected_status,
):
    db, service = _suno_service(tmp_path)

    async def request_json(*_args, **_kwargs):
        raise RuntimeError(message)

    service._request_json = request_json
    context = {
        "self_id": 99,
        "group_id": 123,
        "user_id": 7,
        "message_id": 50,
        "_task_id": f"suno-{expected_status}",
    }
    with pytest.raises(RuntimeError):
        await service._generate_music_request(
            prompt=f"fail-{expected_status}",
            send_output=False,
            request_context=context,
        )
    row = _native_rows(tmp_path)[0]
    assert row["status"] == expected_status
    assert row["task"] == context["_task_id"]
    assert row["credits"] is None and row["credits_source"] == "unknown"
    assert row["amount"] is None and row["cost_source"] == "unknown"
    db.conn.close()


def _tts_session(failure_kind):
    counts = {"post": 0, "get": 0}

    class Response:
        def __init__(self, *, status=200, payload=None, body=b"", failure=False):
            self.status = status
            self.payload = payload or {}
            self.body = body
            self.failure = failure
            self.headers = {"content-length": str(len(body))}

        async def __aenter__(self):
            if self.failure and failure_kind == "timeout":
                raise asyncio.TimeoutError()
            return self

        async def __aexit__(self, *_args):
            return None

        async def text(self):
            return "tts failed"

        async def json(self):
            return self.payload

        async def read(self):
            return self.body

    class Session:
        def post(self, *_args, **_kwargs):
            counts["post"] += 1
            if counts["post"] == 1 and failure_kind == "http":
                return Response(status=500)
            return Response(
                payload={"audio_url": f"/slice-{counts['post']}.wav"},
                failure=counts["post"] == 1 and failure_kind == "timeout",
            )

        def get(self, *_args, **_kwargs):
            counts["get"] += 1
            return Response(body=b"mp3")

    return Session(), counts


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure_kind", "expected_first"),
    [
        pytest.param(None, "success", id="all-success"),
        pytest.param("http", "failed", id="http-failure"),
        pytest.param("timeout", "timeout", id="timeout"),
    ],
)
async def test_api_tts_records_every_http_slice_with_shared_task(
    tmp_path,
    monkeypatch,
    failure_kind,
    expected_first,
):
    ledger = CostLedger(tmp_path)
    run = ModelRun(None, "normal", task_id="tts-stable-task")
    run.user_id = "7"
    run.bot_id = "99"
    run.group_id = "123"
    run.ledger = ledger
    session, counts = _tts_session(failure_kind)
    generator = ApiSpeechGenerator()
    generator.url = "http://tts.invalid"
    generator.voice_path = tmp_path / "speech"
    generator.music_path = tmp_path / "bgm"

    async def get_session():
        return session

    def merge(files, output):
        Path(output).write_bytes(b"merged")
        return True

    monkeypatch.setattr(generator, "get_session", get_session)
    monkeypatch.setattr(generator, "merge_audio_files", merge)
    long_text = "甲" * 20 + "，" + "乙" * 20
    with model_run(run):
        output = await generator.text_to_speech(long_text, "voice-a")
        assert Path(output).exists()
    assert counts["post"] == 2
    rows = _native_rows(tmp_path)
    assert len(rows) == 2
    ordered = sorted(rows, key=lambda row: row["job_id"])
    assert ordered[0]["status"] == expected_first
    assert ordered[1]["status"] == "success"
    assert {row["task"] for row in rows} == {"tts-stable-task"}
    assert {row["provider"] for row in rows} == {"tts_api"}
    assert {row["model"] for row in rows} == {"voice-a"}
    assert {row["flow"] for row in rows} == {"tts"}
    assert {row["unit"] for row in rows} == {"character"}
    assert sorted(row["units"] for row in rows) == [20.0, 20.0]
    assert {(row["bot"], row["gid"], row["uid"]) for row in rows} == {
        ("99", "123", "7"),
    }
    assert all(row["amount"] is None and row["cost_source"] == "unknown" for row in rows)
    assert all(row["credits"] is None and row["credits_source"] == "unknown" for row in rows)
    if failure_kind == "http":
        assert ordered[0]["error_type"] == "http_500"
    if failure_kind == "timeout":
        assert ordered[0]["error_type"] == "TimeoutError"
