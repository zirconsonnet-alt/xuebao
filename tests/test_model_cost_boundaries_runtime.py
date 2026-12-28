from datetime import datetime, timedelta
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.support.model_cost import (
    BudgetExceeded,
    CostLedger,
    UNIT,
    flash_cost,
    price_factor,
    unknown_model_reserve,
    usage_fields,
)
from src.support.timezone import BOT_TIMEZONE


WEEKEND = datetime(2026, 12, 26, 12, tzinfo=BOT_TIMEZONE)


def _budget_env_names():
    return (
        "UID",
        "GID",
        "BOT",
        "MONTH",
        "DIRECT",
        "CHAT",
        "SIMPLE",
        "IMAGE",
        "MULTI",
        "COMPLEX",
        "HISTORY",
        "INTERJECT",
        "MEME",
        "GAME",
        "POKE",
        "IMAGE_UNDERSTANDING",
        "VIDEO_UNDERSTANDING",
        "MEMORY",
        "TASK_MEME",
        "TASK_MEMORY",
    )


def _clear_cost_env(monkeypatch):
    monkeypatch.delenv("XUEBAO_BUDGET_ENFORCE", raising=False)
    monkeypatch.delenv("XUEBAO_UNKNOWN_MODEL_RESERVE_PER_MILLION", raising=False)
    for name in _budget_env_names():
        monkeypatch.delenv("XUEBAO_BUDGET_" + name, raising=False)


def _run(*, bot_id=99, group_id=123, user_id=7, flow="simple", task_id="task:cost-boundary"):
    state = SimpleNamespace(self_id=bot_id, group_id=group_id)
    return SimpleNamespace(
        state=state,
        bot_id=str(bot_id),
        group_id=str(group_id),
        user_id=str(user_id),
        flow=flow,
        task_id=task_id,
        budget_flags={},
        budget_level=0,
        balance_tier=0,
    )


def _reserve_flash(ledger, run, when, prompt, output=0, metrics=None):
    return ledger.reserve(
        run,
        "deepseek-flash",
        run.flow,
        (prompt, output),
        when=when,
        metrics=metrics,
    )


def _usage(prompt, output=0, hits=0):
    return SimpleNamespace(
        prompt_tokens=prompt,
        completion_tokens=output,
        prompt_cache_hit_tokens=hits,
    )


@pytest.mark.parametrize(
    ("usage", "expected"),
    (
        (_usage(1000, 20, 0), (1000, 20, 0)),
        (_usage(1000, 20, 1000), (1000, 20, 1000)),
        (_usage(1000, 20, 400), (1000, 20, 400)),
        (
            SimpleNamespace(
                prompt_tokens=1000,
                completion_tokens=20,
                prompt_cache_hit_tokens=None,
                prompt_tokens_details=SimpleNamespace(cached_tokens=250),
            ),
            (1000, 20, 250),
        ),
        (
            SimpleNamespace(
                prompt_tokens=1000,
                completion_tokens=20,
                prompt_cache_hit_tokens=300,
                prompt_cache_miss_tokens=700,
            ),
            (1000, 20, 300),
        ),
        (
            SimpleNamespace(
                prompt_tokens=1000,
                completion_tokens=20,
            ),
            (1000, 20, None),
        ),
        (_usage(1000, 20, -1), (1000, 20, None)),
        (_usage(1000, 20, 1001), (1000, 20, None)),
        (
            SimpleNamespace(
                prompt_tokens=1000,
                completion_tokens=20,
                prompt_cache_hit_tokens=300,
                prompt_cache_miss_tokens=699,
            ),
            (1000, 20, None),
        ),
        (SimpleNamespace(completion_tokens=20), (None, None, None)),
        (SimpleNamespace(prompt_tokens=1000), (None, None, None)),
        (_usage(-1, 20, 0), (None, None, None)),
        (_usage(1000, -1, 0), (None, None, None)),
    ),
    ids=(
        "miss",
        "full-hit",
        "partial-hit",
        "details-fallback",
        "consistent-miss",
        "missing-hit-remains-unknown",
        "negative-hit",
        "hit-over-prompt",
        "inconsistent-miss",
        "missing-prompt",
        "missing-output",
        "negative-prompt",
        "negative-output",
    ),
)
def test_usage_fields_cache_usage_matrix(usage, expected):
    assert usage_fields(usage) == expected


