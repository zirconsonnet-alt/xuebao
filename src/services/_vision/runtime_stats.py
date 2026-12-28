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
                    rate_limits INTEGER NOT NULL DEFAULT 0,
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
            columns = {
                row["name"]
                for row in self.conn.execute("PRAGMA table_info(model_runtime_stats)")
            }
            if "rate_limits" not in columns:
                self.conn.execute(
                    "ALTER TABLE model_runtime_stats "
                    "ADD COLUMN rate_limits INTEGER NOT NULL DEFAULT 0"
                )

    def record(self, model, task_type, elapsed, *, outcome="success", variant="", stages=None):
        elapsed = max(0.0, float(elapsed or 0))
        stages = stages or {}
        stage_columns = {
            "submit": "submit_seconds",
            "upstream": "upstream_seconds",
            "generation": "generation_seconds",
            "delivery": "delivery_seconds",
        }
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
                    if samples == 0:
                        ema = elapsed
                        deviation = elapsed / 2
                    else:
                        old_ema = ema
                        ema = (1 - 0.2) * old_ema + 0.2 * elapsed
                        deviation = 0.75 * deviation + 0.25 * abs(old_ema - elapsed)
            stage_values = {
                column: float(row[column] or 0) if row is not None else 0.0
                for column in stage_columns.values()
            }
            for key, column in stage_columns.items():
                if key in stages:
                    stage_values[column] = max(0.0, float(stages.get(key) or 0))
            self.conn.execute(
                """
                INSERT INTO model_runtime_stats (
                    model, task_type, variant, samples, successes, failures, timeouts, rate_limits,
                    ema_seconds, deviation_seconds, submit_seconds, upstream_seconds,
                    generation_seconds, delivery_seconds, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(model, task_type, variant) DO UPDATE SET
                    samples=excluded.samples,
                    successes=excluded.successes,
                    failures=excluded.failures,
                    timeouts=excluded.timeouts,
                    rate_limits=excluded.rate_limits,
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
                    int(row["rate_limits"] if row else 0) + int(outcome == "rate_limit"),
                    ema,
                    deviation,
                    stage_values["submit_seconds"],
                    stage_values["upstream_seconds"],
                    stage_values["generation_seconds"],
                    stage_values["delivery_seconds"],
                    datetime.now().astimezone().isoformat(),
                ),
            )

    def record_delivery(self, model, task_type, elapsed, *, variant="", outcome="success"):
        elapsed = max(0.0, float(elapsed or 0))
        with self.lock, self.conn:
            row = self.conn.execute(
                """
                SELECT * FROM model_runtime_stats
                WHERE model=? AND task_type=? AND variant=?
                """,
                (str(model), str(task_type), str(variant or "")),
            ).fetchone()
            if row is None:
                return False
            self.conn.execute(
                """
                UPDATE model_runtime_stats
                SET failures=?, delivery_seconds=?, updated_at=?
                WHERE model=? AND task_type=? AND variant=?
                """,
                (
                    int(row["failures"] or 0) + int(outcome in {"failure", "error"}),
                    elapsed,
                    datetime.now().astimezone().isoformat(),
                    str(model),
                    str(task_type),
                    str(variant or ""),
                ),
            )
            return True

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

    def aggregate(self, model, task_type):
        with self.lock:
            rows = [
                dict(row)
                for row in self.conn.execute(
                    """
                    SELECT * FROM model_runtime_stats
                    WHERE model=? AND task_type=? AND samples > 0
                    """,
                    (str(model), str(task_type)),
                )
            ]
        samples = sum(int(row.get("samples") or 0) for row in rows)
        if not samples:
            return {}
        ema = sum(
            float(row.get("ema_seconds") or 0) * int(row.get("samples") or 0)
            for row in rows
        ) / samples
        return {
            "samples": samples,
            "successes": sum(int(row.get("successes") or 0) for row in rows),
            "failures": sum(int(row.get("failures") or 0) for row in rows),
            "timeouts": sum(int(row.get("timeouts") or 0) for row in rows),
            "rate_limits": sum(int(row.get("rate_limits") or 0) for row in rows),
            "ema_seconds": ema,
            "deviation_seconds": max(
                float(row.get("deviation_seconds") or 0) for row in rows
            ),
        }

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


def record_delivery(model, task_type, elapsed, *, variant="", outcome="success"):
    return get_runtime_stats().record_delivery(
        model,
        task_type,
        elapsed,
        variant=variant,
        outcome=outcome,
    )


def image_variant(*, size=None, count=1):
    if isinstance(size, (list, tuple)) and len(size) == 2:
        size_value = f"{int(size[0])}x{int(size[1])}"
    else:
        size_value = str(size or "").strip().lower()
        size_value = (
            size_value.replace("×", "x")
            .replace("*", "x")
            .replace(" ", "")
        )
    size_value = size_value or "unknown"
    try:
        count_value = max(1, int(count or 1))
    except (TypeError, ValueError):
        count_value = 1
    return f"size={size_value};count={count_value}"


def estimate_call(
    model,
    task_type,
    *,
    cold_start,
    variant="",
    maximum=None,
    stats=None,
    fallback_any=False,
):
    store = stats or get_runtime_stats()
    row = store.get(model, task_type, variant)
    if not int(row.get("samples") or 0) and fallback_any:
        row = store.aggregate(model, task_type)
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


def progress_estimate(estimate, elapsed):
    samples = int(estimate.get("samples") or 0)
    known = bool(estimate.get("known")) and samples > 0
    elapsed = max(0.0, float(elapsed or 0))
    result = {
        "samples": samples,
        "known": known,
        "reliable": samples >= 3,
        "status": "insufficient_samples",
        "elapsed_seconds": round(elapsed, 2),
        "remaining": None,
        "over_expected": False,
        "remaining_unknown": True,
        "note": "历史样本不足，暂无法可靠估计完成时间。",
    }
    if not known:
        return result
    high_total = float(estimate.get("high") or 0)
    if elapsed > high_total:
        result.update(
            status="over_expected",
            over_expected=True,
            note="已超过历史预计区间，本次可能更慢，剩余时间暂不确定。",
        )
        return result
    low = max(0.0, float(estimate.get("low") or 0) - elapsed)
    high = max(low, float(estimate.get("high") or 0) - elapsed)
    if samples < 3:
        result.update(
            status="limited_samples",
            remaining={"low": round(low, 2), "high": round(high, 2)},
            remaining_unknown=False,
            note="已有少量样本，时间区间仅供参考。",
        )
        return result
    result.update(
        status="on_track",
        remaining={"low": round(low, 2), "high": round(high, 2)},
        remaining_unknown=False,
        note="",
    )
    return result


__all__ = [
    "ModelRuntimeStats",
    "STATS_DB_PATH",
    "estimate_call",
    "get_runtime_stats",
    "image_variant",
    "progress_estimate",
    "record_call",
    "record_delivery",
    "remaining_estimate",
]
