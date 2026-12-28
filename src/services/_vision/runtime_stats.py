"""按模型和任务类型持久维护耗时、波动和样本量。"""

from datetime import datetime
from pathlib import Path
import sqlite3
import threading


STATS_DB_PATH = Path("data") / "ai_model_runtime" / "stats.db"
_stats = None
_stats_lock = threading.RLock()


class ModelRuntimeStats:
    def __init__(self, path=None):
        self.path = Path(path or STATS_DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.lock = threading.RLock()
        with self.conn:
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS model_runtime_stats (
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

    def record(self, model, task_type, elapsed, *, outcome="success", variant="", stages=None):
        elapsed = max(0.0, float(elapsed or 0))
        stages = stages or {}
        with self.lock, self.conn:
            row = self.conn.execute(
                """
                SELECT * FROM model_runtime_stats
                WHERE model=? AND task_type=? AND variant=?
                """,
                (str(model), str(task_type), str(variant or "")),
            ).fetchone()
            if row is None:
                ema = elapsed
                deviation = elapsed / 2
                samples = 0
            else:
                samples = int(row["samples"] or 0)
                ema = float(row["ema_seconds"] or elapsed)
                deviation = float(row["deviation_seconds"] or 0)
                if elapsed > 0 and outcome == "success":
                    old_ema = ema
                    ema = (1 - 0.2) * old_ema + 0.2 * elapsed
                    deviation = 0.75 * deviation + 0.25 * abs(old_ema - elapsed)
            stage_values = {
                "submit_seconds": float(stages.get("submit", 0) or 0),
                "upstream_seconds": float(stages.get("upstream", 0) or 0),
                "generation_seconds": float(stages.get("generation", 0) or 0),
                "delivery_seconds": float(stages.get("delivery", 0) or 0),
            }
            if outcome != "success" and row is not None:
                stage_values = {
                    name: float(row[name] or 0)
                    for name in (
                        "submit_seconds",
                        "upstream_seconds",
                        "generation_seconds",
                        "delivery_seconds",
                    )
                }
            self.conn.execute(
                """
                INSERT INTO model_runtime_stats (
                    model, task_type, variant, samples, successes, failures, timeouts,
                    ema_seconds, deviation_seconds, submit_seconds, upstream_seconds,
                    generation_seconds, delivery_seconds, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(model, task_type, variant) DO UPDATE SET
                    samples=excluded.samples,
                    successes=excluded.successes,
                    failures=excluded.failures,
                    timeouts=excluded.timeouts,
                    ema_seconds=excluded.ema_seconds,
                    deviation_seconds=excluded.deviation_seconds,
                    submit_seconds=excluded.submit_seconds,
                    upstream_seconds=excluded.upstream_seconds,
                    generation_seconds=excluded.generation_seconds,
                    delivery_seconds=excluded.delivery_seconds,
                    updated_at=excluded.updated_at
                """,
                (
                    str(model),
                    str(task_type),
                    str(variant or ""),
                    samples + int(outcome == "success"),
                    int(row["successes"] if row else 0) + int(outcome == "success"),
                    int(row["failures"] if row else 0) + int(outcome in {"failure", "error"}),
                    int(row["timeouts"] if row else 0) + int(outcome == "timeout"),
                    ema,
                    deviation,
                    stage_values["submit_seconds"],
                    stage_values["upstream_seconds"],
                    stage_values["generation_seconds"],
                    stage_values["delivery_seconds"],
                    datetime.now().astimezone().isoformat(),
                ),
            )

    def get(self, model, task_type, variant=""):
        with self.lock:
            row = self.conn.execute(
                """
                SELECT * FROM model_runtime_stats
                WHERE model=? AND task_type=? AND variant=?
                """,
                (str(model), str(task_type), str(variant or "")),
            ).fetchone()
        return dict(row) if row else {}

    def close(self):
        self.conn.close()


def get_runtime_stats():
    global _stats
    with _stats_lock:
        if _stats is None:
            _stats = ModelRuntimeStats()
        return _stats


def record_call(model, task_type, elapsed, *, outcome="success", variant="", stages=None):
    get_runtime_stats().record(
        model,
        task_type,
        elapsed,
        outcome=outcome,
        variant=variant,
        stages=stages,
    )


def estimate_call(model, task_type, *, cold_start, variant="", maximum=None, stats=None):
    row = (stats or get_runtime_stats()).get(model, task_type, variant)
    samples = int(row.get("samples") or 0)
    if not samples:
        return {
            "samples": 0,
            "known": False,
            "low": None,
            "high": None,
            "timeout": float(cold_start),
            "cold_start": float(cold_start),
        }
    ema = float(row.get("ema_seconds") or cold_start)
    deviation = float(row.get("deviation_seconds") or 0)
    low = max(1.0, ema - max(1.0, deviation))
    high = max(low, ema + max(1.0, 2 * deviation))
    timeout = max(30.0, ema + 4 * max(1.0, deviation), cold_start if samples < 3 else 0)
    if maximum:
        timeout = min(float(maximum), timeout)
    return {
        "samples": samples,
        "known": True,
        "low": round(low, 2),
        "high": round(high, 2),
        "timeout": round(timeout, 2),
        "cold_start": float(cold_start),
        "success_rate": round(
            float(row.get("successes") or 0) / max(1, samples),
            3,
        ),
    }


def remaining_estimate(estimate, elapsed):
    if not estimate.get("known"):
        return {"known": False, "low": None, "high": None}
    elapsed = max(0.0, float(elapsed or 0))
    low = max(0.0, float(estimate["low"]) - elapsed)
    high = max(low, float(estimate["high"]) - elapsed)
    return {"known": True, "low": round(low, 2), "high": round(high, 2)}


__all__ = [
    "ModelRuntimeStats",
    "STATS_DB_PATH",
    "estimate_call",
    "get_runtime_stats",
    "record_call",
    "remaining_estimate",
]
