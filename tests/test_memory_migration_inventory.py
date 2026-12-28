import json
from pathlib import Path
import sqlite3

from src.services._memory import migration


def _create_memory_db(path, *, current_columns=True):
    conn = sqlite3.connect(path)
    extra_summary = (
        ", importance TEXT NOT NULL DEFAULT 'ordinary', expires_at TEXT NOT NULL DEFAULT ''"
        if current_columns
        else ""
    )
    attachments = (
        ", attachments TEXT NOT NULL DEFAULT '[]'"
        if current_columns
        else ""
    )
    conn.executescript(
        f"""
        CREATE TABLE conversation_summaries (
            bot_id TEXT NOT NULL,
            scope_type TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            summary TEXT NOT NULL,
            boundary TEXT NOT NULL DEFAULT '',
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            {extra_summary},
            PRIMARY KEY(bot_id, scope_type, scope_id)
        );
        CREATE TABLE memory_quality (
            bot_id TEXT NOT NULL,
            day TEXT NOT NULL,
            scope_type TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            metric TEXT NOT NULL,
            count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(bot_id, day, scope_type, scope_id, metric)
        );
        CREATE TABLE memory_maintenance_usage (
            bot_id TEXT NOT NULL,
            usage_date TEXT NOT NULL,
            scope_type TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            attempts INTEGER NOT NULL DEFAULT 0,
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(bot_id, usage_date, scope_type, scope_id)
        );
        CREATE TABLE summary_inputs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bot_id TEXT NOT NULL,
            scope_type TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            message_id TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            reply TEXT NOT NULL DEFAULT '',
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE conversation_turns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            bot_id TEXT NOT NULL,
            scope_type TEXT NOT NULL,
            scope_id TEXT NOT NULL,
            role TEXT NOT NULL,
            text TEXT NOT NULL DEFAULT '',
            message_id INTEGER NOT NULL DEFAULT 0
            {attachments},
            created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    return conn


def _schema_snapshot(path):
    conn = sqlite3.connect(path)
    try:
        tables = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
        columns = {}
        for (name, _sql) in tables:
            columns[name] = [
                row[1]
                for row in conn.execute(f'PRAGMA table_info("{name}")')
            ]
        return tables, columns
    finally:
        conn.close()


def test_inventory_classifies_legacy_rows_without_modifying_database(tmp_path):
    db_path = tmp_path / "memory.db"
    conn = _create_memory_db(db_path)
    try:
        conn.executemany(
            """
            INSERT INTO conversation_summaries
                (bot_id, scope_type, scope_id, summary, boundary, importance, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("99", "group", "100:1", "旧摘要", "10", "ordinary", ""),
                ("99", "group", "200:2", "待迁移摘要", "11", "ordinary", ""),
                ("99", "group", "200", "", "", "ordinary", ""),
                ("99", "group", "300:3", "用户三摘要", "", "ordinary", ""),
                ("99", "group", "300:4", "用户四摘要", "", "ordinary", ""),
                ("99", "group", "400:5", "", "", "ordinary", ""),
                ("99", "group", "500:6", "边界损坏", "[10", "ordinary", ""),
            ],
        )
        conn.executemany(
            """
            INSERT INTO summary_inputs
                (bot_id, scope_type, scope_id, message_id, text, reply)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                ("99", "group", "100:1", "10", "你好", "回复"),
                ("99", "group", "401:bad", "11", "坏范围", "回复"),
            ],
        )
        conn.executemany(
            """
            INSERT INTO conversation_turns
                (bot_id, scope_type, scope_id, role, text, message_id, attachments)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("99", "group", "100:1", "user", "你好", 10, "[]"),
                ("99", "group", "501:7", "user", "附件损坏", 11, "{bad"),
            ],
        )
        conn.executemany(
            """
            INSERT INTO memory_quality
                (bot_id, day, scope_type, scope_id, metric, count)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                ("99", "2026-12-01", "group", "100:1", "retrieval", 2),
                ("99", "2026-12-01", "group", "502:8", "retrieval", -1),
            ],
        )
        conn.execute(
            """
            INSERT INTO memory_maintenance_usage
                (bot_id, usage_date, scope_type, scope_id, attempts, prompt_tokens, completion_tokens)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("99", "2026-12-01", "group", "100:1", 1, 10, 5),
        )
        conn.commit()
    finally:
        conn.close()

    before_bytes = db_path.read_bytes()
    before_mtime = db_path.stat().st_mtime_ns
    before_files = sorted(item.name for item in tmp_path.iterdir())

    result = migration.inventory_legacy_memory(db_path)

    assert result["dry_run"] is True
    assert result["read_only"] is True
    assert result["summary"] == {
        "legacy_rows": 13,
        "migratable": 5,
        "conflict": 3,
        "unknown": 2,
        "corrupt": 3,
        "affected_user_count": 8,
        "affected_group_count": 7,
        "affected_bot_count": 1,
        "unattributed_rows": 1,
    }
    assert result["affected"]["users"] == [
        "1", "2", "3", "4", "5", "6", "7", "8",
    ]
    assert result["affected"]["groups"] == [
        "100",
        "200",
        "300",
        "400",
        "500",
        "501",
        "502",
    ]
    assert result["by_table"]["conversation_summaries"]["existing_group_rows"] == 1
    assert result["by_table"]["conversation_summaries"]["migratable"] == 1
    assert result["by_table"]["conversation_summaries"]["conflict"] == 3
    assert result["by_table"]["conversation_summaries"]["unknown"] == 1
    assert result["by_table"]["conversation_summaries"]["corrupt"] == 1

    findings = result["findings"]
    by_scope = {
        (item["table"], item["scope_id"]): item
        for item in findings
        if item["scope_id"] is not None
    }
    assert by_scope[("conversation_summaries", "100:1")]["status"] == "migratable"
    assert by_scope[("conversation_summaries", "200:2")]["reason"] == "target_scope_exists"
    assert by_scope[("conversation_summaries", "300:3")]["reason"] == "multiple_legacy_users"
    assert by_scope[("conversation_summaries", "300:4")]["status"] == "conflict"
    assert by_scope[("conversation_summaries", "400:5")]["reason"] == "empty_summary"
    assert by_scope[("conversation_summaries", "500:6")]["reason"] == "invalid_boundary"
    assert by_scope[("summary_inputs", "401:bad")]["reason"] == "invalid_legacy_scope"
    assert by_scope[("conversation_turns", "501:7")]["reason"] == "invalid_attachments"
    assert by_scope[("memory_quality", "502:8")]["reason"] == "invalid_quality_count"

    encoded = json.dumps(result, ensure_ascii=False)
    for private_text in ("旧摘要", "待迁移摘要", "用户三摘要", "你好", "回复", "边界损坏"):
        assert private_text not in encoded

    assert db_path.read_bytes() == before_bytes
    assert db_path.stat().st_mtime_ns == before_mtime
    assert sorted(item.name for item in tmp_path.iterdir()) == before_files


