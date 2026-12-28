from collections import Counter
import csv
import hashlib
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs" / "planning-artifacts"
GAME_MD = DOCS / "game-chat-decisions-20261117.md"
NATURAL_MD = DOCS / "natural-language-interaction-decisions-20261224.md"
ONLINE_MD = DOCS / "online-feedback-interaction-decisions-20261227.md"
LEDGER_MD = DOCS / "acceptance-evidence-ledger-20261228.md"
LEDGER_CSV = DOCS / "acceptance-evidence-ledger-20261228.csv"

ONLINE_270_LEVEL_HASH = (
    "646da62c7bcdb4d129f44fd21d019c01e33e9e83c4978a1654dd4b2f099ebd0f"
)
REQUIRED_COLUMNS = {
    "spec_id",
    "canonical_id",
    "status",
    "source_ref",
    "category_title",
    "linked_ids",
    "facet",
    "evidence",
    "level",
    "result",
    "residual",
}
LEVELS = {"已有基础", "本地实现", "隔离验证", "外部实测", "线上复核"}


def _padded(prefix, count, width=2):
    return {f"{prefix}{index:0{width}d}" for index in range(1, count + 1)}


def _read_csv_rows():
    with LEDGER_CSV.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        return reader.fieldnames or [], list(reader)


def _expected_ids():
    game_text = GAME_MD.read_text(encoding="utf-8")
    frozen_section = game_text.split("## 二、待确认事项", 1)[0]
    game_ids = set(re.findall(r"^### (F\d{2})：", frozen_section, re.MULTILINE))
    pending_ids = set(re.findall(r"^\| (P\d{2}) \|", game_text, re.MULTILINE))

    natural_text = NATURAL_MD.read_text(encoding="utf-8")
    d_section = natural_text.split("### 1.1", 1)[1].split("### 1.2", 1)[0]
    c_section = natural_text.split("### 1.2", 1)[1].split("### 1.3", 1)[0]
    s_section = natural_text.split("### 1.3", 1)[1].split("## 2.", 1)[0]
    v_section = natural_text.split("## 8.", 1)[1].split("## 附录 A", 1)[0]
    d_ids = set(re.findall(r"^\| (D\d{2}(?:-\d+)?) \|", d_section, re.MULTILINE))
    c_ids = set(re.findall(r"^\| (C\d{2}) \|", c_section, re.MULTILINE))
    s_ids = set(re.findall(r"^\| (S\d{2}) \|", s_section, re.MULTILINE))
    v_ids = set(re.findall(r"^\| (V\d{2}) \|", v_section, re.MULTILINE))

    online_text = ONLINE_MD.read_text(encoding="utf-8")
    online_decisions = set(
        re.findall(
            r"^\| ((?:B|TA|TB|TC|AR|M|VI|CO)\d{2})(?:\s|\|)",
            online_text,
            re.MULTILINE,
        )
    )
    online_scenarios = set(
        re.findall(r"^\| (R\d{2,3}) \|", online_text, re.MULTILINE)
    )
    return {
        "game": game_ids,
        "pending": pending_ids,
        "D": d_ids,
        "C": c_ids,
        "S": s_ids,
        "V": v_ids,
        "online_decisions": online_decisions,
        "online_scenarios": online_scenarios,
    }


def test_three_frozen_documents_and_ledger_cover_exact_ids():
    expected = _expected_ids()
    assert expected["game"] == _padded("F", 59)
    assert expected["pending"] == _padded("P", 20) - _padded("P", 16)
    assert expected["D"] == _padded("D", 17) | {"D10-1", "D10-2", "D14-1"}
    assert expected["C"] == _padded("C", 12)
    assert expected["S"] == _padded("S", 6)
    assert expected["V"] == _padded("V", 22)
    assert len(expected["online_decisions"]) == 110
    assert len(expected["online_scenarios"]) == 160

    fields, rows = _read_csv_rows()
    assert REQUIRED_COLUMNS <= set(fields)
    ids = [row["spec_id"] for row in rows]
    assert len(ids) == len(set(ids))
    assert len(rows) == 389
    assert set(ids) == (
        expected["game"]
        | expected["D"]
        | expected["C"]
        | expected["S"]
        | expected["V"]
        | expected["online_decisions"]
        | expected["online_scenarios"]
    )
    assert expected["pending"].isdisjoint(ids)
    assert all(row["level"] in LEVELS for row in rows)
    assert {row["level"] for row in rows} <= {"已有基础", "本地实现", "隔离验证"}