def test_detail_cleanup_keeps_90_day_boundary_and_archives_91_days(tmp_path, monkeypatch):
    _clear_cost_env(monkeypatch)
    ledger = CostLedger(tmp_path)
    now = datetime(2026, 4, 10, 12, tzinfo=BOT_TIMEZONE)
    old_91 = now - timedelta(days=91)
    old_90 = now - timedelta(days=90)

    attempts = {}
    amounts = {}
    for label, when, prompt in (("d91", old_91, 1000), ("d90", old_90, 900)):
        run = _run(task_id="task:retention:" + label)
        attempt = _reserve_flash(ledger, run, when, prompt, 100)
        ledger.settle(attempt, _usage(prompt, 100, 0))
        attempts[label] = attempt
        amounts[label] = flash_cost(prompt, 100, 0, price_factor(when))

    ledger.report(now)

    with ledger.connection() as db:
        remaining = db.execute("SELECT id,day FROM attempts ORDER BY day").fetchall()
        metric_ids = {row["id"] for row in db.execute("SELECT id FROM request_metrics")}
        archived = db.execute(
            "SELECT attempts,amount,unknown FROM monthly "
            "WHERE month=? AND model='deepseek-flash' AND flow='simple'",
            (old_91.strftime("%Y-%m"),),
        ).fetchone()

    assert [(row["id"], row["day"]) for row in remaining] == [
        (attempts["d90"], old_90.date().isoformat())
    ]
    assert metric_ids == {attempts["d90"]}
    assert tuple(archived) == (1, amounts["d91"], 0)


def test_monthly_aggregation_spans_months_and_years_and_purges_old_summaries(tmp_path, monkeypatch):
    _clear_cost_env(monkeypatch)
    monkeypatch.setenv("XUEBAO_UNKNOWN_MODEL_RESERVE_PER_MILLION", "10")
    ledger = CostLedger(tmp_path)
    now = datetime(2027, 4, 10, 12, tzinfo=BOT_TIMEZONE)
    december = datetime(2026, 12, 31, 12, tzinfo=BOT_TIMEZONE)
    january = datetime(2027, 1, 5, 12, tzinfo=BOT_TIMEZONE)
    retained_day = now - timedelta(days=89)

    dec_known = _reserve_flash(ledger, _run(task_id="task:dec-known"), december, 1000)
    ledger.settle(dec_known, _usage(1000, 0, 0))
    dec_known_amount = flash_cost(1000, 0, 0, price_factor(december))

    dec_unknown_run = _run(task_id="task:dec-unknown")
    dec_unknown = ledger.reserve(
        dec_unknown_run, "external/model", "simple", (1000, 0), when=december
    )
    ledger.settle(dec_unknown, _usage(1000, 0, 0))

    jan_known = _reserve_flash(ledger, _run(task_id="task:jan-known"), january, 2000)
    ledger.settle(jan_known, _usage(2000, 0, 0))
    jan_known_amount = flash_cost(2000, 0, 0, price_factor(january))

    jan_unknown_run = _run(task_id="task:jan-unknown")
    jan_unknown = ledger.reserve(
        jan_unknown_run, "external/model", "simple", (1000, 0), when=january
    )
    ledger.settle(jan_unknown, _usage(1000, 0, 0))

    retained_run = _run(task_id="task:retained")
    _reserve_flash(ledger, retained_run, retained_day, 300)

    with ledger.connection() as db:
        db.execute(
            "INSERT INTO monthly(month,bot,model,flow,attempts,amount,unknown) VALUES(?,?,?,?,?,?,?)",
            ("2026-12", "99", "deepseek-flash", "simple", 2, 500000, 1),
        )
        for month in ("2025-12", "2026-04", "2026-05"):
            db.execute(
                "INSERT INTO monthly(month,bot,model,flow,attempts,amount,unknown) VALUES(?,?,?,?,?,?,?)",
                (month, "99", "legacy", "simple", 1, 100, 0),
            )

    ledger.report(now)

    with ledger.connection() as db:
        attempt_days = {row["day"] for row in db.execute("SELECT day FROM attempts")}
        monthly = {
            (row["month"], row["model"]): (row["attempts"], row["amount"], row["unknown"])
            for row in db.execute("SELECT month,model,attempts,amount,unknown FROM monthly")
        }

    assert retained_day.date().isoformat() in attempt_days
    assert december.date().isoformat() not in attempt_days
    assert january.date().isoformat() not in attempt_days
    assert monthly[("2026-12", "deepseek-flash")] == (3, 500000 + dec_known_amount, 1)
    assert monthly[("2026-12", "external/model")] == (1, 0, 1)
    assert monthly[("2027-01", "deepseek-flash")] == (1, jan_known_amount, 0)
    assert monthly[("2027-01", "external/model")] == (1, 0, 1)
    assert ("2025-12", "legacy") not in monthly
    assert ("2026-04", "legacy") not in monthly
    assert ("2026-05", "legacy") in monthly


