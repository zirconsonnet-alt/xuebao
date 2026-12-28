"""旧式 ``群号:用户`` 记忆 scope 的只读 dry-run 盘点。

该模块只执行 SELECT/PRAGMA 读取，不实例化 MemoryDatabase，不创建表、不补列、
不写入、不删除旧行。分类规则保持保守：

- ``migratable``：可解析的旧 scope，payload 有效，且对应群没有群级新 scope，
  也没有其他旧用户 scope 竞争同一目标。
- ``conflict``：目标群已有任何群级 scope 行，或同一群存在多个旧用户 scope。
- ``unknown``：scope 无法解析，或内容为空/零计数等无法确定迁移价值的行。
- ``corrupt``：关键字段类型错误、JSON 损坏、非法角色/计数/时间等结构损坏。
"""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import re
import sqlite3


DEFAULT_MEMORY_DB_PATH = Path("data") / "ai_memory" / "memory.db"
STATUSES = ("migratable", "conflict", "unknown", "corrupt")
SCOPED_TABLES = (
    "conversation_summaries",
    "summary_inputs",
    "conversation_turns",
    "memory_quality",
    "memory_maintenance_usage",
)
_LEGACY_SCOPE = re.compile(r"^([1-9][0-9]{0,19}):([1-9][0-9]{0,19})$")
_TABLE_FIELDS = {
    "conversation_summaries": (
        "bot_id",
        "scope_type",
        "scope_id",
        "summary",
        "boundary",
        "expires_at",
    ),
    "summary_inputs": (
        "bot_id",
        "scope_type",
        "scope_id",
        "id",
        "text",
        "reply",
    ),
    "conversation_turns": (
        "bot_id",
        "scope_type",
        "scope_id",
        "id",
        "role",
        "text",
        "attachments",
    ),
    "memory_quality": (
        "bot_id",
        "scope_type",
        "scope_id",
        "day",
        "metric",
        "count",
    ),
    "memory_maintenance_usage": (
        "bot_id",
        "scope_type",
        "scope_id",
        "usage_date",
        "attempts",
        "prompt_tokens",
        "completion_tokens",
    ),
}


def _quote_identifier(value):
    return '"' + value.replace('"', '""') + '"'


def _safe_id(value):
    if value is None:
        return None
    return value if isinstance(value, str) else str(value)


def _id_sort_key(value):
    text = _safe_id(value)
    if text is None:
        return (1, "")
    try:
        return (0, int(text))
    except ValueError:
        return (0, text)


def _is_non_negative_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _valid_boundary(value):
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return True
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            return False
        return isinstance(parsed, list) and all(
            isinstance(item, (str, int)) and not isinstance(item, bool)
            for item in parsed
        )
    try:
        int(text)
    except (TypeError, ValueError):
        return False
    return True


def _valid_attachments(value):
    if not isinstance(value, str):
        return False
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError):
        return False
    return isinstance(parsed, list) and all(isinstance(item, dict) for item in parsed)


def _validate_summary(row, columns):
    if "summary" not in columns:
        return "corrupt", "missing_summary_column"
    summary = row["summary"]
    if not isinstance(summary, str):
        return "corrupt", "invalid_summary"
    if not summary.strip():
        return "unknown", "empty_summary"
    if "boundary" in columns:
        boundary = row["boundary"]
        if boundary is None or not _valid_boundary(boundary):
            return "corrupt", "invalid_boundary"
    if "expires_at" in columns:
        expires_at = row["expires_at"]
        if expires_at is None or not isinstance(expires_at, str):
            return "corrupt", "invalid_expires_at"
        if expires_at.strip():
            try:
                datetime.fromisoformat(expires_at)
            except (TypeError, ValueError):
                return "corrupt", "invalid_expires_at"
    return None, None


def _validate_summary_input(row, columns):
    if "text" not in columns or "reply" not in columns:
        return "corrupt", "missing_input_columns"
    text = row["text"]
    reply = row["reply"]
    if not isinstance(text, str) or not isinstance(reply, str):
        return "corrupt", "invalid_input_text"
    if not text.strip() and not reply.strip():
        return "unknown", "empty_input"
    return None, None


