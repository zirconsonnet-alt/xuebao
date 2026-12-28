import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import src.ops_panel as ops_panel


@pytest.fixture(autouse=True)
def reset_ops_panel_state(tmp_path: Path, monkeypatch):
    ops_panel._restart_cooldowns.clear()
    monkeypatch.setenv("OPS_PANEL_AUDIT_PATH", str(tmp_path / "ops-audit.jsonl"))
    monkeypatch.setenv("OPS_PANEL_ALERTS_PATH", str(tmp_path / "ops-alerts.jsonl"))
    monkeypatch.setenv("OPS_PANEL_AI_CONFIG_DIR", str(tmp_path / "ai-config"))


class FakeDockerClient:
    def __init__(self):
        self.restarts: list[str] = []
        self.logs_by_container = {
            "xuebao-bot": (
                "2026-07-31T12:03:51Z Application startup complete\n"
                "2026-07-31T12:04:17Z OneBot V11 | Bot 346241182 connected\n"
                "2026-07-31T12:04:30Z OneBot V11 346241182 | [message.group.normal]: hello\n"
                "2026-07-31T12:05:00Z warning line\n"
                "2026-07-31T12:05:10Z error broken line\n"
            ),
            "napcat": (
                "NapCat WebUI: http://127.0.0.1:6099/webui?token=secret\n"
                "二维码: https://txz.qq.com/p?k=login-ticket\n"
                "07-31 20:04:30 牢雪豹 | 接收 <- 群聊 [demo] hello\n"
            ),
        }

    def inspect_container(self, container_name: str):
        return {
            "Image": f"image:{container_name}",
            "RestartCount": 2,
            "Config": {"Image": f"image:{container_name}"},
            "State": {
                "Status": "running",
                "Running": True,
                "StartedAt": "2026-07-31T10:00:00Z",
                "FinishedAt": "0001-01-01T00:00:00Z",
            },
        }

    def read_logs(self, container_name: str, *, tail: int = 300):
        return self.logs_by_container[container_name]

    def restart_container(self, container_name: str, *, timeout_seconds: int = 10):
        self.restarts.append(container_name)


def test_decode_docker_log_stream_frames() -> None:
    first = b"hello\n"
    second = b"error\n"
    body = (
        b"\x01\x00\x00\x00" + len(first).to_bytes(4, "big") + first
        + b"\x02\x00\x00\x00" + len(second).to_bytes(4, "big") + second
    )

    assert ops_panel._decode_docker_log_bytes(body) == b"hello\nerror\n"


def test_extract_latest_napcat_login_url_ignores_webui_url() -> None:
    logs = (
        "\x1b[32mWebUI http://127.0.0.1:6099/webui?token=secret\x1b[0m\n"
        "old qr https://txz.qq.com/p?k=old\n"
        "new qr https://txz.qq.com/p?k=new\n"
    )

    assert ops_panel.extract_latest_napcat_login_url(logs) == "https://txz.qq.com/p?k=new"
    assert ops_panel.extract_latest_napcat_webui_url(logs) == "http://127.0.0.1:6099/webui?token=secret"


def test_ops_panel_status_and_restart_require_allowed_container_and_confirm(monkeypatch) -> None:
    fake_client = FakeDockerClient()
    monkeypatch.setattr(ops_panel, "_docker_client", fake_client)
    monkeypatch.delenv("OPS_PANEL_TOKEN", raising=False)
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)

    client = TestClient(ops_panel.app)

    status = client.get("/api/status")
    assert status.status_code == 200
    containers = status.json()["containers"]
    assert [item["name"] for item in containers] == ["xuebao-bot", "napcat"]
    assert all(item["running"] for item in containers)
    assert status.json()["runtime"]["ready"] is True

    blocked = client.post(
        "/api/restart",
        json={"container": "postgres", "confirm": "restart postgres"},
    )
    assert blocked.status_code == 403

    wrong_confirm = client.post(
        "/api/restart",
        json={"container": "napcat", "confirm": "restart"},
    )
    assert wrong_confirm.status_code == 400

    restarted = client.post(
        "/api/restart",
        json={"container": "napcat", "confirm": "restart napcat"},
    )
    assert restarted.status_code == 200
    assert fake_client.restarts == ["napcat"]

    cooldown = client.post(
        "/api/restart",
        json={"container": "napcat", "confirm": "restart napcat"},
    )
    assert cooldown.status_code == 429

    audit = client.get("/api/audit")
    assert audit.status_code == 200
    events = audit.json()["events"]
    assert [event["result"] for event in events] == ["denied", "denied", "success", "denied"]
    assert events[2]["action"] == "restart_container"
    assert events[2]["target"] == "napcat"


