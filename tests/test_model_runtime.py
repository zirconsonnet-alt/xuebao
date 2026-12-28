import asyncio
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._vision.model_catalog import classify_capabilities, classify_upstream_error
from src.services._vision.runtime_stats import (
    ModelRuntimeStats,
    estimate_call,
    image_variant,
    progress_estimate,
)


def test_model_capability_classification_uses_metadata_and_template():
    vision = classify_capabilities(
        {"id": "org/multimodal-model"},
        {
            "Name": "Multimodal",
            "ModelType": "vision_language",
            "Architectures": ["VisionConditionalGeneration"],
            "ModelInfos": {"safetensor": {"chat_template": "image_pad video_pad"}},
        },
    )
    assert "image_understanding" in vision
    assert "video_understanding" in vision

    image = classify_capabilities(
        {"id": "org/text-to-image"},
        {"ReadMeContent": "text-to-image diffusion image editing"},
    )
    assert "text_to_image" in image
    assert "image_edit" in image
    assert classify_capabilities({"id": "org/text"}, {"ReadMeContent": "纯文本模型"}) == ()


def test_error_classification_separates_quota_rate_limit_and_input():
    assert classify_upstream_error(401, "invalid api key") == "authentication"
    assert classify_upstream_error(429, "too many requests") == "rate_limit"
    assert classify_upstream_error(400, "invalid image url") == "input"
    assert classify_upstream_error(429, "account quota balance 余额不足") == "account_quota"
    assert classify_upstream_error(429, "模型今日额度已耗尽") == "model_quota"


def test_runtime_stats_cold_start_and_persistent_estimate(tmp_path):
    stats = ModelRuntimeStats(tmp_path / "stats.db")
    try:
        cold = estimate_call("demo", "image_generation", cold_start=600)
        assert cold["known"] is False
        assert cold["timeout"] == 600
        stats.record("demo", "image_generation", 20, outcome="success")
        stats.record("demo", "image_generation", 30, outcome="success")
        row = stats.get("demo", "image_generation")
        assert row["samples"] == 2
        estimate = estimate_call("demo", "image_generation", cold_start=600, stats=stats)
        assert estimate["known"] is True
        assert estimate["samples"] == 2
        assert estimate["timeout"] >= estimate["low"]
    finally:
        stats.close()


def test_runtime_stats_variants_outcomes_stages_and_delivery_persist(tmp_path):
    path = tmp_path / "stats.db"
    one = image_variant(size=(512, 512), count=1)
    batch = image_variant(size=(1024, 1024), count=2)
    stats = ModelRuntimeStats(path)
    try:
        stats.record(
            "demo",
            "image_generation",
            20,
            outcome="success",
            variant=one,
            stages={"submit": 1.5, "upstream": 2.5, "generation": 16},
        )
        stats.record(
            "demo",
            "image_generation",
            30,
            outcome="success",
            variant=batch,
            stages={"submit": 2, "upstream": 3, "generation": 25},
        )
        stats.record(
            "demo",
            "image_generation",
            0.4,
            outcome="failure",
            variant=one,
            stages={"submit": 0.4},
        )
        stats.record("demo", "image_generation", 12, outcome="timeout", variant=one)
        stats.record("demo", "image_generation", 0.2, outcome="rate_limit", variant=one)
        assert stats.record_delivery(
            "demo",
            "image_generation",
            3.25,
            variant=one,
        )
    finally:
        stats.close()

    reopened = ModelRuntimeStats(path)
    try:
        row = reopened.get("demo", "image_generation", one)
        assert row["samples"] == 1
        assert row["failures"] == 1
        assert row["timeouts"] == 1
        assert row["rate_limits"] == 1
        assert row["submit_seconds"] == 0.4
        assert row["upstream_seconds"] == 2.5
        assert row["generation_seconds"] == 16
        assert row["delivery_seconds"] == 3.25
        other = reopened.get("demo", "image_generation", batch)
        assert other["samples"] == 1
        assert other["generation_seconds"] == 25
        assert one != batch
    finally:
        reopened.close()