def _validate_turn(row, columns):
    if "role" not in columns or "text" not in columns:
        return "corrupt", "missing_turn_columns"
    role = row["role"]
    text = row["text"]
    if not isinstance(role, str) or role not in {"user", "assistant"}:
        return "corrupt", "invalid_role"
    if not isinstance(text, str):
        return "corrupt", "invalid_turn_text"
    attachments = row["attachments"] if "attachments" in columns else "[]"
    if not _valid_attachments(attachments):
        return "corrupt", "invalid_attachments"
    parsed_attachments = json.loads(attachments or "[]")
    if not text.strip() and not parsed_attachments:
        return "unknown", "empty_turn"
    return None, None


def _validate_quality(row, columns):
    required = {"day", "metric", "count"}
    if not required <= columns:
        return "corrupt", "missing_quality_columns"
    day = row["day"]
    metric = row["metric"]
    count = row["count"]
    if (
        not isinstance(day, str)
        or not day.strip()
        or not isinstance(metric, str)
        or not metric.strip()
    ):
        return "corrupt", "invalid_quality_row"
    if not _is_non_negative_int(count):
        return "corrupt", "invalid_quality_count"
    if count == 0:
        return "unknown", "zero_quality_count"
    return None, None


def _validate_usage(row, columns):
    required = {
        "usage_date",
        "attempts",
        "prompt_tokens",
        "completion_tokens",
    }
    if not required <= columns:
        return "corrupt", "missing_usage_columns"
    usage_date = row["usage_date"]
    values = (
        row["attempts"],
        row["prompt_tokens"],
        row["completion_tokens"],
    )
    if not isinstance(usage_date, str) or not usage_date.strip():
        return "corrupt", "invalid_usage_row"
    if not all(_is_non_negative_int(value) for value in values):
        return "corrupt", "invalid_usage_row"
    if not any(values):
        return "unknown", "zero_usage_row"
    return None, None


def _validate_payload(table, row, columns):
    if table == "conversation_summaries":
        return _validate_summary(row, columns)
    if table == "summary_inputs":
        return _validate_summary_input(row, columns)
    if table == "conversation_turns":
        return _validate_turn(row, columns)
    if table == "memory_quality":
        return _validate_quality(row, columns)
    if table == "memory_maintenance_usage":
        return _validate_usage(row, columns)
    return "corrupt", "unknown_table"


def _classify_candidate(table, row, columns):
    scope_type = row["scope_type"]
    scope_id = row["scope_id"]
    bot_id = row["bot_id"]
    display_bot = _safe_id(bot_id)
    display_scope = _safe_id(scope_id)
    if scope_type != "group":
        return {
            "bot_id": display_bot,
            "scope_id": display_scope,
            "_bot_key": None,
            "legacy_group_id": None,
            "legacy_user_id": None,
            "status": "unknown",
            "reason": "unexpected_scope_type",
        }
    if not isinstance(scope_id, str):
        return {
            "bot_id": display_bot,
            "scope_id": display_scope,
            "_bot_key": None,
            "legacy_group_id": None,
            "legacy_user_id": None,
            "status": "corrupt",
            "reason": "scope_id_not_text",
        }
    match = _LEGACY_SCOPE.fullmatch(scope_id)
    if not match:
        return {
            "bot_id": display_bot,
            "scope_id": display_scope,
            "_bot_key": None,
            "legacy_group_id": None,
            "legacy_user_id": None,
            "status": "unknown",
            "reason": "invalid_legacy_scope",
        }
    group_id, user_id = match.groups()
    bot_key = bot_id if isinstance(bot_id, str) and bot_id.strip() == bot_id else None
    status, reason = _validate_payload(table, row, columns)
    if bot_key is None:
        status, reason = "corrupt", "invalid_bot_id"
    elif status is None:
        status, reason = "migratable", "safe_to_map_to_group_scope"
    return {
        "bot_id": display_bot,
        "scope_id": display_scope,
        "_bot_key": bot_key,
        "legacy_group_id": group_id,
        "legacy_user_id": user_id,
        "status": status,
        "reason": reason,
    }