def test_ledger_columns_source_refs_and_override_relations_are_auditable():
    expected = _expected_ids()
    all_known = set().union(
        expected["game"],
        expected["D"],
        expected["C"],
        expected["S"],
        expected["V"],
        expected["online_decisions"],
        expected["online_scenarios"],
    )
    fields, rows = _read_csv_rows()
    assert list(fields) == [
        "spec_id",
        "canonical_id",
        "status",
        "source_ref",
        "category_title",
        "linked_ids",
        "facet",
        "evidence",
        "level",
        "result",
        "residual",
    ]
    by_id = {row["spec_id"]: row for row in rows}
    assert by_id["F28"]["canonical_id"] == "D13"
    assert "覆盖" in by_id["F28"]["status"]
    assert "D13" in by_id["F28"]["linked_ids"]
    assert by_id["D10-2"]["canonical_id"] == "B10"
    assert "覆盖" in by_id["D10-2"]["status"]
    assert "B10" in by_id["D10-2"]["linked_ids"]
    assert "过时" in by_id["F57"]["status"]

    for row in rows:
        spec_id = row["spec_id"]
        assert row["canonical_id"] in all_known
        assert row["status"] and row["facet"] and row["evidence"] and row["residual"]
        linked = [item for item in row["linked_ids"].split("; ") if item]
        assert all(
            item in all_known or re.fullmatch(r"[QPKV]\d{2}", item)
            for item in linked
        ), (spec_id, linked)
        if spec_id not in expected["online_decisions"] | expected["online_scenarios"]:
            assert spec_id not in linked
        if row["canonical_id"] != spec_id:
            assert row["canonical_id"] in linked
        match = re.fullmatch(
            r"docs/planning-artifacts/([^:]+):(\d+)",
            row["source_ref"],
        )
        assert match, (spec_id, row["source_ref"])
        filename, line_number = match.groups()
        source_path = DOCS / filename
        assert source_path.is_file(), source_path
        lines = source_path.read_text(encoding="utf-8").splitlines()
        assert 1 <= int(line_number) <= len(lines), row["source_ref"]
        assert spec_id in lines[int(line_number) - 1], (
            spec_id,
            row["source_ref"],
            lines[int(line_number) - 1],
        )


def test_online_feedback_270_levels_match_current_evidence():
    _, rows = _read_csv_rows()
    online = [
        row
        for row in rows
        if re.fullmatch(
            r"(?:B|TA|TB|TC|AR|M|VI|CO)\d{2}|R\d{2,3}",
            row["spec_id"],
        )
    ]
    assert len(online) == 270
    assert Counter(row["level"] for row in online) == {
        "隔离验证": 266,
        "已有基础": 4,
    }
    canonical = "\n".join(
        f"{row['spec_id']}={row['level']}"
        for row in sorted(online, key=lambda item: item["spec_id"])
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    assert digest == ONLINE_270_LEVEL_HASH


def test_markdown_summary_keeps_pending_items_and_associated_inventory_out_of_count():
    _, rows = _read_csv_rows()
    expected = _expected_ids()
    counts = Counter(row["level"] for row in rows)
    canonical_ids = {row["canonical_id"] for row in rows}
    markdown = LEDGER_MD.read_text(encoding="utf-8")
    assert f"总计 **{len(rows)}** 个原始规范编号" in markdown
    assert f"按 `canonical_id` 去重后为 **{len(canonical_ids)}** 个有效编号" in markdown
    assert "D **20**（含子项 D10-1、D10-2、D14-1）" in markdown
    assert (
        "总证据等级：**"
        f"已有基础 {counts['已有基础']} / 本地实现 {counts['本地实现']} / "
        f"隔离验证 {counts['隔离验证']} / 外部实测 {counts['外部实测']} / "
        f"线上复核 {counts['线上复核']}**"
    ) in markdown
    assert "## 待裁决事项（不计入冻结与评级）" in markdown
    for pending_id in sorted(expected["pending"]):
        assert f"| {pending_id} |" in markdown
    assert "**192** 条显式入口及工具清单只作关联" in markdown
    assert "| spec_id | canonical_id | status | source_ref |" in markdown
    assert "F28` 已由 `D13` 覆盖" in markdown
    assert "D10-2` 已由 `B10` 覆盖" in markdown
