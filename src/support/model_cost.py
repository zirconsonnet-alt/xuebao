"""模型出站尝试和费用估算。金额用一亿分之一元保存，账本不接收提示正文。"""

from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import sqlite3
import time
from uuid import uuid4

from .timezone import BOT_TIMEZONE


UNIT = 100_000_000
LIMITS = {"direct": 0, "chat": .03, "simple": .05, "image": .08, "multi": .15,
          "complex": .30, "history": .50, "interject": .02, "meme": .01,
          "game": .05, "poke": .03, "image_understanding": .08,
          "video_understanding": .08, "memory": .05}
DAILY = {"uid": .5, "gid": 1.5, "bot": 3, "memory": .20, "meme": .05}
PRICE_VERSION = "flash-20261227"
NATIVE_COST_UNKNOWN = "unknown"


class BudgetExceeded(RuntimeError):
    pass


def price_factor(when):
    holidays = os.environ.get("XUEBAO_PRICE_HOLIDAYS", "").split(",")
    peak = when.weekday() < 5 and (9 <= when.hour < 12 or 14 <= when.hour < 18)
    return 2 if peak and when.date().isoformat() not in holidays else 1


def flash_cost(prompt, output, hits, factor):
    return ((prompt - hits) * 100 + hits * 2 + output * 400) * factor


def unknown_model_reserve(prompt, output, factor):
    """未知供应商单价时只做保守准入预留，实际金额继续记为未知而非伪造单价。"""
    rate = float(os.environ.get("XUEBAO_UNKNOWN_MODEL_RESERVE_PER_MILLION", "16"))
    tokens = max(0, int(prompt or 0)) + max(0, int(output or 0))
    return max(1, math.ceil(tokens * max(0.0, rate) * max(1, int(factor or 1)) * UNIT / 1_000_000))


def usage_fields(usage):
    prompt = getattr(usage, "prompt_tokens", None)
    output = getattr(usage, "completion_tokens", None)
    hits = getattr(usage, "prompt_cache_hit_tokens", None)
    if hits is None:
        hits = getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", None)
    misses = getattr(usage, "prompt_cache_miss_tokens", None)
    if prompt is None or output is None or min(prompt, output) < 0:
        return None, None, None
    if hits is None or not 0 <= hits <= prompt or misses is not None and hits + misses != prompt:
        hits = None
    return prompt, output, hits


def _optional_number(value):
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


