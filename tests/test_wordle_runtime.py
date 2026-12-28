import io
from pathlib import Path

from PIL import Image

from src.services._wordle.chinese import (
    ChineseGame,
    character_states,
    pinyin_parts,
)
from src.services._wordle.english import (
    EnglishGame,
    english_letter_states,
    english_unused_letters,
)
from src.services._wordle.render import render_chinese_board, render_english_board
from src.services._wordle.store import WordleGameStore


def _open_image(payload: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(payload))
    image.verify()
    return image


def test_chinese_wordle_feedback_and_game_flow():
    assert character_states("人海人山", "人山人海") == [
        "correct",
        "exist",
        "correct",
        "exist",
    ]
    assert pinyin_parts("全力以赴")[0][0] == "q"

    game = ChineseGame(answer="全力以赴", explanation="把全部力量都投入进去。")
    assert game.guess("测试测试") == "illegal"
    assert game.guess("全力以赴") == "won"
    assert game.status == "won"


def test_english_wordle_feedback_duplicates_and_unused_letters():
    assert english_letter_states("allee", "apple") == [
        "correct",
        "wrong",
        "wrong",
        "exist",
        "correct",
    ]
    game = EnglishGame(answer="apple")
    assert game.guess("crane") == "ongoing"
    assert game.guess("crane") == "duplicate"
    assert game.guess("app") == "invalid"
    assert "z" in english_unused_letters(game.guesses)


def test_wordle_store_is_group_and_mode_isolated(tmp_path: Path):
    store = WordleGameStore(tmp_path / "wordle.sqlite3")
    store.save(1001, "chinese", {"answer": "全力以赴"})
    store.save(1001, "english", {"answer": "apple"})
    store.save(1002, "chinese", {"answer": "实事求是"})

    assert store.load(1001, "chinese") == {"answer": "全力以赴"}
    assert store.load(1001, "english") == {"answer": "apple"}
    assert store.load(1002, "english") is None
    store.delete(1001, "chinese")
    assert store.load(1001, "chinese") is None


def test_wordle_boards_render_to_png():
    chinese = ChineseGame(
        answer="全力以赴",
        explanation="把全部力量都投入进去。",
        guesses=["全神贯注"],
    )
    chinese_payload = render_chinese_board(chinese)
    assert chinese_payload.startswith(b"\x89PNG")
    assert _open_image(chinese_payload).size[0] >= 600

    english = EnglishGame(answer="apple", guesses=["crane"])
    english_payload = render_english_board(english)
    assert english_payload.startswith(b"\x89PNG")
    assert _open_image(english_payload).size[0] >= 250


def test_wordle_service_actions_and_tools_are_registered():
    import nonebot

    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.services.wordle import WordleService

    assert WordleService.chinese_wordle.__service_action__["cmd"] == "汉字Wordle"
    assert WordleService.english_wordle.__service_action__["cmd"] == "英语Wordle"
    assert WordleService.start_chinese_wordle_core.__ai_tool__["name"] == "start_chinese_wordle"
    assert WordleService.start_english_wordle_core.__ai_tool__["name"] == "start_english_wordle"
