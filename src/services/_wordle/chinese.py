"""汉字 Wordle 的游戏状态与判定。"""

import json
import secrets
import time
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from pypinyin import Style, pinyin


DATA_DIR = Path(__file__).parent / "data"
CHINESE_GUESS_LIMIT = 10
INITIALS = (
    "zh", "z", "y", "x", "w", "t", "sh", "s", "r", "q", "p",
    "n", "m", "l", "k", "j", "h", "g", "f", "d", "ch", "c", "b",
)
FINALS = (
    "ün", "üe", "üan", "ü", "uo", "un", "ui", "ue", "uang",
    "uan", "uai", "ua", "ou", "iu", "iong", "ong", "io", "ing",
    "in", "ie", "iao", "iang", "ian", "ia", "er", "eng", "en",
    "ei", "ao", "ang", "an", "ai", "u", "o", "i", "e", "a",
)


@lru_cache(maxsize=1)
def _load_answers() -> tuple[dict[str, str], ...]:
    with (DATA_DIR / "answers.json").open("r", encoding="utf-8") as stream:
        payload = json.load(stream)
    return tuple(
        {
            "word": str(item.get("word") or "").strip(),
            "explanation": str(item.get("explanation") or "").strip(),
        }
        for item in payload
        if isinstance(item, dict) and str(item.get("word") or "").strip()
    )


@lru_cache(maxsize=1)
def _load_idioms() -> frozenset[str]:
    with (DATA_DIR / "idioms.txt").open("r", encoding="utf-8") as stream:
        return frozenset(line.strip() for line in stream if line.strip())


def idiom_is_legal(word: str) -> bool:
    return str(word or "") in _load_idioms()


def random_idiom() -> tuple[str, str]:
    item = secrets.choice(_load_answers())
    return item["word"], item["explanation"]


def pinyin_parts(text: str) -> list[tuple[str, str, str]]:
    values = pinyin(text, style=Style.TONE3, v_to_u=True)
    result: list[tuple[str, str, str]] = []
    for value in values:
        py = str(value[0] if value else "")
        tone = py[-1] if py and py[-1].isdigit() else ""
        if tone:
            py = py[:-1]
        initial = next((item for item in INITIALS if py.startswith(item)), "")
        final = next((item for item in FINALS if py.endswith(item)), "")
        result.append((initial, final, tone))
    return result


def sequence_states(guessed: list[str], answer: list[str]) -> list[str]:
    remaining = list(answer)
    states = ["wrong"] * len(guessed)
    for index, token in enumerate(guessed):
        if index < len(answer) and token == answer[index]:
            states[index] = "correct"
            remaining[index] = ""
    for index, token in enumerate(guessed):
        if states[index] == "correct":
            continue
        if token in remaining:
            states[index] = "exist"
            remaining[remaining.index(token)] = ""
    return states


def character_states(guessed: str, answer: str) -> list[str]:
    return sequence_states(list(guessed), list(answer))


@dataclass
class ChineseGame:
    answer: str
    explanation: str
    game_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    guesses: list[str] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    status: str = "active"

    @classmethod
    def new(cls) -> "ChineseGame":
        answer, explanation = random_idiom()
        return cls(answer=answer, explanation=explanation)

    @classmethod
    def from_payload(cls, payload: dict) -> "ChineseGame":
        return cls(
            answer=str(payload.get("answer") or ""),
            explanation=str(payload.get("explanation") or ""),
            game_id=str(payload.get("game_id") or uuid.uuid4().hex),
            guesses=[
                str(item)
                for item in payload.get("guesses", [])
                if isinstance(item, str)
            ][:CHINESE_GUESS_LIMIT],
            started_at=float(payload.get("started_at") or time.time()),
            status=str(payload.get("status") or "active"),
        )

    def to_payload(self) -> dict:
        return {
            "answer": self.answer,
            "explanation": self.explanation,
            "game_id": self.game_id,
            "guesses": list(self.guesses),
            "started_at": self.started_at,
            "status": self.status,
        }

    def guess(self, word: str) -> str:
        normalized = str(word or "").strip()
        if len(normalized) != 4 or not all("\u4e00" <= char <= "\u9fff" for char in normalized):
            return "invalid"
        if not idiom_is_legal(normalized):
            return "illegal"
        if normalized in self.guesses:
            return "duplicate"
        self.guesses.append(normalized)
        if normalized == self.answer:
            self.status = "won"
            return "won"
        if len(self.guesses) >= CHINESE_GUESS_LIMIT:
            self.status = "lost"
            return "lost"
        return "ongoing"

    def hint_text(self) -> str:
        guessed_chars = set("".join(self.guesses))
        guessed_initial = set()
        guessed_final = set()
        guessed_tone = set()
        for guess_word in self.guesses:
            for initial, final, tone in pinyin_parts(guess_word):
                guessed_initial.add(initial)
                guessed_final.add(final)
                guessed_tone.add(tone)
        answer_pinyin = pinyin_parts(self.answer)
        parts = []
        for index, char in enumerate(self.answer):
            initial, final, tone = answer_pinyin[index]
            shown_char = char if char in guessed_chars else "?"
            shown_initial = initial if initial and initial in guessed_initial else "?"
            shown_final = final if final and final in guessed_final else "?"
            shown_tone = tone if tone and tone in guessed_tone else "?"
            parts.append(
                f"{shown_char}[{shown_initial}{shown_final}{shown_tone}]"
            )
        return " ".join(parts)


__all__ = [
    "CHINESE_GUESS_LIMIT",
    "ChineseGame",
    "character_states",
    "chinese_hint",
    "idiom_is_legal",
    "pinyin_parts",
    "random_idiom",
    "sequence_states",
]


def chinese_hint(game: ChineseGame) -> str:
    return game.hint_text()