class CostLedger:
    def __init__(self, root=Path("data")):
        self.path = Path(root) / "model_cost" / "usage.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS attempts(
                    id TEXT PRIMARY KEY, task TEXT, day TEXT, at REAL, bot TEXT, gid TEXT, uid TEXT,
                    flow TEXT, model TEXT, factor INTEGER, tariff TEXT, reserve INTEGER, duration REAL,
                    status TEXT, prompt INTEGER, output INTEGER, hits INTEGER, amount INTEGER,
                    source TEXT, simulated TEXT, delivered INTEGER, tool_count INTEGER, rounds INTEGER);
                CREATE INDEX IF NOT EXISTS attempts_day ON attempts(day,bot);
                CREATE INDEX IF NOT EXISTS attempts_task ON attempts(task);
                CREATE TABLE IF NOT EXISTS request_metrics(
                    id TEXT PRIMARY KEY, provider TEXT, stage TEXT, provider_id TEXT, reasoning INTEGER,
                    visual INTEGER, thinking TEXT, images INTEGER, schemas INTEGER, definitions INTEGER,
                    system_input INTEGER, user_input INTEGER, history_input INTEGER, tool_input INTEGER);
                CREATE TABLE IF NOT EXISTS balance(id INTEGER PRIMARY KEY, at REAL, value REAL, available INTEGER);
                CREATE TABLE IF NOT EXISTS monthly(month TEXT, bot TEXT, model TEXT, flow TEXT,
                    attempts INTEGER, amount INTEGER, unknown INTEGER, PRIMARY KEY(month,bot,model,flow));
                CREATE TABLE IF NOT EXISTS budget_meta(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS native_attempts(
                    id TEXT PRIMARY KEY, dedupe_key TEXT UNIQUE, task TEXT, day TEXT, at REAL, updated_at REAL,
                    bot TEXT, gid TEXT, uid TEXT, provider TEXT, model TEXT, flow TEXT, operation TEXT,
                    job_id TEXT, provider_job_id TEXT, provider_request_id TEXT, status TEXT,
                    unit TEXT, units REAL, duration REAL, credits REAL, credits_source TEXT,
                    amount INTEGER, currency TEXT, cost_source TEXT, error_type TEXT);
                CREATE INDEX IF NOT EXISTS native_attempts_day ON native_attempts(day,provider);
                CREATE INDEX IF NOT EXISTS native_attempts_task ON native_attempts(task);
                CREATE TABLE IF NOT EXISTS native_monthly(
                    month TEXT, bot TEXT, provider TEXT, model TEXT, flow TEXT, unit TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0, successes INTEGER NOT NULL DEFAULT 0,
                    failures INTEGER NOT NULL DEFAULT 0, timeouts INTEGER NOT NULL DEFAULT 0,
                    pending INTEGER NOT NULL DEFAULT 0, units REAL NOT NULL DEFAULT 0,
                    duration REAL NOT NULL DEFAULT 0, credits REAL NOT NULL DEFAULT 0,
                    credits_reported INTEGER NOT NULL DEFAULT 0, credits_unknown INTEGER NOT NULL DEFAULT 0,
                    known_costs INTEGER NOT NULL DEFAULT 0, unknown_costs INTEGER NOT NULL DEFAULT 0,
                    amount INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(month,bot,provider,model,flow,unit));
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(attempts)")}
            if "mode" not in columns:
                db.execute("ALTER TABLE attempts ADD COLUMN mode TEXT NOT NULL DEFAULT ''")
            if "replans" not in columns:
                db.execute("ALTER TABLE attempts ADD COLUMN replans INTEGER NOT NULL DEFAULT 0")
            if "recoveries" not in columns:
                db.execute("ALTER TABLE attempts ADD COLUMN recoveries TEXT NOT NULL DEFAULT '{}'")

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            yield db

    def start_native(
        self,
        *,
        provider,
        flow,
        unit,
        units=1,
        model="",
        operation="",
        task_id="",
        job_id="",
        provider_job_id="",
        provider_request_id="",
        bot_id="",
        group_id="",
        user_id="",
        status="pending",
        credits=None,
        credits_source=NATIVE_COST_UNKNOWN,
        cost_source=NATIVE_COST_UNKNOWN,
        amount=None,
        currency="",
        dedupe_key=None,
        error_type="",
        when=None,
    ):
        """记录一次真实供应商提交，不参与模型预算拦截。"""
        when = when or datetime.now(BOT_TIMEZONE)
        attempt = uuid4().hex
        dedupe_key = str(dedupe_key or "").strip() or None
        units_value = _optional_number(units)
        units_value = max(0.0, units_value if units_value is not None else 0.0)
        credits_value = _optional_number(credits)
        if credits_value is None:
            credits_source = NATIVE_COST_UNKNOWN
        else:
            credits_source = str(credits_source or "provider_response")
        amount_value = _optional_number(amount)
        amount_int = int(round(amount_value * UNIT)) if amount_value is not None else None
        cost_source = str(cost_source or NATIVE_COST_UNKNOWN)
        if amount_int is None:
            cost_source = NATIVE_COST_UNKNOWN
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if dedupe_key:
                existing = db.execute(
                    "SELECT id FROM native_attempts WHERE dedupe_key=?",
                    (dedupe_key,),
                ).fetchone()
                if existing:
                    return str(existing["id"])
            db.execute(
                """INSERT INTO native_attempts(
                       id,dedupe_key,task,day,at,updated_at,bot,gid,uid,provider,model,flow,operation,
                       job_id,provider_job_id,provider_request_id,status,unit,units,duration,
                       credits,credits_source,amount,currency,cost_source,error_type
                   ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    attempt,
                    dedupe_key,
                    str(task_id or ""),
                    when.date().isoformat(),
                    when.timestamp(),
                    when.timestamp(),
                    str(bot_id or ""),
                    str(group_id or ""),
                    str(user_id or ""),
                    str(provider or "unknown"),
                    str(model or ""),
                    str(flow or ""),
                    str(operation or ""),
                    str(job_id or ""),
                    str(provider_job_id or ""),
                    str(provider_request_id or ""),
                    str(status or "pending"),
                    str(unit or "call"),
                    units_value,
                    None,
                    credits_value,
                    str(credits_source or NATIVE_COST_UNKNOWN),
                    amount_int,
                    str(currency or "") or None,
                    cost_source,
                    str(error_type or "")[:120],
                ),
            )
        return attempt

    def finish_native(
        self,
        attempt,
        *,
        status,
        duration=None,
        provider_job_id=None,
        provider_request_id=None,
        model=None,
        credits=None,
        credits_source=None,
        amount=None,
        cost_source=None,
        currency=None,
        error_type=None,
    ):
        if not attempt:
            return
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM native_attempts WHERE id=?",
                (attempt,),
            ).fetchone()
            if row is None:
                return
            now = time.time()
            elapsed = now - float(row["at"] or now) if duration is None else float(duration)
            assignments = ["status=?", "updated_at=?", "duration=?"]
            values = [str(status or row["status"]), now, max(0.0, elapsed)]
            for column, value in (
                ("provider_job_id", provider_job_id),
                ("provider_request_id", provider_request_id),
                ("model", model),
                ("error_type", error_type),
            ):
                if value not in (None, ""):
                    assignments.append(f"{column}=?")
                    values.append(str(value)[:120])
            if credits is not None:
                credits_value = _optional_number(credits)
                assignments.extend(["credits=?", "credits_source=?"])
                values.extend([
                    credits_value,
                    str(credits_source or "provider_response")
                    if credits_value is not None else NATIVE_COST_UNKNOWN,
                ])
            elif credits_source is not None:
                assignments.append("credits_source=?")
                values.append(str(credits_source or NATIVE_COST_UNKNOWN))
            if amount is not None:
                amount_value = _optional_number(amount)
                amount_int = int(round(amount_value * UNIT)) if amount_value is not None else None
                assignments.extend(["amount=?", "cost_source=?"])
                values.extend([
                    amount_int,
                    str(cost_source or NATIVE_COST_UNKNOWN)
                    if amount_int is not None else NATIVE_COST_UNKNOWN,
                ])
            elif cost_source is not None:
                assignments.append("cost_source=?")
                values.append(str(cost_source or NATIVE_COST_UNKNOWN))
            if currency is not None:
                assignments.append("currency=?")
                values.append(str(currency or "") or None)
            values.append(attempt)
            db.execute(
                "UPDATE native_attempts SET " + ",".join(assignments) + " WHERE id=?",
                values,
            )

    def reserve(self, run, model, flow, estimate, *, when=None, metrics=None):
        when = when or datetime.now(BOT_TIMEZONE)
        metrics = metrics or {}
        day, factor = when.date().isoformat(), price_factor(when)
        state = run.state
        fields = {"bot": str(getattr(state, "self_id", "") or getattr(run, "bot_id", "") or "default"),
                  "gid": str(getattr(state, "group_id", "") or getattr(run, "group_id", "") or ""),
                  "uid": str(getattr(run, "user_id", "") or "")}
        task = run.task_id
        attempt = uuid4().hex
        amount = flash_cost(estimate[0], estimate[1], 0, factor) if model == "deepseek-flash" else None
        reserved_amount = amount if amount is not None else unknown_model_reserve(
            estimate[0], estimate[1], factor,
        )
        enforced = os.environ.get("XUEBAO_BUDGET_ENFORCE") == "1"
        run.budget_flags = {}
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            balance = db.execute("SELECT * FROM balance WHERE id=1").fetchone()
            run.balance_tier = 0
            if balance and model == "deepseek-flash":
                used = db.execute(
                    "SELECT coalesce(sum(coalesce(amount,reserve)),0) FROM attempts "
                    "WHERE model=? AND (at>=? OR status='pending')", (model, balance["at"]),
                ).fetchone()[0]
                remaining = balance["value"] - used / UNIT
                run.balance_tier = next((limit for limit in (1, 5, 10) if remaining <= limit), 0)
                comparable = amount if amount is not None else reserved_amount
                if not balance["available"] or remaining * UNIT < comparable:
                    raise BudgetExceeded("当前模型余额不足。")
                if run.balance_tier == 1 and metrics.get("thinking") == "enabled":
                    metrics["thinking"] = "disabled"
                if remaining <= 1 and flow in ("meme", "interject", "memory"):
                    raise BudgetExceeded("低余额保护已暂停非必要调用。")
            limits = [("task", "task=?", (task,), LIMITS.get(flow))]
            for field, value in fields.items():
                if value:
                    limits.append((field, f"day=? AND {field}=?", (day, value), DAILY[field]))
            limits.append(("month", "day LIKE ? AND bot=?", (day[:7]+"%", fields["bot"]), 50))
            if flow in {"memory", "meme"}:
                key = "bot" if flow == "memory" else "gid"
                limits.append((flow, f"day=? AND flow=? AND {key}=?", (day, flow, fields[key]), DAILY[flow]))
            flags = {}
            would_block = False
            for name, clause, args, default in limits:
                if default is None:
                    continue
                var = name if name != "task" else "TASK_" + flow.upper() if flow in {"meme", "memory"} else flow
                limit = int(float(os.environ.get("XUEBAO_BUDGET_" + var.upper(), default)) * UNIT)
                row = db.execute("SELECT count(*),coalesce(sum(coalesce(amount,reserve)),0) FROM attempts WHERE " + clause, args).fetchone()
                if name == "task" and row[0] >= 10 and flow not in ("game", "memory"):
                    raise BudgetExceeded("同一需求的模型请求已达 10 次。")
                incoming = amount if amount is not None else reserved_amount
                ratio = (row[1] + incoming) / max(1, limit)
                if ratio >= .7:
                    flags[name] = 100 if ratio >= 1 else 90 if ratio >= .9 else 70
                scope_blocked = (row[1] >= limit or ratio > 1 or
                                 ratio >= .9 and flow in {"meme", "interject", "memory"})
                would_block = would_block or scope_blocked
                if enforced and scope_blocked:
                    raise BudgetExceeded("本次可用的模型预算不足。")
            if not enforced:
                db.execute("INSERT OR IGNORE INTO budget_meta(key,value) VALUES('simulate_started_at',?)",
                           (str(when.timestamp()),))
            stored_flags = dict(flags)
            if stored_flags or would_block:
                stored_flags["_blocked"] = int(would_block)
            db.execute("""INSERT INTO attempts(id,task,day,at,bot,gid,uid,flow,model,factor,tariff,reserve,
                       status,source,simulated,mode) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'pending','unknown',?,?)""",
                       (attempt, task, day, when.timestamp(), *fields.values(), flow, model, factor,
                        PRICE_VERSION if amount is not None else None, reserved_amount, json.dumps(stored_flags),
                        "enforce" if enforced else "simulate"))
            db.execute("""INSERT INTO request_metrics(id,provider,stage,thinking,images,schemas,definitions,
                          system_input,user_input,history_input,tool_input) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                       (attempt, metrics.get("provider", "deepseek" if model.startswith("deepseek") else "unknown"),
                        metrics.get("stage", run.flow), metrics.get("thinking"), metrics.get("images", 0),
                        metrics.get("schemas", 0), metrics.get("definitions", 0), metrics.get("system", 0),
                        metrics.get("user", 0), metrics.get("history", 0), metrics.get("tool", 0)))
        run.budget_flags = dict(flags)
        run.budget_level = max(flags.values(), default=0) if enforced else 0
        return attempt

    def settle(self, attempt, usage, *, failed=False, provider_id=None):
        prompt, output, hits = usage_fields(usage)
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM attempts WHERE id=?", (attempt,)).fetchone()
            if not row or row["source"] in ("calculated", "charged"):
                return
            reasoning = getattr(getattr(usage, "completion_tokens_details", None), "reasoning_tokens", None)
            visual = getattr(getattr(usage, "prompt_tokens_details", None), "image_tokens", None)
            db.execute("""UPDATE request_metrics SET provider_id=coalesce(?, provider_id), reasoning=coalesce(?,reasoning),
                       visual=coalesce(?, visual) WHERE id=?""", (str(provider_id)[:128] if provider_id else None,
                       reasoning if isinstance(reasoning, int) else None, visual if isinstance(visual, int) else None, attempt))
            source, amount = "unknown", None
            if prompt is not None and row["tariff"] == PRICE_VERSION:
                source = "estimated" if hits is None else "calculated"
                amount = flash_cost(prompt, output, hits or 0, row["factor"])
            db.execute("""UPDATE attempts SET status=?,prompt=?,output=?,hits=?,amount=?,source=?,duration=?
                          WHERE id=?""", ("failed" if failed or row["status"] == "failed" else "returned", prompt, output, hits, amount,
                                         source, max(0, time.time()-row["at"]), attempt))

    def finish(self, run, sent):
        with self.connection() as db:
            db.execute(
                "UPDATE attempts SET delivered=?,tool_count=?,rounds=?,replans=?,recoveries=? "
                "WHERE task=?",
                (
                    int(sent),
                    run.execution.calls,
                    run.execution.rounds,
                    run.execution.replans,
                    json.dumps(run.execution.recoveries or {}, ensure_ascii=False, sort_keys=True),
                    run.task_id,
                ),
            )

    def save_balance(self, value, available):
        with self.connection() as db:
            db.execute("INSERT OR REPLACE INTO balance VALUES(1,?,?,?)", (time.time(), value, int(available)))

    @staticmethod
    def _archive_native(db, before, now):
        db.execute(
            """INSERT INTO native_monthly(
                   month,bot,provider,model,flow,unit,attempts,successes,failures,timeouts,pending,
                   units,duration,credits,credits_reported,credits_unknown,known_costs,unknown_costs,amount
               )
               SELECT substr(day,1,7),bot,provider,model,flow,unit,count(*),
                      sum(status='success'),sum(status='failed'),sum(status='timeout'),
                      sum(status NOT IN ('success','failed','timeout')),
                      coalesce(sum(units),0),coalesce(sum(duration),0),
                      coalesce(sum(CASE WHEN credits IS NOT NULL THEN credits ELSE 0 END),0),
                      sum(credits IS NOT NULL),
                      sum(credits IS NULL OR credits_source='unknown'),
                      sum(amount IS NOT NULL),
                      sum(amount IS NULL OR cost_source='unknown'),
                      coalesce(sum(amount),0)
               FROM native_attempts WHERE day<?
               GROUP BY substr(day,1,7),bot,provider,model,flow,unit
               ON CONFLICT DO UPDATE SET
                   attempts=attempts+excluded.attempts,
                   successes=successes+excluded.successes,
                   failures=failures+excluded.failures,
                   timeouts=timeouts+excluded.timeouts,
                   pending=pending+excluded.pending,
                   units=units+excluded.units,
                   duration=duration+excluded.duration,
                   credits=credits+excluded.credits,
                   credits_reported=credits_reported+excluded.credits_reported,
                   credits_unknown=credits_unknown+excluded.credits_unknown,
                   known_costs=known_costs+excluded.known_costs,
                   unknown_costs=unknown_costs+excluded.unknown_costs,
                   amount=amount+excluded.amount""",
            (before,),
        )
        db.execute("DELETE FROM native_attempts WHERE day<?", (before,))
        db.execute(
            "DELETE FROM native_monthly WHERE month<=?",
            (f"{now.year - 1}-{now.month:02d}",),
        )

    @staticmethod
    def _native_aggregate(rows):
        unit_totals = {}
        successes = failures = timeouts = pending = 0
        credits = 0.0
        credits_reported = credits_unknown = 0
        known_costs = unknown_costs = 0
        amount = 0
        for row in rows:
            unit = str(row.get("unit") or "call")
            unit_totals[unit] = unit_totals.get(unit, 0.0) + float(row.get("units") or 0)
            successes += int(row.get("successes") or 0)
            failures += int(row.get("failures") or 0)
            timeouts += int(row.get("timeouts") or 0)
            pending += int(row.get("pending") or 0)
            credits_reported += int(row.get("credits_reported") or 0)
            credits_unknown += int(row.get("credits_unknown") or 0)
            credits += float(row.get("credits") or 0)
            known_costs += int(row.get("known_costs") or 0)
            unknown_costs += int(row.get("unknown_costs") or 0)
            amount += int(round(float(row.get("amount_cny") or 0) * UNIT))
        return {
            "calls": sum(int(row.get("calls") or 0) for row in rows),
            "successes": successes,
            "failures": failures,
            "timeouts": timeouts,
            "pending": pending,
            "native_units": unit_totals,
            "credits": credits if credits_reported else None,
            "credits_reported": credits_reported,
            "credits_unknown": credits_unknown,
            "known_costs": known_costs,
            "unknown_costs": unknown_costs,
            "amount_cny": amount / UNIT if known_costs else None,
        }

    def _native_report(self, db, day):
        rows = db.execute(
            """SELECT day,bot,gid,uid,provider,model,flow,operation,unit,
                      count(*) AS calls,sum(status='success') AS successes,
                      sum(status='failed') AS failures,sum(status='timeout') AS timeouts,
                      sum(status NOT IN ('success','failed','timeout')) AS pending,
                      count(DISTINCT task) AS tasks,coalesce(sum(units),0) AS units,
                      avg(duration) AS avg_seconds,coalesce(sum(duration),0) AS seconds,
                      coalesce(sum(CASE WHEN credits IS NOT NULL THEN credits ELSE 0 END),0) AS credits,
                      sum(credits IS NOT NULL) AS credits_reported,
                      sum(credits IS NULL OR credits_source='unknown') AS credits_unknown,
                      sum(amount IS NOT NULL) AS known_costs,
                      sum(amount IS NULL OR cost_source='unknown') AS unknown_costs,
                      coalesce(sum(amount),0) AS known_amount
               FROM native_attempts WHERE day LIKE ?
               GROUP BY day,bot,gid,uid,provider,model,flow,operation,unit
               ORDER BY day DESC,provider,flow,model,unit""",
            (day[:7] + "%",),
        ).fetchall()
        details = []
        for row in rows:
            item = dict(row)
            known_amount = item.pop("known_amount", 0)
            item["amount_cny"] = (
                known_amount / UNIT if item["known_costs"] else None
            )
            item["credits"] = item["credits"] if item["credits_reported"] else None
            details.append(item)
        history = [
            dict(row)
            for row in db.execute(
                """SELECT * FROM native_monthly
                   ORDER BY month DESC,provider,flow,model,unit"""
            ).fetchall()
        ]
        for row in history:
            known_amount = row.pop("amount", 0)
            row["amount_cny"] = (
                known_amount / UNIT if row.get("known_costs") else None
            )
            row["credits"] = row["credits"] if row.get("credits_reported") else None
        today_rows = [row for row in details if row["day"] == day]
        return {
            "today": self._native_aggregate(today_rows),
            "month": self._native_aggregate(details),
            "details": details,
            "history": history,
            "notes": [
                "native_attempts 记录按次、字符、时长等供应商原生单位，不参与模型预算拦截。",
                "无法确认的金额保持 NULL，并计入 unknown_costs；不按零成本处理。",
            ],
        }

    def report(self, now=None):
        now = now or datetime.now(BOT_TIMEZONE)
        day = now.date().isoformat()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            before = (now - timedelta(days=90)).date().isoformat()
            self._archive_native(db, before, now)
            db.execute("""INSERT INTO monthly SELECT substr(day,1,7),bot,model,flow,count(*),coalesce(sum(amount),0),
                       sum(amount IS NULL) FROM attempts WHERE day<? GROUP BY 1,2,3,4
                       ON CONFLICT DO UPDATE SET attempts=attempts+excluded.attempts,
                       amount=amount+excluded.amount,unknown=unknown+excluded.unknown""", (before,))
            db.execute("DELETE FROM request_metrics WHERE id IN (SELECT id FROM attempts WHERE day<?)", (before,))
            db.execute("DELETE FROM attempts WHERE day<?", (before,))
            db.execute("DELETE FROM monthly WHERE month<=?", (f"{now.year-1}-{now.month:02d}",))
            balance = db.execute("SELECT * FROM balance WHERE id=1").fetchone()
            rows = db.execute("""SELECT day,bot,model,flow,provider,stage,count(*) AS calls,sum(status='failed') AS failures,
                      count(DISTINCT task) AS tasks,count(DISTINCT CASE WHEN delivered=1 THEN task END) AS delivered,
                      sum(reasoning) AS reasoning,sum(visual) AS visual,sum(schemas) AS schemas,sum(definitions) AS definitions,
                      sum(system_input) AS system_input,sum(user_input) AS user_input,sum(history_input) AS history_input,
                      sum(tool_input) AS tool_input,avg(duration) AS seconds,sum(prompt IS NULL) AS missing_usage,
                      sum(prompt) AS input,sum(output) AS output,sum(hits) AS hits,
                      sum(CASE WHEN hits IS NOT NULL THEN prompt ELSE 0 END) AS cache_input,
                      sum(amount IS NULL) AS unknown,sum(source='estimated') AS estimates,
                      sum(simulated!='{}') AS warnings,coalesce(sum(amount),0)/? AS cny,
                      sum(CASE WHEN amount IS NULL THEN coalesce(reserve,0) ELSE 0 END)/? AS pending
                      FROM attempts LEFT JOIN request_metrics USING(id) WHERE day LIKE ? GROUP BY day,bot,model,flow,provider,stage""",
                      (float(UNIT),float(UNIT),day[:7]+"%")).fetchall()
            return {"day": day, "balance": dict(balance) if balance else None,
                    "today": sum(r["cny"] for r in rows if r["day"] == day),
                    "month": sum(r["cny"] for r in rows), "details": [dict(r) for r in rows],
                    "native": self._native_report(db, day),
                    "simulation": self._simulation_report(db, now),
                    "quality": self._quality_report(db, day),
                    "mode": "执行" if os.environ.get("XUEBAO_BUDGET_ENFORCE") == "1" else "模拟"}

    @staticmethod
    def _quality_report(db, day):
        def summarize(prefix):
            row = db.execute("""SELECT count(*) AS calls,count(DISTINCT task) AS tasks,
                count(DISTINCT CASE WHEN delivered=1 THEN task END) AS delivered_tasks,
                coalesce(sum(CASE WHEN status='failed' THEN 1 ELSE 0 END),0) AS failures,
                coalesce(sum(CASE WHEN amount IS NULL THEN 1 ELSE 0 END),0) AS unknown,
                coalesce(sum(CASE WHEN source='estimated' THEN 1 ELSE 0 END),0) AS estimates,
                coalesce(sum(amount),0) AS amount
                FROM attempts WHERE day LIKE ?""", (prefix + "%",)).fetchone()
            result = dict(row)
            result["amount"] = result["amount"] / UNIT
            result["cost_per_delivered"] = (result["amount"] / result["delivered_tasks"]
                                            if result["delivered_tasks"] else None)
            result["completion_rate"] = (result["delivered_tasks"] / result["tasks"]
                                         if result["tasks"] else None)
            return result
        return {"today": summarize(day), "month": summarize(day[:7])}

    @staticmethod
    def _simulation_report(db, now):
        optional = {"meme", "interject", "memory"}
        meta = db.execute("SELECT value FROM budget_meta WHERE key='simulate_started_at'").fetchone()
        if meta:
            try:
                start_day = datetime.fromtimestamp(float(meta["value"]), BOT_TIMEZONE).date()
            except (TypeError, ValueError, OverflowError, OSError):
                start_day = now.date()
        else:
            first = db.execute("SELECT min(day) FROM attempts WHERE mode='simulate'").fetchone()
            try:
                start_day = datetime.fromisoformat(first[0]).date() if first and first[0] else now.date()
            except (TypeError, ValueError):
                start_day = now.date()
        days = [(start_day + timedelta(days=index)).isoformat() for index in range(7)]
        end_day = (start_day + timedelta(days=7)).isoformat()
        rows = db.execute(
            """SELECT id,task,day,flow,status,amount,reserve,delivered,simulated
               FROM attempts WHERE mode='simulate' AND day>=? AND day<?""",
            (days[0], end_day),
        ).fetchall()
        daily = {
            value: {"day": value, "calls": 0, "tasks": set(), "delivered_tasks": set(),
                    "cost": 0, "affected_calls": 0, "affected_tasks": set(),
                    "blocked_calls": 0, "blocked_tasks": set(), "estimate_saved": 0,
                    "possible_false_blocks": 0, "possible_false_block_cost": 0,
                    "unknown_calls": 0, "max_level": 0}
            for value in days
        }
        task_costs = {}
        affected_task_costs = {}
        totals = {"calls": 0, "tasks": set(), "delivered_tasks": set(), "cost": 0,
                  "affected_calls": 0, "affected_tasks": set(), "blocked_calls": 0,
                  "blocked_tasks": set(), "estimate_saved": 0, "possible_false_blocks": 0,
                  "possible_false_block_cost": 0, "unknown_calls": 0, "max_level": 0}
        levels = {"70": 0, "90": 0, "100": 0}
        flows = {}
        false_block_flows = {}
        for row in rows:
            flags = _parse_flags(row["simulated"])
            level = max(flags.values(), default=0)
            flow = str(row["flow"] or "")
            cost = row["amount"] if row["amount"] is not None else (row["reserve"] or 0)
            stored_blocked = _parse_blocked(row["simulated"])
            blocked = (stored_blocked if stored_blocked is not None
                       else level >= 100 or (level >= 90 and flow in optional))
            task = str(row["task"] or row["id"])
            bucket = daily[row["day"]]
            bucket["calls"] += 1
            bucket["tasks"].add(task)
            if row["delivered"] == 1:
                bucket["delivered_tasks"].add(task)
            bucket["cost"] += cost
            bucket["max_level"] = max(bucket["max_level"], level)
            if row["amount"] is None:
                bucket["unknown_calls"] += 1
            task_costs[task] = task_costs.get(task, 0) + cost
            totals["calls"] += 1
            totals["tasks"].add(task)
            if row["delivered"] == 1:
                totals["delivered_tasks"].add(task)
            totals["cost"] += cost
            totals["max_level"] = max(totals["max_level"], level)
            if row["amount"] is None:
                totals["unknown_calls"] += 1
            if level >= 70:
                bucket["affected_calls"] += 1
                bucket["affected_tasks"].add(task)
                totals["affected_calls"] += 1
                totals["affected_tasks"].add(task)
                affected_task_costs[task] = affected_task_costs.get(task, 0) + cost
                flows[flow] = flows.get(flow, 0) + 1
                if level >= 70:
                    levels["70"] += 1
                if level >= 90:
                    levels["90"] += 1
                if level >= 100:
                    levels["100"] += 1
            if blocked:
                bucket["blocked_calls"] += 1
                bucket["blocked_tasks"].add(task)
                bucket["estimate_saved"] += cost
                totals["blocked_calls"] += 1
                totals["blocked_tasks"].add(task)
                totals["estimate_saved"] += cost
                if row["delivered"] == 1:
                    bucket["possible_false_blocks"] += 1
                    bucket["possible_false_block_cost"] += cost
                    totals["possible_false_blocks"] += 1
                    totals["possible_false_block_cost"] += cost
                    false_block_flows[flow] = false_block_flows.get(flow, 0) + 1

        def distribution(values):
            ordered = sorted(values)
            if not ordered:
                return {"tasks": 0, "p50": 0.0, "p95": 0.0, "max": 0.0, "mean": 0.0}
            return {
                "tasks": len(ordered),
                "p50": _percentile(ordered, 50) / UNIT,
                "p95": _percentile(ordered, 95) / UNIT,
                "max": ordered[-1] / UNIT,
                "mean": sum(ordered) / len(ordered) / UNIT,
            }

        daily_rows = []
        for value in days:
            bucket = daily[value]
            daily_rows.append({
                "day": value,
                "elapsed": value < now.date().isoformat(),
                "calls": bucket["calls"],
                "tasks": len(bucket["tasks"]),
                "delivered_tasks": len(bucket["delivered_tasks"]),
                "cost_cny": bucket["cost"] / UNIT,
                "affected_calls": bucket["affected_calls"],
                "affected_tasks": len(bucket["affected_tasks"]),
                "blocked_calls": bucket["blocked_calls"],
                "estimate_saved_cny": bucket["estimate_saved"] / UNIT,
                "possible_false_blocks": bucket["possible_false_blocks"],
                "possible_false_block_cny": bucket["possible_false_block_cost"] / UNIT,
                "unknown_calls": bucket["unknown_calls"],
                "max_level": bucket["max_level"],
            })
        delivered_count = len(totals["delivered_tasks"])
        return {
            "window": {
                "start": days[0],
                "end": days[-1],
                "required_days": 7,
                "elapsed_days": sum(row["elapsed"] for row in daily_rows),
                "complete": days[-1] < now.date().isoformat(),
            },
            "days": daily_rows,
            "totals": {
                "calls": totals["calls"],
                "tasks": len(totals["tasks"]),
                "delivered_tasks": delivered_count,
                "unanswered_tasks": len(totals["tasks"] - totals["delivered_tasks"]),
                "cost_cny": totals["cost"] / UNIT,
                "cost_per_delivered_cny": totals["cost"] / UNIT / delivered_count if delivered_count else None,
                "affected_calls": totals["affected_calls"],
                "affected_tasks": len(totals["affected_tasks"]),
                "blocked_calls": totals["blocked_calls"],
                "blocked_tasks": len(totals["blocked_tasks"]),
                "estimate_saved_cny": totals["estimate_saved"] / UNIT,
                "possible_false_blocks": totals["possible_false_blocks"],
                "possible_false_block_cny": totals["possible_false_block_cost"] / UNIT,
                "unknown_calls": totals["unknown_calls"],
                "max_level": totals["max_level"],
                "levels": levels,
                "affected_flows": flows,
            },
            "cost_distribution": distribution(task_costs.values()),
            "affected_cost_distribution": distribution(affected_task_costs.values()),
            "false_block_risk": {
                "calls": totals["possible_false_blocks"],
                "cny": totals["possible_false_block_cost"] / UNIT,
                "flows": false_block_flows,
                "note": "指模拟中会被拦截、但所在需求最终已交付的调用；不等于必然误拦，需结合任务核对。",
            },
            "notes": [
                "仅统计模拟模式的调用，不重发模型请求、不改变业务或授权。",
                "节省估计按原本会被拦截调用已记录的费用计算，未推算后续连锁调用。",
                "费用未知项单列，不按零成本处理；余额保护在模拟期也独立生效。",
            ],
        }