def test_runtime_stats_migrates_legacy_table_for_rate_limits(tmp_path):
    path = tmp_path / "legacy.db"
    connection = sqlite3.connect(path)
    connection.execute(
        """
        CREATE TABLE model_runtime_stats (
            model TEXT NOT NULL,
            task_type TEXT NOT NULL,
            variant TEXT NOT NULL DEFAULT '',
            samples INTEGER NOT NULL DEFAULT 0,
            successes INTEGER NOT NULL DEFAULT 0,
            failures INTEGER NOT NULL DEFAULT 0,
            timeouts INTEGER NOT NULL DEFAULT 0,
            ema_seconds REAL NOT NULL DEFAULT 0,
            deviation_seconds REAL NOT NULL DEFAULT 0,
            submit_seconds REAL NOT NULL DEFAULT 0,
            upstream_seconds REAL NOT NULL DEFAULT 0,
            generation_seconds REAL NOT NULL DEFAULT 0,
            delivery_seconds REAL NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY(model, task_type, variant)
        )
        """
    )
    connection.commit()
    connection.close()
    stats = ModelRuntimeStats(path)
    try:
        stats.record("demo", "image_generation", 1, outcome="rate_limit")
        assert stats.get("demo", "image_generation")["rate_limits"] == 1
    finally:
        stats.close()


def test_failure_before_first_success_does_not_seed_success_ema(tmp_path):
    stats = ModelRuntimeStats(tmp_path / "stats.db")
    variant = image_variant(size="1024x1024", count=1)
    try:
        stats.record(
            "demo",
            "image_generation",
            0.2,
            outcome="failure",
            variant=variant,
            stages={"submit": 0.2},
        )
        stats.record(
            "demo",
            "image_generation",
            20,
            outcome="success",
            variant=variant,
            stages={"submit": 1, "upstream": 2, "generation": 17},
        )
        row = stats.get("demo", "image_generation", variant)
        assert row["samples"] == 1
        assert row["failures"] == 1
        assert row["ema_seconds"] == 20
    finally:
        stats.close()


def test_unknown_image_variant_can_use_aggregate_progress_fallback(tmp_path):
    stats = ModelRuntimeStats(tmp_path / "stats.db")
    try:
        stats.record(
            "demo",
            "image_generation",
            20,
            variant=image_variant(size="512x512", count=1),
        )
        stats.record(
            "demo",
            "image_generation",
            40,
            variant=image_variant(size="1024x1024", count=1),
        )
        exact = estimate_call(
            "demo",
            "image_generation",
            cold_start=600,
            variant=image_variant(),
            stats=stats,
        )
        assert exact["known"] is False
        aggregate = estimate_call(
            "demo",
            "image_generation",
            cold_start=600,
            variant=image_variant(),
            stats=stats,
            fallback_any=True,
        )
        assert aggregate["known"] is True
        assert aggregate["samples"] == 2
        assert aggregate["low"] <= 30 <= aggregate["high"]
    finally:
        stats.close()


def test_progress_estimate_explains_insufficient_samples_and_overrun(tmp_path):
    stats = ModelRuntimeStats(tmp_path / "stats.db")
    try:
        cold = estimate_call(
            "demo",
            "image_generation",
            cold_start=600,
            variant=image_variant(size="1024x1024", count=1),
            stats=stats,
        )
        cold_progress = progress_estimate(cold, 45)
        assert cold_progress["status"] == "insufficient_samples"
        assert cold_progress["remaining"] is None
        assert cold_progress["remaining_unknown"] is True
        assert "样本不足" in cold_progress["note"]

        stats.record(
            "demo",
            "image_generation",
            20,
            variant=image_variant(size="1024x1024", count=1),
        )
        limited = estimate_call(
            "demo",
            "image_generation",
            cold_start=600,
            variant=image_variant(size="1024x1024", count=1),
            stats=stats,
        )
        limited_progress = progress_estimate(limited, 5)
        assert limited_progress["status"] == "limited_samples"
        assert limited_progress["reliable"] is False
        assert limited_progress["remaining"]["high"] > 0

        overrun = progress_estimate(limited, 100)
        assert overrun["status"] == "over_expected"
        assert overrun["over_expected"] is True
        assert overrun["remaining"] is None
        assert "超过历史预计" in overrun["note"]
    finally:
        stats.close()