@pytest.mark.parametrize(
    ("scope", "env_name"),
    (
        ("task", "SIMPLE"),
        ("uid", "UID"),
        ("gid", "GID"),
        ("bot", "BOT"),
        ("month", "MONTH"),
    ),
)
def test_budget_tier_boundaries_for_each_scope(tmp_path, monkeypatch, scope, env_name):
    _clear_cost_env(monkeypatch)
    monkeypatch.setenv("XUEBAO_BUDGET_ENFORCE", "1")
    monkeypatch.setenv("XUEBAO_BUDGET_" + env_name, "0.001")
    ledger = CostLedger(tmp_path)

    for prompt, expected in ((699, 0), (1, 70), (199, 70), (1, 90), (99, 90), (1, 100)):
        run = _run(task_id="task:threshold:" + scope)
        _reserve_flash(ledger, run, WEEKEND, prompt)
        assert run.budget_flags.get(scope, 0) == expected
        assert run.budget_level == expected

    blocked = _run(task_id="task:threshold:" + scope)
    with pytest.raises(BudgetExceeded):
        _reserve_flash(ledger, blocked, WEEKEND, 1)


def test_simulation_records_exact_100_as_allowed_and_over_limit_as_blocked(tmp_path, monkeypatch):
    _clear_cost_env(monkeypatch)
    monkeypatch.setenv("XUEBAO_BUDGET_UID", "0.001")
    ledger = CostLedger(tmp_path)

    for prompt in (700, 200, 100):
        run = _run(task_id="task:simulation-100")
        _reserve_flash(ledger, run, WEEKEND, prompt)
        assert run.budget_level == 0

    over = _run(task_id="task:simulation-over")
    _reserve_flash(ledger, over, WEEKEND, 1)

    simulation = ledger.report(WEEKEND)["simulation"]
    assert simulation["totals"]["blocked_calls"] == 1
    assert simulation["totals"]["affected_calls"] == 4
    assert simulation["totals"]["estimate_saved_cny"] == pytest.approx(100 / UNIT)


@pytest.mark.parametrize("flow", ("meme", "interject", "memory"))
def test_optional_flows_stop_at_exact_90_percent_when_enforced(tmp_path, monkeypatch, flow):
    _clear_cost_env(monkeypatch)
    monkeypatch.setenv("XUEBAO_BUDGET_ENFORCE", "1")
    monkeypatch.setenv("XUEBAO_BUDGET_UID", "0.001")
    ledger = CostLedger(tmp_path)

    below = _run(flow=flow, task_id="task:optional-90:" + flow)
    _reserve_flash(ledger, below, WEEKEND, 899)
    assert below.budget_flags.get("uid", 0) == 70

    exact = _run(flow=flow, task_id="task:optional-90:" + flow)
    with pytest.raises(BudgetExceeded):
        _reserve_flash(ledger, exact, WEEKEND, 1)


@pytest.mark.parametrize(
    ("balance", "expected_tier"),
    ((10.01, 0), (10.0, 10), (5.01, 10), (5.0, 5), (1.01, 5), (1.0, 1)),
)
def test_balance_tier_boundaries(tmp_path, monkeypatch, balance, expected_tier):
    _clear_cost_env(monkeypatch)
    ledger = CostLedger(tmp_path)
    ledger.save_balance(balance, True)
    metrics = {"thinking": "enabled"}
    run = _run(task_id="task:balance-tier")

    _reserve_flash(ledger, run, None, 1, metrics=metrics)

    assert run.balance_tier == expected_tier
    assert metrics["thinking"] == ("disabled" if expected_tier == 1 else "enabled")