def _parse_flags(value):
    try:
        flags = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    if not isinstance(flags, dict):
        return {}
    return {str(key): int(level) for key, level in flags.items()
            if not str(key).startswith("_") and isinstance(level, (int, float))
            and not isinstance(level, bool)}


def _parse_blocked(value):
    try:
        flags = json.loads(value or "{}")
    except (TypeError, ValueError):
        return None
    if not isinstance(flags, dict) or "_blocked" not in flags:
        return None
    value = flags["_blocked"]
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return None


def _percentile(values, percent):
    ordered = sorted(values)
    if not ordered:
        return 0
    index = max(0, min(len(ordered) - 1, math.ceil(percent / 100 * len(ordered)) - 1))
    return ordered[index]


async def refresh_balance():
    import httpx
    from .ai import config
    ledger = CostLedger()
    if config.deepseek_api_key:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                for attempt in range(2):
                    try:
                        response = await client.get("https://api.deepseek.com/user/balance",
                                                    headers={"Authorization": "Bearer " + config.deepseek_api_key})
                        response.raise_for_status()
                        payload = response.json()
                        value = float(next(v["total_balance"] for v in payload["balance_infos"] if v["currency"] == "CNY"))
                        available = payload.get("is_available") is True
                        if (value <= 10 or not available) and not attempt:
                            continue
                        ledger.save_balance(value, available)
                        if value <= 10:
                            tier = 1 if value <= 1 else 5 if value <= 5 else 10
                            print(f"[运维] 模型余额进入 {tier} 元保护档")
                        break
                    except Exception:
                        if attempt:
                            raise
        except Exception as exc:
            print(f"[运维] 读取模型余额失败，保留最近一次读数 {type(exc).__name__}")
    path = Path("config/model-cost-summary.json")
    if path.parent.is_dir():
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(ledger.report(), ensure_ascii=False), encoding="utf8")
        temp.replace(path)