def test_inventory_does_not_add_columns_to_legacy_schema(tmp_path):
    db_path = tmp_path / "legacy.db"
    conn = _create_memory_db(db_path, current_columns=False)
    try:
        conn.execute(
            """
            INSERT INTO conversation_summaries
                (bot_id, scope_type, scope_id, summary, boundary)
            VALUES (?, ?, ?, ?, ?)
            """,
            ("99", "group", "123:7", "旧格式摘要", "5"),
        )
        conn.execute(
            """
            INSERT INTO conversation_turns
                (bot_id, scope_type, scope_id, role, text, message_id)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            ("99", "group", "123:7", "user", "旧轮次", 5),
        )
        conn.commit()
    finally:
        conn.close()

    before_bytes = db_path.read_bytes()
    before_schema = _schema_snapshot(db_path)

    result = migration.inventory_legacy_memory(db_path)

    assert result["summary"]["legacy_rows"] == 2
    assert result["summary"]["migratable"] == 2
    assert result["affected"]["users"] == ["7"]
    assert db_path.read_bytes() == before_bytes
    assert _schema_snapshot(db_path) == before_schema
    summary_columns = before_schema[1]["conversation_summaries"]
    turn_columns = before_schema[1]["conversation_turns"]
    assert "importance" not in summary_columns
    assert "expires_at" not in summary_columns
    assert "attachments" not in turn_columns


def test_inventory_detects_conflicts_across_tables(tmp_path):
    db_path = tmp_path / "conflicts.db"
    conn = _create_memory_db(db_path)
    try:
        conn.executemany(
            """
            INSERT INTO conversation_summaries
                (bot_id, scope_type, scope_id, summary, boundary, importance, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                ("99", "group", "321:7", "旧摘要", "", "ordinary", ""),
                ("99", "group", "322:7", "旧摘要二", "", "ordinary", ""),
            ],
        )
        conn.executemany(
            """
            INSERT INTO summary_inputs
                (bot_id, scope_type, scope_id, message_id, text, reply)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            [
                ("99", "group", "321", "1", "新共享输入", "回复"),
                ("99", "group", "322:8", "2", "另一用户输入", "回复"),
            ],
        )
        conn.commit()
    finally:
        conn.close()

    result = migration.inventory_legacy_memory(db_path)

    assert result["summary"]["legacy_rows"] == 3
    assert result["summary"]["conflict"] == 3
    assert result["summary"]["migratable"] == 0
    reasons = {
        (item["table"], item["scope_id"]): item["reason"]
        for item in result["findings"]
    }
    assert reasons[("conversation_summaries", "321:7")] == "target_scope_exists"
    assert reasons[("conversation_summaries", "322:7")] == "multiple_legacy_users"
    assert reasons[("summary_inputs", "322:8")] == "multiple_legacy_users"


def test_inventory_handles_empty_database_and_cli_json(tmp_path, capsys):
    empty_path = tmp_path / "empty.db"
    sqlite3.connect(empty_path).close()

    empty = migration.inventory_legacy_memory(empty_path, include_findings=False)
    assert empty["summary"]["legacy_rows"] == 0
    assert empty["missing_tables"] == list(migration.SCOPED_TABLES)
    assert "findings" not in empty

    db_path = tmp_path / "cli.db"
    conn = _create_memory_db(db_path)
    try:
        conn.execute(
            """
            INSERT INTO conversation_summaries
                (bot_id, scope_type, scope_id, summary, boundary, importance, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            ("99", "group", "123:7", "旧摘要", "1", "ordinary", ""),
        )
        conn.commit()
    finally:
        conn.close()

    assert migration.main([str(db_path), "--no-findings", "--compact"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["dry_run"] is True
    assert output["summary"]["legacy_rows"] == 1
    assert "findings" not in output
