"""英语 Wordle 的单词池、状态与字母判定。"""

import secrets
import string
import time
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path


DATA_DIR = Path(__file__).parent / "data"
ENGLISH_GUESS_LIMIT = 6


def _read_words(filename: str) -> tuple[str, ...]:
    with (DATA_DIR / filename).open("r", encoding="utf-8") as stream:
        return tuple(
            word.strip().lower()
            for word in stream
            if word.strip() and word.strip().isascii() and word.strip().isalpha()
        )


@lru_cache(maxsize=1)
def answer_words() -> tuple[str, ...]:
    return _read_words("DictionaryAnswer.txt")


@lru_cache(maxsize=1)
def guess_words() -> frozenset[str]:
    return frozenset(_read_words("DictionaryGuess.txt")) | frozenset(answer_words())


@lru_cache(maxsize=16)
def words_by_length(length: int) -> tuple[str, ...]:
    return tuple(word for word in answer_words() if len(word) == int(length))


def random_english_word(length: int) -> str:
    candidates = words_by_length(int(length))
    if not candidates:
        raise ValueError(f"没有长度为 {length} 的英语单词")
    return secrets.choice(candidates)


def english_letter_states(answer: str, guess: str) -> list[str]:
    remaining = list(answer)
    states = ["wrong"] * len(guess)
    for index, char in enumerate(guess):
        if index < len(answer) and char == answer[index]:
            states[index] = "correct"
            remaining[index] = ""
    for index, char in enumerate(guess):
        if states[index] == "correct":
            continue
        if char in remaining:
            states[index] = "exist"
            remaining[remaining.index(char)] = ""
    return states


def english_unused_letters(guesses: list[str]) -> str:
    used = {char for word in guesses for char in word}
    return "".join(char for char in string.ascii_lowercase if char not in used)


@dataclass
class EnglishGame:
    answer: str
    game_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    guesses: list[str] = field(default_factory=list)
    started_at: float = field(default_factory=time.time)
    status: str = "active"

    @classmethod
    def new(cls, length: int = 5) -> "EnglishGame":
        return cls(answer=random_english_word(length))

    @classmethod
    def from_payload(cls, payload: dict) -> "EnglishGame":
        return cls(
            answer=str(payload.get("answer") or ""),
            game_id=str(payload.get("game_id") or uuid.uuid4().hex),
            guesses=[
                str(item).lower()
                for item in payload.get("guesses", [])
                if isinstance(item, str)
            ][:ENGLISH_GUESS_LIMIT],
            started_at=float(payload.get("started_at") or time.time()),
            status=str(payload.get("status") or "active"),
        )

    def to_payload(self) -> dict:
        return {
            "answer": self.answer,
            "game_id": self.game_id,
            "guesses": list(self.guesses),
            "started_at": self.started_at,
            "status": self.status,
        }

    def guess(self, word: str) -> str:
        normalized = str(word or "").strip().lower()
        if len(normalized) != len(self.answer) or not normalized.isascii() or not normalized.isalpha():
            return "invalid"
        if normalized not in guess_words():
            return "illegal"
        if normalized in self.guesses:
            return "duplicate"
        self.guesses.append(normalized)
        if normalized == self.answer:
            self.status = "won"
            return "won"
        if len(self.guesses) >= ENGLISH_GUESS_LIMIT:
            self.status = "lost"
            return "lost"
        return "ongoing"


__all__ = [
    "ENGLISH_GUESS_LIMIT",
    "EnglishGame",
    "answer_words",
    "english_letter_states",
    "english_unused_letters",
    "guess_words",
    "random_english_word",
    "words_by_length",
]
