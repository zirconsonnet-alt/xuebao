import os
from pathlib import Path
import subprocess
import sys
import time

from src.support.model_cost import CostLedger


REPO_ROOT = Path(__file__).resolve().parents[1]


WORKER = r"""
from datetime import datetime
from pathlib import Path
import sys
import time
from types import SimpleNamespace

from src.support.model_cost import BudgetExceeded, CostLedger
from src.support.timezone import BOT_TIMEZONE

root = Path(sys.argv[1])
ready = Path(sys.argv[2])
gate = Path(sys.argv[3])
ledger = CostLedger(root)
run = SimpleNamespace(
    state=SimpleNamespace(self_id=9, group_id=1),
    bot_id="9",
    group_id="1",
    user_id="7",
    flow="simple",
    task_id="task:cross-process",
    budget_flags={},
    budget_level=0,
    balance_tier=0,
)
ready.write_text("ready", encoding="utf-8")
deadline = time.monotonic() + 15
while not gate.exists():
    if time.monotonic() >= deadline:
        raise SystemExit("gate timeout")
    time.sleep(0.005)
try:
    ledger.reserve(
        run,
        "deepseek-flash",
        "simple",
        (6000, 0),
        when=datetime(2026, 12, 26, 9, tzinfo=BOT_TIMEZONE),
    )
except BudgetExceeded:
    print("blocked")
else:
    print("won")
"""


def test_two_processes_share_one_budget_without_double_reservation(tmp_path):
    CostLedger(tmp_path)
    gate = tmp_path / "go"
    ready = [tmp_path / "ready-1", tmp_path / "ready-2"]
    env = os.environ.copy()
    env["XUEBAO_BUDGET_ENFORCE"] = "1"
    env["XUEBAO_BUDGET_UID"] = "0.01"
    env.pop("XUEBAO_UNKNOWN_MODEL_RESERVE_PER_MILLION", None)

    processes = [
        subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                "-c",
                WORKER,
                str(tmp_path),
                str(path),
                str(gate),
            ],
            cwd=REPO_ROOT,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        for path in ready
    ]
    try:
        deadline = time.monotonic() + 15
        while not all(path.exists() for path in ready):
            if time.monotonic() >= deadline:
                raise AssertionError("子进程未及时进入预留竞争点")
            for process in processes:
                if process.poll() is not None:
                    stdout, stderr = process.communicate()
                    raise AssertionError(
                        f"子进程提前退出 rc={process.returncode}: {stdout!r} {stderr!r}"
                    )
            time.sleep(0.01)
        gate.write_text("go", encoding="utf-8")
        results = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=20)
            assert process.returncode == 0, (stdout, stderr)
            results.append(stdout.strip().splitlines()[-1])
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.communicate()

    assert sorted(results) == ["blocked", "won"]
    ledger = CostLedger(tmp_path)
    with ledger.connection() as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 1
