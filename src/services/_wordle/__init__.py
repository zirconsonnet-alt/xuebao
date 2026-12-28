"""群级汉字与英语 Wordle 的核心逻辑。"""

from .chinese import (
    CHINESE_GUESS_LIMIT,
    ChineseGame,
    chinese_hint,
    idiom_is_legal,
)
from .english import EnglishGame, english_letter_states, english_unused_letters
from .render import render_chinese_board, render_english_board
from .store import WordleGameStore

__all__ = [
    "CHINESE_GUESS_LIMIT",
    "ChineseGame",
    "EnglishGame",
    "WordleGameStore",
    "chinese_hint",
    "english_letter_states",
    "english_unused_letters",
    "idiom_is_legal",
    "render_chinese_board",
    "render_english_board",
]