@pytest.mark.parametrize(("balance", "blocked"), ((1.01, False), (1.0, True)))
def test_optional_flow_balance_boundary_at_one_yuan(tmp_path, monkeypatch, balance, blocked):
    _clear_cost_env(monkeypatch)
    ledger = CostLedger(tmp_path)
    ledger.save_balance(balance, True)
    run = _run(flow="meme", task_id="task:balance-optional")

    if blocked:
        with pytest.raises(BudgetExceeded):
            _reserve_flash(ledger, run, None, 1)
    else:
        assert _reserve_flash(ledger, run, None, 1)


def test_balance_unavailable_and_insufficient_block_known_model(tmp_path, monkeypatch):
    _clear_cost_env(monkeypatch)

    unavailable = CostLedger(tmp_path / "unavailable")
    unavailable.save_balance(10, False)
    with pytest.raises(BudgetExceeded):
        _reserve_flash(unavailable, _run(task_id="task:unavailable"), None, 1)

    insufficient = CostLedger(tmp_path / "insufficient")
    insufficient.save_balance(1.0, True)
    with pytest.raises(BudgetExceeded):
        _reserve_flash(insufficient, _run(task_id="task:insufficient"), None, 1_000_001)


def test_unknown_reserve_and_known_amount_stay_separate_in_reports_and_monthly(tmp_path, monkeypatch):
    _clear_cost_env(monkeypatch)
    monkeypatch.setenv("XUEBAO_UNKNOWN_MODEL_RESERVE_PER_MILLION", "10")
    ledger = CostLedger(tmp_path)
    when = WEEKEND

    unknown_run = _run(task_id="task:known-unknown")
    unknown = ledger.reserve(unknown_run, "external/model", "simple", (1000, 0), when=when)
    expected_reserve = unknown_model_reserve(1000, 0, price_factor(when))
    ledger.settle(unknown, _usage(1000, 0, 0))

    known_run = _run(task_id="task:known-flash")
    known = _reserve_flash(ledger, known_run, when, 1000, 100)
    expected_known = flash_cost(1000, 100, 0, price_factor(when))
    ledger.settle(known, _usage(1000, 100, 0))

    with ledger.connection() as db:
        rows = {
            row["model"]: row
            for row in db.execute("SELECT * FROM attempts WHERE id IN (?,?)", (unknown, known))
        }

    assert rows["external/model"]["amount"] is None
    assert rows["external/model"]["reserve"] == expected_reserve
    assert rows["external/model"]["source"] == "unknown"
    assert rows["external/model"]["tariff"] is None
    assert rows["deepseek-flash"]["amount"] == expected_known
    assert rows["deepseek-flash"]["source"] == "calculated"
    assert rows["deepseek-flash"]["tariff"] is not None

    report = ledger.report(when)
    details = {row["model"]: row for row in report["details"]}
    assert details["deepseek-flash"]["cny"] == pytest.approx(expected_known / UNIT)
    assert details["deepseek-flash"]["unknown"] == 0
    assert details["deepseek-flash"]["pending"] == 0
    assert details["external/model"]["cny"] == 0
    assert details["external/model"]["unknown"] == 1
    assert details["external/model"]["pending"] == pytest.approx(expected_reserve / UNIT)
    assert report["today"] == pytest.approx(expected_known / UNIT)
    assert report["quality"]["today"]["amount"] == pytest.approx(expected_known / UNIT)
    assert report["quality"]["today"]["unknown"] == 1
    assert report["simulation"]["totals"]["unknown_calls"] == 1
    assert report["simulation"]["totals"]["cost_cny"] == pytest.approx(
        (expected_known + expected_reserve) / UNIT
    )

    ledger.report(when + timedelta(days=91))
    with ledger.connection() as db:
        monthly = {
            row["model"]: (row["amount"], row["unknown"])
            for row in db.execute(
                "SELECT model,amount,unknown FROM monthly WHERE month=? AND bot=?",
                (when.strftime("%Y-%m"), "99"),
            )
        }
    assert monthly["deepseek-flash"] == (expected_known, 0)
    assert monthly["external/model"] == (0, 1)
