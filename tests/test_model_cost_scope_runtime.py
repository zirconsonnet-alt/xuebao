import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai.model_requests import (
    ModelRun,
    detached_model_run,
    task_scope,
)
from src.support.model_cost import BudgetExceeded, CostLedger, UNIT, unknown_model_reserve
from src.support.timezone import BOT_TIMEZONE


def test_unknown_non_flash_model_is_reserved_but_actual_amount_stays_unknown(tmp_path, monkeypatch):
    monkeypatch.delenv("XUEBAO_BUDGET_ENFORCE", raising=False)
    ledger = CostLedger(tmp_path)
    state = SimpleNamespace(self_id=99, group_id=123)
    run = ModelRun(state, "normal")
    run.user_id = 7
    run.ledger = ledger
    weekend = datetime(2026, 12, 26, 12, 0, tzinfo=BOT_TIMEZONE)
    attempt = ledger.reserve(
        run,
        "vendor/custom-model",
        "simple",
        (2000, 500),
        when=weekend,
    )
    expected_reserve = unknown_model_reserve(2000, 500, 1)
    with ledger.connection() as db:
        row = db.execute("SELECT * FROM attempts WHERE id=?", (attempt,)).fetchone()
    assert row["bot"] == "99" and row["gid"] == "123" and row["uid"] == "7"
    assert row["model"] == "vendor/custom-model" and row["flow"] == "simple"
    assert row["amount"] is None
    assert row["reserve"] == expected_reserve > 0
    assert row["tariff"] is None

    ledger.settle(
        attempt,
        SimpleNamespace(prompt_tokens=2000, completion_tokens=500, prompt_cache_hit_tokens=0),
        provider_id="provider-request",
    )
    with ledger.connection() as db:
        settled = db.execute("SELECT * FROM attempts WHERE id=?", (attempt,)).fetchone()
        metrics = db.execute("SELECT provider_id FROM request_metrics WHERE id=?", (attempt,)).fetchone()
    assert settled["status"] == "returned"
    assert settled["amount"] is None and settled["source"] == "unknown"
    assert settled["reserve"] == expected_reserve
    assert metrics["provider_id"] == "provider-request"


def test_unknown_model_reservation_participates_in_enforced_task_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("XUEBAO_BUDGET_ENFORCE", "1")
    monkeypatch.setenv("XUEBAO_UNKNOWN_MODEL_RESERVE_PER_MILLION", "100")
    ledger = CostLedger(tmp_path)
    run = ModelRun(None, "normal", task_id="task:unknown-budget")
    with pytest.raises(BudgetExceeded):
        ledger.reserve(
            run,
            "vendor/expensive",
            "simple",
            (5000, 500),
            when=datetime(2026, 12, 26, 12, 0, tzinfo=BOT_TIMEZONE),
        )


def test_detached_cost_scope_carries_bot_group_user_flow_and_task(tmp_path):
    ledger = CostLedger(tmp_path)
    with task_scope("chat:stable-task"):
        with detached_model_run(
            bot_id=99,
            group_id=321,
            user_id=7,
            flow="game",
        ):
            run = ModelRun(None, "auxiliary")
            assert run.flow == "game"
            assert (run.bot_id, run.group_id, run.user_id) == ("99", "321", "7")
            assert run.task_id == "chat:stable-task"
            run.ledger = ledger
            attempt = ledger.reserve(
                run,
                "deepseek-flash",
                "game",
                (100, 50),
                when=datetime(2026, 12, 26, 12, 0, tzinfo=BOT_TIMEZONE),
            )
            assert attempt
    with ledger.connection() as db:
        row = db.execute("SELECT bot,gid,uid,flow,task FROM attempts").fetchone()
    assert tuple(row) == ("99", "321", "7", "game", "chat:stable-task")
    assert UNIT > 0


def test_execution_rounds_calls_replans_and_recoveries_persist(tmp_path):
    ledger = CostLedger(tmp_path)
    run = ModelRun(None, "normal", task_id="task:execution-counters")
    run.ledger = ledger
    ledger.reserve(
        run,
        "deepseek-flash",
        "multi",
        (100, 50),
        when=datetime(2026, 12, 26, 12, 0, tzinfo=BOT_TIMEZONE),
    )
    run.execution.rounds = 4
    run.execution.calls = 7
    run.execution.replans = 2
    run.execution.recoveries = {"parameter:plan_farm": 2}
    ledger.finish(run, sent=False)
    with ledger.connection() as db:
        row = db.execute(
            "SELECT delivered,tool_count,rounds,replans,recoveries FROM attempts "
            "WHERE task='task:execution-counters'"
        ).fetchone()
    assert tuple(row[:4]) == (0, 7, 4, 2)
    assert '"parameter:plan_farm": 2' in row["recoveries"]
