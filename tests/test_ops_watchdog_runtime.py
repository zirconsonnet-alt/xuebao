import json
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]

import src.ops_watchdog as ops_watchdog


class FakeWatchdogDockerClient:
    def __init__(self, *, bot_running: bool = True):
        self.bot_running = bot_running

    def inspect_container(self, container_name: str):
        running = self.bot_running if container_name == "xuebao-bot" else True
        return {
            "Image": f"image:{container_name}",
            "RestartCount": 0,
            "Config": {"Image": f"image:{container_name}"},
            "State": {
                "Status": "running" if running else "exited",
                "Running": running,
                "StartedAt": "2026-07-31T10:00:00Z",
                "FinishedAt": "2026-07-31T10:05:00Z" if not running else "0001-01-01T00:00:00Z",
            },
        }

    def read_logs(self, container_name: str, *, tail: int = 300):
        if container_name == "xuebao-bot":
            return "2026-07-31T12:04:30Z OneBot V11 346241182 | [message.group.normal]: hello\n"
        return "07-31 20:04:30 牢雪豹 | 接收 <- 群聊 [demo] hello\n"


def _read_events(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_ops_watchdog_writes_container_alert(monkeypatch, tmp_path) -> None:
    alert_path = tmp_path / "ops-alerts.jsonl"
    monkeypatch.setenv("OPS_PANEL_ALERTS_PATH", str(alert_path))
    monkeypatch.setenv("OPS_ALERT_OWNER_QQ", "3125049051")
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)

    state = ops_watchdog.run_once(FakeWatchdogDockerClient(bot_running=False), previous_state=None)

    events = _read_events(alert_path)
    assert state == "containers:xuebao-bot"
    assert events[0]["owner_qq"] == "3125049051"
    assert events[0]["level"] == "critical"
    assert events[0]["title"] == "机器人容器异常"


def test_ops_watchdog_writes_recovery_after_alert(monkeypatch, tmp_path) -> None:
    alert_path = tmp_path / "ops-alerts.jsonl"
    monkeypatch.setenv("OPS_PANEL_ALERTS_PATH", str(alert_path))
    monkeypatch.setenv("OPS_ALERT_OWNER_QQ", "3125049051")
    monkeypatch.delenv("OPS_PANEL_ALLOWED_CONTAINERS", raising=False)

    previous_state = ops_watchdog.run_once(FakeWatchdogDockerClient(bot_running=False), previous_state=None)
    state = ops_watchdog.run_once(FakeWatchdogDockerClient(bot_running=True), previous_state=previous_state)

    events = _read_events(alert_path)
    assert state == "ready"
    assert [event["level"] for event in events] == ["critical", "info"]
    assert events[1]["title"] == "机器人状态恢复"
