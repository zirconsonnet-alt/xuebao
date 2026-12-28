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


def topic(puzzle):
    for name, pattern in (("推理", "侦探|警察|案件|证据|调查"), ("科幻", "宇宙|太空|星球|机器人"),
                          ("校园", "教室|学生|老师|学校"), ("日常", "家里|公司|餐厅|商店")):
        if re.search(pattern, puzzle.surface):
            return name
    return "其他"


def candidates(puzzles, db, self_id):
    """题目身份仍使用原题指纹。选题时合并繁简、标点和空格变体。"""
    from .ai_host import simplify
    key = str(self_id)
    recent = {}
    feedback = {}
    if hasattr(db, "get_service_state_entry"):
        recent = db.get_service_state_entry("turtle_soup", "recent", key) or {}
        feedback = db.get_service_state_entry("turtle_soup", "review", key) or {}
    groups = {}
    for puzzle in puzzles:
        normalized = re.sub(r"[\W_]+", "", simplify(puzzle.surface)).casefold()
        if normalized:
            groups.setdefault(normalized, []).append(puzzle)
    pool = []
    for group in groups.values():
        if any(feedback.get(p.id, {}).get("paused") for p in group):
            continue
        if any(p.id == recent.get("id") for p in group):
            continue
        pool.append(group[0])
    if not pool:
        pool = [group[0] for group in groups.values()
                if not any(feedback.get(p.id, {}).get("paused") for p in group)]
    return pool


async def review(manager, event, matcher, text):
    from src.support.authorization import offer
    from .solo import public_game_state
    match = re.fullmatch(r"(?:这道|上道|刚才的)?海龟汤(?:题目)?(缺少信息|逻辑不通|有问题|重复了)|"
                         r"(查看待复核海龟汤)|(?:恢复|隔离)海龟汤题目\s*([a-f0-9]{8,64})", text)
    if not match:
        return False
    matcher.stop_propagation()
    group = manager.get_group(event.group_id, self_id=event.self_id)
    sid = str(event.self_id)
    read = lambda: group.db.get_service_state_entry("turtle_soup", "review", sid) or {}
    rows = read()
    if match[1]:
        state = public_game_state(event.group_id, event.self_id)
        if not state or state.get("status") != "ended" or not state.get("puzzle_id"):
            await group.send_msg("没有找到本群刚结束的题目。")
            return True
        key = state["puzzle_id"]
        note = {"title": state["title"][:60], "reason": match[1], "paused": bool(rows.get(key, {}).get("paused"))}
        preview = f"提交本群上一道题的反馈「{match[1]}」，由管理员复核。"
    else:
        if (await group.get_group_member_info(event.user_id)).get("role") not in {"admin", "owner"}:
            await group.send_msg("只有群主和管理员能复核题目。")
            return True
        if match[2]:
            from nonebot.adapters.onebot.v11 import MessageSegment
            lines = [f"{k[:12]} {r['title']} · {r['reason']} · " + ("已隔离" if r["paused"] else "待复核")
                     for k, r in rows.items()]
            await group.send_msg(MessageSegment.text("\n".join(lines) or "暂无待复核题目。"))
            return True
        found = [k for k in rows if k.startswith(match[3])]
        if len(found) != 1:
            await group.send_msg("请核对本群待复核题目编号。")
            return True
        key = found[0]
        note = {**rows[key], "paused": text.startswith("隔离")}
        preview = f"仅在本群{text[:2]}题目 {key[:12]}，保留原始题库。"

    async def execute():
        if not match[1] and (await group.get_group_member_info(event.user_id)).get("role") not in {"admin", "owner"}:
            return {"message": "复核权限已变化。"}
        latest = read()
        if latest.get(key) != rows.get(key):
            return {"message": "题目复核状态已变化，请重新查看。"}
        if not match[1] and not note["paused"]:
            latest.pop(key, None)
        else:
            latest[key] = note
        group.db.upsert_service_state_entry("turtle_soup", "review", sid, latest)
        return {"message": f"已提交题目 {key[:12]} 的反馈。" if match[1] else f"已{text[:2]}题目 {key[:12]}。"}

    await offer(group, event, "海龟汤题目反馈", preview, execute)
    return True
