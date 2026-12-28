"""汉字与英语 Wordle 图片渲染。"""

import io
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .chinese import ChineseGame, character_states, pinyin_parts, sequence_states
from .english import ENGLISH_GUESS_LIMIT, EnglishGame, english_letter_states


ROOT = Path(__file__).resolve()
ENGLISH_FONT_PATH = ROOT.parent / "FiraCode-Medium.ttf"
CHINESE_FONT_PATH = (
    ROOT.parents[2]
    / "vendors"
    / "nonebot_plugin_wordcloud"
    / "SourceHanSans.otf"
)

BACKGROUND = "#ffffff"
EMPTY = "#f5f6f7"
BORDER = "#d7dbe0"
CORRECT = "#1d9c9c"
EXIST = "#de7525"
WRONG = "#b4b8be"
TEXT = "#26313d"
WHITE = "#ffffff"


@lru_cache(maxsize=64)
def _font(path: str, size: int):
    return ImageFont.truetype(path, size)


def _png(image: Image.Image) -> bytes:
    output = io.BytesIO()
    image.convert("RGB").save(output, format="PNG", optimize=True)
    return output.getvalue()


def _centered_text(draw, box, value, font, fill):
    left, top, right, bottom = box
    bounds = draw.textbbox((0, 0), value, font=font)
    width = bounds[2] - bounds[0]
    height = bounds[3] - bounds[1]
    x = left + (right - left - width) / 2 - bounds[0]
    y = top + (bottom - top - height) / 2 - bounds[1]
    draw.text((x, y), value, font=font, fill=fill)


def _state_color(state: str) -> str:
    return {"correct": CORRECT, "exist": EXIST}.get(state, WRONG)


def render_chinese_board(game: ChineseGame) -> bytes:
    block_w = 150
    block_h = 150
    gap = 12
    padding = 28
    rows = max(1, len(game.guesses))
    width = padding * 2 + block_w * 4 + gap * 3
    height = padding * 2 + block_h * rows + gap * (rows - 1)
    image = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(image)
    char_font = _font(str(CHINESE_FONT_PATH), 54)
    pinyin_font = _font(str(ENGLISH_FONT_PATH), 21)
    tone_font = _font(str(ENGLISH_FONT_PATH), 15)
    answer_pinyin = pinyin_parts(game.answer)

    for row in range(rows):
        if row >= len(game.guesses):
            for column in range(4):
                left = padding + column * (block_w + gap)
                top = padding + row * (block_h + gap)
                draw.rounded_rectangle(
                    (left, top, left + block_w, top + block_h),
                    radius=6,
                    fill=EMPTY,
                    outline=BORDER,
                )
            continue
        guess = game.guesses[row]
        char_states = character_states(guess, game.answer)
        guess_pinyin = pinyin_parts(guess)
        initial_states = sequence_states(
            [item[0] for item in guess_pinyin],
            [item[0] for item in answer_pinyin],
        )
        final_states = sequence_states(
            [item[1] for item in guess_pinyin],
            [item[1] for item in answer_pinyin],
        )
        tone_states = sequence_states(
            [item[2] for item in guess_pinyin],
            [item[2] for item in answer_pinyin],
        )
        for column, char in enumerate(guess):
            left = padding + column * (block_w + gap)
            top = padding + row * (block_h + gap)
            box = (left, top, left + block_w, top + block_h)
            exact = char == game.answer[column]
            if exact:
                draw.rounded_rectangle(box, radius=6, fill=CORRECT)
                char_fill = WHITE
            else:
                draw.rounded_rectangle(box, radius=6, fill=EMPTY, outline=BORDER)
                char_fill = _state_color(char_states[column])
            _centered_text(
                draw,
                (left, top + 28, left + block_w, top + 105),
                char,
                char_font,
                char_fill,
            )
            initial, final, tone = guess_pinyin[column]
            pinyin_color = WHITE if exact else _state_color(initial_states[column])
            final_color = WHITE if exact else _state_color(final_states[column])
            tone_color = WHITE if exact else _state_color(tone_states[column])
            pinyin_y = top + 108
            py_font = pinyin_font
            total_width = py_font.getlength(initial + final)
            start_x = left + (block_w - total_width) / 2
            draw.text((start_x, pinyin_y), initial, font=py_font, fill=pinyin_color)
            draw.text(
                (start_x + py_font.getlength(initial), pinyin_y),
                final,
                font=py_font,
                fill=final_color,
            )
            draw.text(
                (start_x + total_width + 2, pinyin_y),
                tone,
                font=tone_font,
                fill=tone_color,
            )
    return _png(image)


def render_english_board(game: EnglishGame) -> bytes:
    length = len(game.answer)
    cell = 54
    gap = 8
    padding = 24
    width = padding * 2 + length * cell + (length - 1) * gap
    height = padding * 2 + ENGLISH_GUESS_LIMIT * cell + (ENGLISH_GUESS_LIMIT - 1) * gap
    image = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(image)
    font = _font(str(ENGLISH_FONT_PATH), 28)

    for row in range(ENGLISH_GUESS_LIMIT):
        word = game.guesses[row] if row < len(game.guesses) else ""
        states = (
            english_letter_states(game.answer, word)
            if word
            else ["empty"] * length
        )
        for column in range(length):
            left = padding + column * (cell + gap)
            top = padding + row * (cell + gap)
            box = (left, top, left + cell, top + cell)
            if states[column] == "empty":
                draw.rounded_rectangle(box, radius=4, fill=WHITE, outline=BORDER)
                continue
            draw.rounded_rectangle(
                box,
                radius=4,
                fill=_state_color(states[column]),
            )
            _centered_text(
                draw,
                box,
                word[column].upper(),
                font,
                WHITE,
            )
    return _png(image)


__all__ = ["render_chinese_board", "render_english_board"]
