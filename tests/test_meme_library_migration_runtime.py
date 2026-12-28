import hashlib
import io
import json
from pathlib import Path
import sqlite3

from PIL import Image, ImageDraw, ImageFont

from src.services._meme_library import migration
from src.services._meme_library.store import (
    FINGERPRINT_VERSION,
    is_current_fingerprint,
)


def _scene_image(*, text="HAHA", shape_color=(220, 60, 60)):
    image = Image.new("RGB", (480, 320), (242, 238, 228))
    width, height = image.size
    draw = ImageDraw.Draw(image)
    draw.rectangle((18, 18, width - 19, height - 19), outline=(24, 28, 34), width=5)
    draw.rectangle((25, 25, width - 26, height - 26), fill=(242, 238, 228))
    draw.ellipse((width - 115, 38, width - 45, 108), fill=shape_color)
    draw.polygon(
        [(52, height - 75), (150, height - 145), (130, height - 55)],
        fill=(40, 108, 182),
    )
    draw.text(
        (76, height // 2 - 22),
        text,
        fill=(12, 12, 12),
        font=ImageFont.load_default(size=38),
    )
    return image


def _encode(image, format_name="PNG", *, quality=85):
    buffer = io.BytesIO()
    kwargs = {"quality": quality} if format_name in {"JPEG", "WEBP"} else {}
    image.save(buffer, format=format_name, **kwargs)
    return buffer.getvalue()


def _digest(payload):
    return hashlib.sha256(payload).hexdigest()


def _create_legacy_library(tmp_path):
    root = tmp_path / "123"
    media_dir = root / "media"
    media_dir.mkdir(parents=True)
    db_path = root / "library.sqlite3"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE meme_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                relative_path TEXT NOT NULL,
                media_type TEXT NOT NULL,
                category TEXT NOT NULL,
                caption TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '[]',
                file_size INTEGER NOT NULL,
                source_user_id INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL,
                usage_context TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        original = _encode(_scene_image(text="HAHA"))
        compressed = _encode(_scene_image(text="HAHA"), "JPEG", quality=45)
        different_text = _encode(_scene_image(text="HEHE"))
        corrupt = b"not-an-image"
        files = {
            "original.png": original,
            "compressed.jpg": compressed,
            "different.png": different_text,
            "exact-original.png": original,
            "exact-different.png": different_text,
            "corrupt.gif": corrupt,
        }
        for name, payload in files.items():
            (media_dir / name).write_bytes(payload)

        rows = [
            (123, _digest(original), "original.png", "png"),
            (123, _digest(compressed), "compressed.jpg", "jpeg"),
            (123, _digest(different_text), "different.png", "png"),
            (123, _digest(original), "exact-original.png", "png"),
            (123, _digest(b"missing"), "missing.png", "png"),
            (123, _digest(corrupt), "corrupt.gif", "gif"),
            (123, _digest(different_text), "exact-different.png", "png"),
        ]
        for group_id, digest, relative_path, media_type in rows:
            size = len((media_dir / relative_path).read_bytes()) if (media_dir / relative_path).exists() else 1
            conn.execute(
                """
                INSERT INTO meme_items (
                    group_id, sha256, relative_path, media_type,
                    category, file_size, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    group_id,
                    digest,
                    relative_path,
                    media_type,
                    "反应",
                    size,
                    1.0,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    return db_path, media_dir


def _schema_snapshot(db_path):
    conn = sqlite3.connect(db_path)
    try:
        return [
            row[1]
            for row in conn.execute("PRAGMA table_info(meme_items)")
        ]
    finally:
        conn.close()


def _media_snapshot(media_dir):
    return {
        path.name: (path.stat().st_size, _digest(path.read_bytes()))
        for path in sorted(media_dir.iterdir())
    }


def test_migration_dry_run_reports_duplicates_without_modifying_database(
    tmp_path,
    capsys,
):
    db_path, media_dir = _create_legacy_library(tmp_path)
    before_db = db_path.read_bytes()
    before_mtime = db_path.stat().st_mtime_ns
    before_columns = _schema_snapshot(db_path)
    before_media = _media_snapshot(media_dir)
    before_names = sorted(path.name for path in db_path.parent.iterdir())

    result = migration.inventory_meme_library(db_path)

    assert result["dry_run"] is True
    assert result["read_only"] is True
    assert result["applied"] is False
    assert result["fingerprint_version"] == FINGERPRINT_VERSION
    assert result["summary"] == {
        "rows": 7,
        "current": 0,
        "needs_update": 5,
        "updated": 0,
        "unusable": 2,
        "duplicate_groups": 2,
        "duplicate_rows": 5,
        "redundant_duplicate_rows": 3,
        "database_rows_deleted": 0,
        "media_files_deleted": 0,
    }
    assert result["existing_versions"] == {"0": 7}
    assert result["columns_added"] == []
    assert [
        (item["canonical_id"], item["kind"], item["resolution"])
        for item in result["duplicates"]
    ] == [
        (1, "perceptual", "report_only_no_delete"),
        (3, "exact", "report_only_no_delete"),
    ]
    assert result["duplicates"][0]["ids"] == [1, 2, 4]
    assert result["duplicates"][1]["ids"] == [3, 7]
    findings = {item["id"]: item["status"] for item in result["findings"]}
    assert findings[1] == "would_update"
    assert findings[5] == "missing_file"
    assert findings[6] == "unreadable"

    assert _schema_snapshot(db_path) == before_columns
    assert db_path.read_bytes() == before_db
    assert db_path.stat().st_mtime_ns == before_mtime
    assert _media_snapshot(media_dir) == before_media
    assert sorted(path.name for path in db_path.parent.iterdir()) == before_names
    assert "fingerprint_version" not in _schema_snapshot(db_path)
    assert set(_media_snapshot(media_dir)) == set(before_media)

    assert migration.main([
        str(db_path),
        "--no-findings",
        "--compact",
    ]) == 0
    cli_result = json.loads(capsys.readouterr().out)
    assert cli_result["dry_run"] is True
    assert cli_result["summary"]["rows"] == 7
    assert "findings" not in cli_result
    assert db_path.read_bytes() == before_db
    assert _schema_snapshot(db_path) == before_columns
    assert sorted(path.name for path in db_path.parent.iterdir()) == before_names


def test_migration_apply_is_atomic_idempotent_and_never_deletes(tmp_path, capsys):
    db_path, media_dir = _create_legacy_library(tmp_path)
    before_media = _media_snapshot(media_dir)

    assert migration.main([
        str(db_path),
        "--apply",
        "--compact",
    ]) == 0
    first = json.loads(capsys.readouterr().out)

    assert first["dry_run"] is False
    assert first["read_only"] is False
    assert first["applied"] is True
    assert first["columns_added"] == ["fingerprint_version", "fingerprint"]
    assert first["summary"] == {
        "rows": 7,
        "current": 0,
        "needs_update": 5,
        "updated": 5,
        "unusable": 2,
        "duplicate_groups": 2,
        "duplicate_rows": 5,
        "redundant_duplicate_rows": 3,
        "database_rows_deleted": 0,
        "media_files_deleted": 0,
    }
    assert first["duplicates"] == [
        {
            "kind": "perceptual",
            "group_id": 123,
            "canonical_id": 1,
            "duplicate_ids": [2, 4],
            "ids": [1, 2, 4],
            "resolution": "report_only_no_delete",
            "sha256": "",
        },
        {
            "kind": "exact",
            "group_id": 123,
            "canonical_id": 3,
            "duplicate_ids": [7],
            "ids": [3, 7],
            "resolution": "report_only_no_delete",
            "sha256": _digest(_encode(_scene_image(text="HEHE"))),
        },
    ]
    columns = _schema_snapshot(db_path)
    assert "fingerprint_version" in columns
    assert "fingerprint" in columns
    assert _media_snapshot(media_dir) == before_media

    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT id, fingerprint_version, fingerprint
            FROM meme_items
            ORDER BY id ASC
            """
        ).fetchall()
        assert len(rows) == 7
        for item_id, version, encoded in rows:
            if item_id in {5, 6}:
                assert version == 0
                assert encoded == ""
                continue
            assert version == FINGERPRINT_VERSION
            fingerprint = json.loads(encoded)
            assert fingerprint["version"] == FINGERPRINT_VERSION
            assert is_current_fingerprint(fingerprint)
    finally:
        conn.close()

    after_first_db = db_path.read_bytes()
    second = migration.migrate_meme_library(db_path, apply=True)
    assert second["summary"] == {
        "rows": 7,
        "current": 5,
        "needs_update": 0,
        "updated": 0,
        "unusable": 2,
        "duplicate_groups": 2,
        "duplicate_rows": 5,
        "redundant_duplicate_rows": 3,
        "database_rows_deleted": 0,
        "media_files_deleted": 0,
    }
    assert second["columns_added"] == []
    assert second["duplicates"] == first["duplicates"]
    second_findings = {item["id"]: item for item in second["findings"]}
    for item_id in (1, 2, 3, 4, 7):
        assert second_findings[item_id] == {
            "id": item_id,
            "group_id": 123,
            "status": "current",
            "reason": "current_fingerprint",
            "previous_version": FINGERPRINT_VERSION,
            "target_version": FINGERPRINT_VERSION,
        }
    assert second_findings[5]["status"] == "missing_file"
    assert second_findings[6]["status"] == "unreadable"
    assert db_path.read_bytes() == after_first_db
    assert _media_snapshot(media_dir) == before_media

    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            """
            UPDATE meme_items
            SET fingerprint_version = ?, fingerprint = ?
            WHERE id = 1
            """,
            (
                FINGERPRINT_VERSION,
                json.dumps({"version": "corrupt", "kind": "static"}),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    repaired = migration.migrate_meme_library(db_path, apply=True)
    assert repaired["summary"]["updated"] == 1
    assert repaired["summary"]["current"] == 4
    assert repaired["duplicates"] == first["duplicates"]
    repaired_findings = {item["id"]: item for item in repaired["findings"]}
    assert repaired_findings[1]["status"] == "updated"
    assert repaired_findings[1]["reason"] == "fingerprint_backfill"
    assert _media_snapshot(media_dir) == before_media