def test_ops_panel_healthcheck_returns_runtime_markers(monkeypatch) -> None:
    fake_client = FakeDockerClient()
    monkeypatch.setattr(ops_panel, "_docker_client", fake_client)
    monkeypatch.delenv("OPS_PANEL_TOKEN", raising=False)
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)

    client = TestClient(ops_panel.app)
    response = client.get("/api/healthcheck")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ready"] is True
    assert payload["bot"]["application_ready"] is True
    assert payload["bot"]["websocket_connected"] is True
    assert payload["napcat"]["active"] is True


def test_ops_panel_healthcheck_accepts_recent_message_when_startup_log_has_rotated(monkeypatch) -> None:
    fake_client = FakeDockerClient()
    fake_client.logs_by_container["xuebao-bot"] = (
        "2026-07-31T12:04:30Z OneBot V11 346241182 | [message.group.normal]: hello\n"
    )
    monkeypatch.setattr(ops_panel, "_docker_client", fake_client)
    monkeypatch.delenv("OPS_PANEL_TOKEN", raising=False)
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)

    client = TestClient(ops_panel.app)
    response = client.get("/api/healthcheck")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ready"] is True
    assert payload["bot"]["application_ready"] is True
    assert payload["bot"]["websocket_connected"] is True
    assert payload["bot"]["last_startup"]["index"] == -1
    assert payload["bot"]["last_message"]["index"] == 0


def test_ops_panel_healthcheck_accepts_bot_connect_after_napcat_startup_error(monkeypatch) -> None:
    fake_client = FakeDockerClient()
    fake_client.logs_by_container["xuebao-bot"] = (
        "2026-07-31T13:31:26.049436732Z Application startup complete\n"
        "2026-07-31T13:31:52.078348737Z OneBot V11 | Bot 346241182 connected\n"
    )
    fake_client.logs_by_container["napcat"] = (
        "2026-07-31T13:19:48.718813327Z 牢雪豹 | 接收 <- 群聊 [demo] hello\n"
        "2026-07-31T13:31:22.070188675Z 牢雪豹 | [OneBot] [WebSocket Client] 反向WebSocket 连接错误\n"
    )
    monkeypatch.setattr(ops_panel, "_docker_client", fake_client)
    monkeypatch.delenv("OPS_PANEL_TOKEN", raising=False)
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)

    client = TestClient(ops_panel.app)
    response = client.get("/api/healthcheck")

    assert response.status_code == 200
    payload = response.json()
    assert payload["ready"] is True
    assert payload["bot"]["websocket_connected"] is True


def test_ops_panel_alerts_returns_latest_events(monkeypatch) -> None:
    fake_client = FakeDockerClient()
    monkeypatch.setattr(ops_panel, "_docker_client", fake_client)
    monkeypatch.delenv("OPS_PANEL_TOKEN", raising=False)
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)
    ops_panel._append_alert_event(
        {
            "time": "2026-07-31T13:00:00Z",
            "source": "ops-watchdog",
            "owner_qq": "3125049051",
            "level": "critical",
            "title": "机器人容器异常",
            "message": "机器人 exited",
        }
    )

    client = TestClient(ops_panel.app)
    response = client.get("/api/alerts?limit=20")

    assert response.status_code == 200
    events = response.json()["events"]
    assert len(events) == 1
    assert events[0]["owner_qq"] == "3125049051"
    assert events[0]["title"] == "机器人容器异常"


