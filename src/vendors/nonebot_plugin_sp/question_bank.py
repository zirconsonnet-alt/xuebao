"""海龟汤题库格式适配；运行时只使用统一的 Puzzle。"""

import hashlib
import json
from dataclasses import asdict, dataclass, replace
from pathlib import Path
import re


BUNDLED_BANKS = Path(__file__).parent / "question_banks"
LOCAL_BANKS = Path("data/turtle_soup/banks")


@dataclass(frozen=True)
class Puzzle:
    id: str
    title: str
    surface: str
    bottom: str
    hints: tuple[str, ...] = ()
    language: str = "zh"
    sources: tuple[str, ...] = ()


def fingerprint(surface: str, bottom: str) -> str:
    text = re.sub(r"\s+", "", surface) + "\0" + re.sub(r"\s+", "", bottom)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def needs_translation(text: str) -> bool:
    chinese = len(re.findall(r"[\u3400-\u9fff]", text))
    words = re.findall(r"[A-Za-z]+", text)
    return bool(words) and (not chinese or len(words) > chinese)


def normalize_records(data, source: str = "") -> list[Puzzle]:
    if isinstance(data, dict):
        data = data.get("puzzles", data.get("stories", [data]))
    if not isinstance(data, list):
        raise ValueError("题库必须是 JSON 数组，或包含 puzzles / stories 数组的对象")
    unique = {}
    for row in data:
        if not isinstance(row, dict):
            continue
        surface = row.get("surface") or row.get("puzzle") or row.get("story")
        bottom = row.get("bottom") or row.get("answer")
        if not isinstance(surface, str) or not isinstance(bottom, str):
            continue
        surface, bottom = surface.strip(), bottom.strip()
        if not surface or not bottom:
            continue
        key = fingerprint(surface, bottom)
        hints = row.get("hints") or []
        if isinstance(hints, str):
            hints = [hints]
        if not isinstance(hints, (list, tuple)):
            hints = []
        sources = row.get("sources") or ([source] if source else [])
        if not isinstance(sources, (list, tuple)):
            sources = [str(sources)]
        language = str(row.get("language") or row.get("lang") or "").lower()
        if not language:
            language = "en" if needs_translation(surface + bottom) else "zh"
        puzzle = Puzzle(
            key, str(row.get("title") or "海龟汤"), surface, bottom,
            tuple(h.strip() for h in hints if isinstance(h, str) and h.strip()),
            language, tuple(str(s) for s in sources),
        )
        if key in unique:
            old = unique[key]
            puzzle = replace(old, hints=old.hints or puzzle.hints,
                             sources=tuple(dict.fromkeys((*old.sources, *puzzle.sources))))
        unique[key] = puzzle
    return list(unique.values())


def read_bank(path: Path) -> list[Puzzle]:
    text = path.read_text(encoding="utf-8-sig")
    data = [json.loads(line) for line in text.splitlines() if line.strip()] if path.suffix == ".jsonl" else json.loads(text)
    return normalize_records(data, path.stem)


def load_puzzles(directories=None) -> list[Puzzle]:
    directories = directories if directories is not None else (BUNDLED_BANKS, LOCAL_BANKS)
    records = []
    for directory in directories:
        for path in sorted(Path(directory).glob("*")):
            if path.suffix not in {".json", ".jsonl"} or path.name == "manifest.json":
                continue
            records.extend(asdict(puzzle) for puzzle in read_bank(path))
    return normalize_records(records)
