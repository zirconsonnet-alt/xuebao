"""表情库感知指纹的只读盘点与显式原地迁移。

默认只读扫描，不创建表、不补列、不写入数据库。只有传入 ``--apply`` 时
才会在单个事务中补充指纹列并写入缺失/过期指纹。迁移不会删除数据库中的
重复条目，也不会删除任何原图文件；感知重复只进入报告供人工复核。
"""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .store import (
    FINGERPRINT_VERSION,
    compute_image_fingerprint,
    fingerprints_match,
    is_current_fingerprint,
)


_FINGERPRINT_COLUMNS = {
    "fingerprint_version": "INTEGER NOT NULL DEFAULT 0",
    "fingerprint": "TEXT NOT NULL DEFAULT ''",
}


def _quote_identifier(value):
    return '"' + str(value).replace('"', '""') + '"'


def _decode_fingerprint(value):
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(str(value or "{}"))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _table_columns(conn, table):
    return {
        str(row["name"])
        for row in conn.execute(
            f"PRAGMA table_info({_quote_identifier(table)})"
        )
    }


def _table_exists(conn, table):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (str(table),),
    ).fetchone() is not None


def _row_query(columns):
    expressions = []
    fields = (
        ("id", None),
        ("group_id", "0"),
        ("sha256", "''"),
        ("relative_path", "''"),
        ("fingerprint_version", "0"),
        ("fingerprint", "''"),
    )
    for name, default in fields:
        if name in columns:
            expressions.append(_quote_identifier(name))
        elif name == "id":
            raise ValueError("meme_items 缺少 id 列")
        else:
            expressions.append(
                f"{default} AS {_quote_identifier(name)}"
            )
    return "SELECT " + ", ".join(expressions) + " FROM meme_items ORDER BY id ASC"