def test_ops_panel_models_reports_upstream_status_without_secrets(monkeypatch, tmp_path: Path) -> None:
    config_dir = tmp_path / "ai-config"
    config_dir.mkdir()
    (config_dir / "ai_model_chains.json").write_text(
        json.dumps(
            {
                "llm_models": ["deepseek-chat", "bad-model"],
                "vision_models": ["moonshotai/Kimi-K2.5"],
                "image_generation_models": ["Tongyi-MAI/Z-Image-Turbo"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (config_dir / "ai_support_secrets.json").write_text(
        json.dumps(
            {
                "deepseek_api_key": "deepseek-secret",
                "deepseek_base_url": "https://api.deepseek.com",
                "modelscope_api_key": "modelscope-secret",
                "modelscope_base_url": "https://api-inference.modelscope.cn/v1",
                "api_key": "",
                "base_url": "",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (config_dir / "ai_support.json").write_text(
        json.dumps({"official_llm_fallback_model": "deepseek-chat"}, ensure_ascii=False),
        encoding="utf-8",
    )
    fake_client = FakeDockerClient()
    fake_client.logs_by_container["xuebao-bot"] += "2026-07-31T13:00:00Z [API] 模型 bad-model 鉴权失败\n"
    monkeypatch.setattr(ops_panel, "_docker_client", fake_client)
    monkeypatch.setenv("OPS_PANEL_AI_CONFIG_DIR", str(config_dir))
    monkeypatch.delenv("OPS_PANEL_TOKEN", raising=False)
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)

    client = TestClient(ops_panel.app)
    response = client.get("/api/models")

    assert response.status_code == 200
    payload = response.json()
    serialized = json.dumps(payload, ensure_ascii=False)
    assert "deepseek-secret" not in serialized
    assert "modelscope-secret" not in serialized
    assert payload["fallback"]["configured"] is True
    llm_models = payload["categories"][0]["models"]
    assert llm_models[0]["model"] == "deepseek-chat"
    assert llm_models[0]["status"] == "ok"
    assert len(llm_models) == 1
    # 视觉/画图只展示自动目录；目录为空时不再回退旧的 ai_model_chains 手工列表。
    assert payload["categories"][1]["models"] == []
    assert payload["categories"][2]["models"] == []


def test_ops_panel_logs_can_filter_by_level_and_query(monkeypatch) -> None:
    fake_client = FakeDockerClient()
    monkeypatch.setattr(ops_panel, "_docker_client", fake_client)
    monkeypatch.delenv("OPS_PANEL_TOKEN", raising=False)
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)

    client = TestClient(ops_panel.app)
    response = client.get("/api/logs?container=xuebao-bot&tail=100&level=error&query=broken")

    assert response.status_code == 200
    logs = response.json()["logs"]
    assert "error broken line" in logs
    assert "warning line" not in logs


def test_ops_panel_token_protects_api(monkeypatch) -> None:
    fake_client = FakeDockerClient()
    monkeypatch.setattr(ops_panel, "_docker_client", fake_client)
    monkeypatch.setenv("OPS_PANEL_TOKEN", "secret-token")
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)

    client = TestClient(ops_panel.app)

    assert client.get("/api/status").status_code == 401
    authorized = client.get("/api/status", headers={"Authorization": "Bearer secret-token"})
    assert authorized.status_code == 200


def test_ops_panel_napcat_login_returns_qrcode(monkeypatch) -> None:
    fake_client = FakeDockerClient()
    monkeypatch.setattr(ops_panel, "_docker_client", fake_client)
    monkeypatch.delenv("OPS_PANEL_TOKEN", raising=False)
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)

    client = TestClient(ops_panel.app)
    response = client.post("/api/napcat/login", json={"confirm": "restart napcat"})

    assert response.status_code == 200
    payload = response.json()
    assert fake_client.restarts == ["napcat"]
    assert payload["login_url"] == "https://txz.qq.com/p?k=login-ticket"
    assert payload["login_qrcode_png_base64"]
