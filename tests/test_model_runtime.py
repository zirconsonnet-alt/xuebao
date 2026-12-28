import asyncio
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._vision.model_catalog import classify_capabilities, classify_upstream_error
from src.services._vision.runtime_stats import ModelRuntimeStats, estimate_call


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