def _safe_row_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def _scan_rows(conn, db_path, *, apply):
    columns = _table_columns(conn, "meme_items")
    if "relative_path" not in columns:
        raise ValueError("meme_items 缺少 relative_path 列")
    rows = conn.execute(_row_query(columns)).fetchall()
    media_dir = Path(db_path).resolve().parent / "media"
    findings = []
    updates = []
    records = []
    status_counts = Counter()
    version_counts = Counter()

    for row in rows:
        item_id = _safe_row_int(row["id"])
        group_id = _safe_row_int(row["group_id"])
        sha256 = str(row["sha256"] or "")
        relative_path = str(row["relative_path"] or "")
        previous_version = _safe_row_int(row["fingerprint_version"])
        version_counts[previous_version] += 1
        stored = _decode_fingerprint(row["fingerprint"])
        stored_valid = (
            previous_version == FINGERPRINT_VERSION
            and is_current_fingerprint(stored)
            and fingerprints_match(stored, stored)
        )
        path = media_dir / relative_path if relative_path else None
        status = ""
        reason = ""
        fingerprint = None

        if path is None:
            status, reason = "invalid_path", "empty_relative_path"
        elif not path.is_file():
            status, reason = "missing_file", "media_file_not_found"
        elif stored_valid:
            status, reason = "current", "current_fingerprint"
            fingerprint = stored
        else:
            try:
                image_bytes = path.read_bytes()
                computed = compute_image_fingerprint(image_bytes)
                if not is_current_fingerprint(computed):
                    raise ValueError("incomplete fingerprint")
            except (OSError, ValueError):
                status, reason = "unreadable", "media_or_image_unreadable"
            except Exception as exc:
                status = "unreadable"
                reason = f"fingerprint_failed:{type(exc).__name__}"
            else:
                fingerprint = computed
                status = "updated" if apply else "would_update"
                reason = "fingerprint_backfill"
                updates.append({
                    "id": item_id,
                    "group_id": group_id,
                    "version": FINGERPRINT_VERSION,
                    "encoded": json.dumps(
                        computed,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                })

        status_counts[status] += 1
        record = {
            "id": item_id,
            "group_id": group_id,
            "sha256": sha256,
            "fingerprint": fingerprint,
        }
        records.append(record)
        findings.append({
            "id": item_id,
            "group_id": group_id,
            "status": status,
            "reason": reason,
            "previous_version": previous_version,
            "target_version": (
                FINGERPRINT_VERSION
                if fingerprint is not None
                else previous_version
            ),
        })

    return rows, findings, updates, records, status_counts, version_counts


def _duplicate_clusters(records):
    parent = {}

    def find(item_id):
        parent.setdefault(item_id, item_id)
        while parent[item_id] != item_id:
            parent[item_id] = parent[parent[item_id]]
            item_id = parent[item_id]
        return item_id

    def union(left, right):
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    by_group = defaultdict(list)
    for record in records:
        find(record["id"])
        by_group[record["group_id"]].append(record)

    for group_records in by_group.values():
        by_digest = defaultdict(list)
        for record in group_records:
            if record["sha256"]:
                by_digest[record["sha256"]].append(record["id"])
        for ids in by_digest.values():
            for item_id in ids[1:]:
                union(ids[0], item_id)

        fingerprinted = [
            record for record in group_records
            if isinstance(record["fingerprint"], dict)
            and record["fingerprint"]
        ]
        for left_index, left in enumerate(fingerprinted):
            for right in fingerprinted[left_index + 1:]:
                if fingerprints_match(left["fingerprint"], right["fingerprint"]):
                    union(left["id"], right["id"])

    components = defaultdict(list)
    record_by_id = {record["id"]: record for record in records}
    for record in records:
        components[find(record["id"])].append(record)

    clusters = []
    for members in components.values():
        if len(members) < 2:
            continue
        ids = sorted(record["id"] for record in members)
        digests = {
            record_by_id[item_id]["sha256"]
            for item_id in ids
            if record_by_id[item_id]["sha256"]
        }
        kind = "exact" if len(digests) == 1 else "perceptual"
        clusters.append({
            "kind": kind,
            "group_id": members[0]["group_id"],
            "canonical_id": ids[0],
            "duplicate_ids": ids[1:],
            "ids": ids,
            "resolution": "report_only_no_delete",
            "sha256": next(iter(digests)) if kind == "exact" else "",
        })
    clusters.sort(key=lambda item: (item["group_id"], item["canonical_id"]))
    return clusters


def migrate_meme_library(
    db_path,
    *,
    apply=False,
    include_findings=True,
):
    """盘点或迁移单个群表情库。

    ``apply=False`` 时数据库以只读 URI 打开。``apply=True`` 只在事务中补列
    并回填指纹；不会删除重复行或媒体文件。重复聚类每次按同一顺序报告，
    因此重复执行结果稳定且幂等。
    """
    path = Path(db_path).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"meme library database not found: {path}")
    resolved = path.resolve()
    added_columns = []

    if apply:
        with closing(sqlite3.connect(str(resolved), timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 10000")
            conn.execute("BEGIN IMMEDIATE")
            try:
                if not _table_exists(conn, "meme_items"):
                    raise ValueError("meme_items table not found")
                columns = _table_columns(conn, "meme_items")
                for name, definition in _FINGERPRINT_COLUMNS.items():
                    if name not in columns:
                        conn.execute(
                            f"ALTER TABLE meme_items ADD COLUMN "
                            f"{_quote_identifier(name)} {definition}"
                        )
                        added_columns.append(name)
                (
                    rows,
                    findings,
                    updates,
                    records,
                    status_counts,
                    version_counts,
                ) = _scan_rows(conn, resolved, apply=True)
                for update in updates:
                    conn.execute(
                        """
                        UPDATE meme_items
                        SET fingerprint_version = ?, fingerprint = ?
                        WHERE id = ?
                        """,
                        (
                            int(update["version"]),
                            update["encoded"],
                            int(update["id"]),
                        ),
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
    else:
        uri = resolved.as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout = 10000")
            conn.execute("PRAGMA query_only = ON")
            if not _table_exists(conn, "meme_items"):
                raise ValueError("meme_items table not found")
            (
                rows,
                findings,
                updates,
                records,
                status_counts,
                version_counts,
            ) = _scan_rows(conn, resolved, apply=False)

    clusters = _duplicate_clusters(records)
    duplicate_rows = sum(len(cluster["ids"]) for cluster in clusters)
    summary = {
        "rows": len(rows),
        "current": int(status_counts.get("current", 0)),
        "needs_update": (
            len(updates)
            if apply
            else int(status_counts.get("would_update", 0))
        ),
        "updated": len(updates) if apply else 0,
        "unusable": sum(
            int(status_counts.get(status, 0))
            for status in ("missing_file", "unreadable", "invalid_path")
        ),
        "duplicate_groups": len(clusters),
        "duplicate_rows": duplicate_rows,
        "redundant_duplicate_rows": duplicate_rows - len(clusters),
        "database_rows_deleted": 0,
        "media_files_deleted": 0,
    }
    result = {
        "dry_run": not bool(apply),
        "read_only": not bool(apply),
        "applied": bool(apply),
        "db_path": str(resolved),
        "fingerprint_version": FINGERPRINT_VERSION,
        "columns_added": added_columns,
        "summary": summary,
        "existing_versions": {
            str(version): count
            for version, count in sorted(version_counts.items())
        },
        "status_counts": dict(sorted(status_counts.items())),
        "duplicates": clusters,
    }
    if include_findings:
        result["findings"] = findings
    return result


def inventory_meme_library(db_path, *, include_findings=True):
    return migrate_meme_library(
        db_path,
        apply=False,
        include_findings=include_findings,
    )


dry_run_meme_library_migration = inventory_meme_library


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "盘点或回填表情库感知指纹。默认只读 dry-run；"
            "只有显式 --apply 才写入数据库，且永不删除重复条目或原图。"
        ),
    )
    parser.add_argument(
        "db_path",
        help="单群表情库 library.sqlite3 路径",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="在单个事务中补列并回填指纹；重复执行幂等",
    )
    parser.add_argument(
        "--no-findings",
        action="store_true",
        help="只输出统计与重复分组，不输出逐行定位",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="输出单行 JSON",
    )
    args = parser.parse_args(argv)
    result = migrate_meme_library(
        args.db_path,
        apply=args.apply,
        include_findings=not args.no_findings,
    )
    print(json.dumps(result, ensure_ascii=False, indent=None if args.compact else 2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "dry_run_meme_library_migration",
    "inventory_meme_library",
    "main",
    "migrate_meme_library",
]