def _query_fields(columns, fields):
    expressions = []
    for field in fields:
        if field in columns:
            expressions.append(_quote_identifier(field))
        else:
            expressions.append(f"NULL AS {_quote_identifier(field)}")
    return ", ".join(expressions)


def inventory_legacy_memory(db_path=DEFAULT_MEMORY_DB_PATH, *, include_findings=True):
    """只读扫描记忆库中的旧式 ``group/群号:用户`` scope 行。

    返回结构化 dry-run 结果，包含全局和分表的状态计数、原因分布、受影响
    机器人/群/用户，以及可选的逐行定位信息。函数不会输出摘要、输入或对话正文。
    """

    path = Path(db_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"memory database not found: {path}")
    uri = path.resolve().as_uri() + "?mode=ro"
    candidates = []
    target_keys = set()
    table_reports = {}
    warnings = []

    with closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        existing_tables = {
            str(row["name"])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }

        for table in SCOPED_TABLES:
            report = {
                "present": table in existing_tables,
                "legacy_rows": 0,
                "migratable": 0,
                "conflict": 0,
                "unknown": 0,
                "corrupt": 0,
                "existing_group_rows": 0,
                "affected_user_count": 0,
                "reasons": {},
            }
            table_reports[table] = report
            if table not in existing_tables:
                warnings.append(f"missing_table:{table}")
                continue

            columns = {
                str(row["name"])
                for row in conn.execute(
                    f"PRAGMA table_info({_quote_identifier(table)})"
                )
            }
            required_scope = {"bot_id", "scope_type", "scope_id"}
            if not required_scope <= columns:
                report["error"] = "missing_scope_columns"
                warnings.append(f"missing_scope_columns:{table}")
                continue

            try:
                target_rows = conn.execute(
                    f"""
                    SELECT bot_id, scope_id
                    FROM {_quote_identifier(table)}
                    WHERE scope_type = 'group'
                      AND scope_id IS NOT NULL
                      AND instr(CAST(scope_id AS TEXT), ':') = 0
                    """
                ).fetchall()
                for row in target_rows:
                    bot_id = _safe_id(row["bot_id"])
                    scope_id = _safe_id(row["scope_id"])
                    if bot_id is not None and scope_id is not None:
                        target_keys.add((bot_id, scope_id))
                report["existing_group_rows"] = len(target_rows)

                fields = _TABLE_FIELDS[table]
                select_fields = _query_fields(columns, fields)
                legacy_rows = conn.execute(
                    f"""
                    SELECT {select_fields}
                    FROM {_quote_identifier(table)}
                    WHERE scope_type = 'group'
                      AND scope_id IS NOT NULL
                      AND instr(CAST(scope_id AS TEXT), ':') > 0
                    """
                ).fetchall()
            except sqlite3.DatabaseError as exc:
                report["error"] = f"scan_failed:{type(exc).__name__}"
                warnings.append(f"scan_failed:{table}:{type(exc).__name__}")
                continue

            for row in legacy_rows:
                candidate = _classify_candidate(table, row, columns)
                candidate["table"] = table
                candidate["row_id"] = _safe_id(row["id"]) if "id" in fields else None
                candidates.append(candidate)

    legacy_users_by_group = defaultdict(set)
    users = set()
    groups = set()
    bots = set()
    for candidate in candidates:
        if candidate["bot_id"] is not None:
            bots.add(candidate["bot_id"])
        if candidate["legacy_group_id"] is not None:
            groups.add(candidate["legacy_group_id"])
        if candidate["legacy_user_id"] is not None:
            users.add(candidate["legacy_user_id"])
        if (
            candidate["_bot_key"] is not None
            and candidate["legacy_group_id"] is not None
            and candidate["legacy_user_id"] is not None
        ):
            legacy_users_by_group[
                (candidate["_bot_key"], candidate["legacy_group_id"])
            ].add(candidate["legacy_user_id"])

    for candidate in candidates:
        if candidate["status"] != "migratable":
            continue
        key = (candidate["_bot_key"], candidate["legacy_group_id"])
        if key in target_keys:
            candidate["status"] = "conflict"
            candidate["reason"] = "target_scope_exists"
        elif len(legacy_users_by_group.get(key, ())) > 1:
            candidate["status"] = "conflict"
            candidate["reason"] = "multiple_legacy_users"

    status_counts = Counter()
    reasons_by_table = defaultdict(Counter)
    users_by_table = defaultdict(set)
    for candidate in candidates:
        status_counts[candidate["status"]] += 1
        reasons_by_table[candidate["table"]][candidate["reason"]] += 1
        if candidate["legacy_user_id"] is not None:
            users_by_table[candidate["table"]].add(candidate["legacy_user_id"])

    for table in SCOPED_TABLES:
        if "error" in table_reports[table]:
            continue
        table_rows = [item for item in candidates if item["table"] == table]
        report = table_reports[table]
        report["legacy_rows"] = len(table_rows)
        for status in STATUSES:
            report[status] = sum(1 for item in table_rows if item["status"] == status)
        report["affected_user_count"] = len(users_by_table[table])
        report["reasons"] = dict(sorted(reasons_by_table[table].items()))

    findings = []
    if include_findings:
        ordered = sorted(
            candidates,
            key=lambda item: (
                SCOPED_TABLES.index(item["table"]),
                _id_sort_key(item["bot_id"]),
                _id_sort_key(item["legacy_group_id"]),
                _id_sort_key(item["legacy_user_id"]),
                item["scope_id"] or "",
                item["reason"],
            ),
        )
        for candidate in ordered:
            finding = {
                "table": candidate["table"],
                "status": candidate["status"],
                "reason": candidate["reason"],
                "bot_id": candidate["bot_id"],
                "scope_type": "group",
                "scope_id": candidate["scope_id"],
                "legacy_group_id": candidate["legacy_group_id"],
                "legacy_user_id": candidate["legacy_user_id"],
                "row_id": candidate["row_id"],
            }
            if candidate["legacy_group_id"] is not None:
                finding["target_scope"] = {
                    "type": "group",
                    "id": candidate["legacy_group_id"],
                }
            else:
                finding["target_scope"] = None
            findings.append(finding)

    result = {
        "dry_run": True,
        "read_only": True,
        "db_path": str(path.resolve()),
        "summary": {
            "legacy_rows": len(candidates),
            **{status: status_counts[status] for status in STATUSES},
            "affected_user_count": len(users),
            "affected_group_count": len(groups),
            "affected_bot_count": len(bots),
            "unattributed_rows": sum(
                1 for item in candidates if item["legacy_user_id"] is None
            ),
        },
        "affected": {
            "users": sorted(users, key=_id_sort_key),
            "groups": sorted(groups, key=_id_sort_key),
            "bots": sorted(bots),
        },
        "by_table": table_reports,
        "missing_tables": [
            table for table in SCOPED_TABLES if not table_reports[table]["present"]
        ],
        "warnings": warnings,
    }
    if include_findings:
        result["findings"] = findings
    return result


dry_run_legacy_memory_migration = inventory_legacy_memory


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="只读盘点旧式 群号:用户 记忆 scope；不修改数据库。",
    )
    parser.add_argument(
        "db_path",
        nargs="?",
        default=str(DEFAULT_MEMORY_DB_PATH),
        help="memory.db 路径，默认 data/ai_memory/memory.db",
    )
    parser.add_argument(
        "--no-findings",
        action="store_true",
        help="不输出逐行定位信息，只输出统计与受影响标识",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="输出单行 JSON",
    )
    args = parser.parse_args(argv)
    result = inventory_legacy_memory(
        args.db_path,
        include_findings=not args.no_findings,
    )
    print(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=None if args.compact else 2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "DEFAULT_MEMORY_DB_PATH",
    "SCOPED_TABLES",
    "dry_run_legacy_memory_migration",
    "inventory_legacy_memory",
    "main",
]
