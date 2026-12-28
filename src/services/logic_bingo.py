"""逻辑 Bingo：30 分钟限时题、群/私聊提交和首答原子结算。"""

import asyncio
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
import io
import pickle
from pathlib import Path
import re
import secrets
import time
from typing import Optional

import nonebot
from nonebot import on_message
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent
from nonebot.internal.matcher import Matcher
from nonebot.internal.rule import Rule
from PIL import Image, ImageDraw, ImageFont

from src.support.core import EmptyInput, Services, ai_tool
from src.support.economy_rewards import award_game_win
from src.support.timezone import BOT_TIMEZONE
from src.vendors.logic_bingo.bingo_generator import BingoGenerator

from .base import BaseService, check_enabled, config_property, service_action, service_message


QUESTION_SECONDS = 30 * 60
SUBMIT_INTERVAL_SECONDS = 2.0
ERROR_WINDOW_SECONDS = 10.0
ERROR_LIMIT = 5
ERROR_PAUSE_SECONDS = 30.0
STATE_DIR = Path("data/logic_bingo/games")
FONT_PATH = Path("src/vendors/nonebot_plugin_wordcloud/SourceHanSans.otf")


def _event_plaintext(event) -> str:
    getter = getattr(event, 'get_plaintext', None)
    if callable(getter):
        return str(getter())
    message = event.get_message()
    extractor = getattr(message, 'extract_plain_text', None)
    return str(extractor() if callable(extractor) else message)


def numbers_to_matrix(numbers):
    values = [[1 if value & (1 << (4 - col)) else 0 for col in range(5)] for value in numbers]
    return values


def matrix_to_numbers(matrix):
    numbers = []
    for row in matrix:
        value = 0
        for cell in row:
            value = (value << 1) | int(cell == 1)
        numbers.append(value)
    return numbers


def parse_group_answer(text):
    plain = re.sub(r"^\s*(?:提交\s*)?(?:bingo|逻辑bingo)\s*", "", str(text or ""), flags=re.I)
    plain = re.sub(r"^(?:我(?:的答案是|提交|猜)|答案是|提交答案)[：:\s]*", "", plain.strip()).rstrip("。！!")
    if not plain:
        return None, "请提交五个 0～31 的整数。"
    integers = re.findall(r"-?\d+", plain)
    residue = re.sub(r"-?\d+", "", plain)
    if residue.strip(" ,，、;；") or len(integers) != 5:
        return None, "答案必须是五个 0～31 的整数。"
    numbers = [int(value) for value in integers]
    if any(value < 0 or value > 31 for value in numbers):
        return None, "每个整数必须在 0～31 之间。"
    return numbers, ""


def parse_private_answer(text):
    match = re.fullmatch(r"\s*(?:我提交\s*)?(?:题号|第|#)?\s*(\d{4})题?[，,:：\s]+(.+)", str(text or ""), flags=re.S)
    if not match:
        return None, None, "私聊提交格式：题号 1 2 3 4 5。"
    code = match.group(1)
    numbers, error = parse_group_answer(match.group(2))
    return code, numbers, error


def _font(size):
    try:
        return ImageFont.truetype(str(FONT_PATH), size)
    except Exception:
        return ImageFont.load_default()


def _wrap(text, width):
    lines = []
    current = ""
    for char in str(text):
        if len(current) >= width:
            lines.append(current)
            current = ""
        current += char
    if current:
        lines.append(current)
    return "\n".join(lines)


def render_bingo_board(generator, answer_matrix=None):
    cell_width, cell_height = 270, 220
    margin, header = 30, 90
    width = margin * 2 + cell_width * 5
    height = header + margin + cell_height * 5
    image = Image.new("RGB", (width, height), "#f7f4ec")
    draw = ImageDraw.Draw(image)
    title_font = _font(46)
    label_font = _font(24)
    text_font = _font(18)
    mark_font = _font(58)
    draw.text((margin, 24), "逻辑 Bingo", fill="#17202a", font=title_font)
    for col in range(5):
        x = margin + col * cell_width + cell_width // 2
        draw.text((x, header - 4), str(col + 1), fill="#5d6d7e", font=label_font, anchor="mm")
    winning_cells = set()
    if answer_matrix is not None:
        for row in range(5):
            if all(answer_matrix[row][col] == 1 for col in range(5)):
                winning_cells.update((row, col) for col in range(5))
        for col in range(5):
            if all(answer_matrix[row][col] == 1 for row in range(5)):
                winning_cells.update((row, col) for row in range(5))
        if all(answer_matrix[index][index] == 1 for index in range(5)):
            winning_cells.update((index, index) for index in range(5))
        if all(answer_matrix[index][4 - index] == 1 for index in range(5)):
            winning_cells.update((index, 4 - index) for index in range(5))
    for row in range(5):
        y = header + margin + row * cell_height
        draw.text(
            (margin // 2, y + cell_height // 2),
            str(row + 1),
            fill="#5d6d7e",
            font=label_font,
            anchor="mm",
        )
        for col in range(5):
            x = margin + col * cell_width
            fill = "#fff3bf" if (row, col) in winning_cells else "#fffdf8"
            outline = "#b7950b" if fill == "#fff3bf" else "#aab7b8"
            draw.rounded_rectangle(
                (x, y, x + cell_width, y + cell_height),
                radius=8,
                fill=fill,
                outline=outline,
                width=2,
            )
            sentence = _wrap(str(generator.sentences[row][col]), 11)
            draw.multiline_text(
                (x + 14, y + 14),
                sentence,
                fill="#1b2631",
                font=text_font,
                spacing=5,
            )
            if answer_matrix is not None:
                mark = "✓" if answer_matrix[row][col] == 1 else "×"
                color = "#1e8449" if answer_matrix[row][col] == 1 else "#c0392b"
                draw.text(
                    (x + cell_width - 22, y + cell_height - 18),
                    mark,
                    fill=color,
                    font=mark_font,
                    anchor="rs",
                )
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


@dataclass
class BingoGame:
    code: str
    self_id: str
    group_id: int
    generator: BingoGenerator
    deadline: float
    status: str = "active"
    task: object = field(default=None, repr=False)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)
    submitted_answers: dict = field(default_factory=dict)
    duplicate_notified: dict = field(default_factory=dict)
    error_times: dict = field(default_factory=dict)
    paused_until: dict = field(default_factory=dict)
    closed_notified: set = field(default_factory=set)


class BingoGameManager:
    def __init__(self):
        self.by_group = {}
        self.by_code = {}
        self.restored = False

    @staticmethod
    def _path(code):
        return STATE_DIR / f"{code}.pickle"

    def save(self, game):
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "code": game.code,
            "self_id": game.self_id,
            "group_id": game.group_id,
            "generator": game.generator,
            "deadline": game.deadline,
            "status": game.status,
            "submitted_answers": game.submitted_answers,
            "duplicate_notified": game.duplicate_notified,
            "error_times": game.error_times,
            "paused_until": game.paused_until,
            "closed_notified": list(game.closed_notified),
        }
        with self._path(game.code).open("wb") as stream:
            pickle.dump(payload, stream)

    def delete_state(self, code):
        try:
            self._path(code).unlink()
        except FileNotFoundError:
            pass

    def register(self, game):
        previous = self.by_group.get(game.group_id)
        if previous and previous.status == "active":
            return False
        self.by_group[game.group_id] = game
        self.by_code[game.code] = game
        self.save(game)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            game.task = None
        else:
            game.task = asyncio.create_task(self.expire(game))
        return True

    async def restore(self):
        if self.restored:
            return
        self.restored = True
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        for path in STATE_DIR.glob("*.pickle"):
            try:
                with path.open("rb") as stream:
                    payload = pickle.load(stream)
                game = BingoGame(
                    code=str(payload["code"]),
                    self_id=str(payload["self_id"]),
                    group_id=int(payload["group_id"]),
                    generator=payload["generator"],
                    deadline=float(payload["deadline"]),
                    status=str(payload.get("status") or "active"),
                    submitted_answers=payload.get("submitted_answers") or {},
                    duplicate_notified=payload.get("duplicate_notified") or {},
                    error_times=payload.get("error_times") or {},
                    paused_until=payload.get("paused_until") or {},
                    closed_notified=set(payload.get("closed_notified") or []),
                )
                if game.status != "active":
                    self.delete_state(game.code)
                    continue
                self.by_group[game.group_id] = game
                self.by_code[game.code] = game
                game.task = asyncio.create_task(self.expire(game))
            except Exception:
                continue

    async def expire(self, game):
        delay = max(0.0, game.deadline - time.time())
        if delay:
            await asyncio.sleep(delay)
        async with game.lock:
            if game.status != "active":
                return
            game.status = "timeout"
            self.delete_state(game.code)
        from src.support.group import group_context_factory

        group = group_context_factory.get_group(game.group_id, self_id=game.self_id)
        numbers = matrix_to_numbers(game.generator.matrix)
        board = render_bingo_board(game.generator, game.generator.matrix)
        await group.send_msg(
            Message(
                MessageSegment.text(
                    f"⌛ 逻辑 Bingo #{game.code} 已到期，无人回答正确。\n"
                    f"正确答案：{', '.join(map(str, numbers))}"
                )
            )
            + MessageSegment.image(board)
        )

    def resolve_code(self, code):
        return self.by_code.get(str(code))


_manager = None


def get_bingo_manager():
    global _manager
    if _manager is None:
        _manager = BingoGameManager()
    return _manager


class _BingoSubmissionThrottle:
    @staticmethod
    async def check(game, user_id):
        now = time.monotonic()
        paused_until = float(game.paused_until.get(str(user_id), 0) or 0)
        if now < paused_until:
            return False, ""
        last = game.submitted_answers.get(str(user_id), {}).get("last_at", 0)
        if now - float(last or 0) < SUBMIT_INTERVAL_SECONDS:
            return False, ""
        return True, ""

    @staticmethod
    def record_error(game, user_id):
        now = time.monotonic()
        values = deque(
            value for value in game.error_times.get(str(user_id), [])
            if now - float(value) < ERROR_WINDOW_SECONDS
        )
        if len(values) >= ERROR_LIMIT:
            game.paused_until[str(user_id)] = now + ERROR_PAUSE_SECONDS
            game.error_times[str(user_id)] = list(values)
            return "提交错误过多，请 30 秒后再试。"
        values.append(now)
        game.error_times[str(user_id)] = list(values)
        return ""


async def submit_answer(*, code, user_id, numbers, source_group_id=None):
    manager = get_bingo_manager()
    game = manager.resolve_code(code)
    if game is None:
        return {"status": "unknown_code", "message": "未找到这个题号，请核对后再试。"}
    if source_group_id is not None and int(source_group_id) != game.group_id:
        return {"status": "wrong_group", "message": "该题号不属于当前群。"}
    user_key = str(user_id)
    async with game.lock:
        if game.status != "active":
            if user_key not in game.closed_notified:
                game.closed_notified.add(user_key)
                return {"status": "closed", "message": "本题已结束。"}
            return {"status": "closed_silent", "message": ""}
        allowed, _ = await _BingoSubmissionThrottle.check(game, user_id)
        if not allowed:
            return {"status": "throttled", "message": ""}
        record = game.submitted_answers.setdefault(user_key, {"answers": [], "last_at": 0})
        record["last_at"] = time.monotonic()
        key = tuple(numbers)
        duplicate_set = set(tuple(item) for item in record["answers"])
        if key in duplicate_set:
            notified = game.duplicate_notified.setdefault(user_key, [])
            if list(key) not in notified:
                notified.append(list(key))
                manager.save(game)
                return {"status": "duplicate", "message": "已提交过该答案。"}
            return {"status": "duplicate_silent", "message": ""}
        record["answers"].append(list(key))
        matrix = numbers_to_matrix(numbers)
        valid, reason = game.generator.check(matrix)
        if not valid:
            pause_message = _BingoSubmissionThrottle.record_error(game, user_id)
            manager.save(game)
            return {
                "status": "invalid",
                "message": pause_message or ("当前答案未通过逻辑校验。" if "逻辑" in reason else reason),
            }
        game.status = "solved"
        if game.task:
            game.task.cancel()
        manager.delete_state(game.code)
    from src.support.group import group_context_factory

    group = group_context_factory.get_group(game.group_id, self_id=game.self_id)
    numbers = matrix_to_numbers(matrix)
    board = render_bingo_board(game.generator, matrix)
    reward = award_game_win(
        bot_id=game.self_id,
        group_id=game.group_id,
        user_id=user_id,
        game="logic_bingo",
        event_id=f"logic_bingo:{game.code}",
    )
    text = (
        f"✅ 逻辑 Bingo #{game.code} 已有玩家答对。\n"
        f"答对者：{MessageSegment.at(user_id)}\n"
        f"答案：{', '.join(map(str, numbers))}"
    )
    if reward.get("awarded", 0):
        text += f"\n胜利奖励：+{reward['awarded']} 积分"
    await group.send_msg(Message(text) + MessageSegment.image(board))
    return {"status": "correct", "message": "回答正确，结果已公布。"}


async def reject_bingo_submission(*, game, user_id, message):
    async with game.lock:
        if game.status != "active":
            user_key = str(user_id)
            if user_key not in game.closed_notified:
                game.closed_notified.add(user_key)
                return "本题已结束。"
            return ""
        allowed, _ = await _BingoSubmissionThrottle.check(game, user_id)
        if not allowed:
            return ""
        record = game.submitted_answers.setdefault(str(user_id), {"answers": [], "last_at": 0})
        record["last_at"] = time.monotonic()
        pause_message = _BingoSubmissionThrottle.record_error(game, user_id)
        get_bingo_manager().save(game)
        return pause_message or message


class LogicBingoService(BaseService):
    service_type = Services.LogicBingo
    service_toggle_name = "逻辑推理Bingo"
    default_config = {"enabled": False}
    enabled = config_property("enabled")

    @service_action(cmd="逻辑Bingo", aliases={"Bingo开始"}, desc="开始一局 30 分钟逻辑 Bingo")
    @check_enabled
    async def start_bingo(self, event: GroupMessageEvent, matcher: Matcher):
        manager = get_bingo_manager()
        existing = manager.by_group.get(event.group_id)
        if existing and existing.status == "active":
            await self.group.send_msg(f"本群已有逻辑 Bingo #{existing.code} 正在进行。")
            return
        generator = await asyncio.to_thread(BingoGenerator, 5)
        while True:
            code = f"{secrets.randbelow(9000) + 1000}"
            if manager.resolve_code(code) is None:
                break
        deadline = time.time() + QUESTION_SECONDS
        game = BingoGame(
            code=code,
            self_id=str(event.self_id),
            group_id=event.group_id,
            generator=generator,
            deadline=deadline,
        )
        if not manager.register(game):
            await self.group.send_msg("本群已有逻辑 Bingo 正在进行。")
            return
        deadline_text = datetime.fromtimestamp(deadline, BOT_TIMEZONE).strftime("%H:%M")
        board = render_bingo_board(generator)
        await self.group.send_msg(
            Message(
                MessageSegment.text(
                    f"🧩 逻辑 Bingo #{code}\n"
                    f"每题 30 分钟，截止 {deadline_text}（北京时间）。\n"
                    "群内提交：Bingo 1 2 3 4 5\n"
                    "私聊提交：题号 1 2 3 4 5\n"
                    "五个整数按行从上到下，分别表示五位二进制，权重为16、8、4、2、1。"
                )
            )
            + MessageSegment.image(board)
        )

        return True

    @ai_tool(
        name='start_logic_bingo',
        category='logic_bingo',
        input_model=EmptyInput,
        desc=(
            '用户明确要开始一局逻辑 Bingo 时调用。程序会创建 30 分钟题目并发送棋盘，'
            '不要替用户编造题目、答案或跳过实际开局流程。'
        ),
    )
    async def start_bingo_core(
        self,
        user_id: int,
        group_id: int,
        self_id: int = 0,
        message_id: int = 0,
        message: str = '',
        _tool_context=None,
        **kwargs,
    ):
        event = (_tool_context or {}).get('event')
        if event is None:
            event = GroupMessageEvent(
                time=0,
                self_id=int(self_id),
                post_type='message',
                message_type='group',
                sub_type='normal',
                user_id=int(user_id),
                group_id=int(group_id),
                message_id=int(message_id),
                message=Message(message),
                raw_message=message,
                font=0,
                sender={'user_id': int(user_id)},
            )
        started = await self.start_bingo(event, None)
        return {'success': bool(started), 'message': '逻辑Bingo已开局。' if started else '本次未新建对局。', 'terminal': True}

    @service_message(desc="提交逻辑 Bingo 答案", priority=0, block=False)
    async def handle_group_answer(self, event: GroupMessageEvent, matcher: Matcher = None):
        text = _event_plaintext(event)
        if not re.match(r"^\s*(?:(?:提交\s*)?(?:bingo|逻辑bingo)\s+|我的答案是|我提交|提交答案)", text, flags=re.I):
            return
        if matcher is not None:
            matcher.stop_propagation()
        game = get_bingo_manager().by_group.get(event.group_id)
        if game is None:
            await self.group.send_msg("本群当前没有进行中的逻辑 Bingo。")
            return
        numbers, error = parse_group_answer(text)
        if numbers is None:
            message = await reject_bingo_submission(
                game=game,
                user_id=event.user_id,
                message=error,
            )
            result = {"message": message}
        else:
            result = await submit_answer(
                code=game.code,
                user_id=event.user_id,
                numbers=numbers,
                source_group_id=event.group_id,
            )
        if result.get("message"):
            await self.group.send_msg(result["message"])


async def handle_private_bingo_answer(event: PrivateMessageEvent):
    text = str(_event_plaintext(event) or "")
    if not re.match(r"^\s*(?:我提交\s*)?(?:题号|第|#)?\s*\d{4}题?[，,:：\s]+", text):
        return
    code, numbers, error = parse_private_answer(text)
    try:
        bot = nonebot.get_bots().get(str(event.self_id)) or nonebot.get_bot()
    except Exception:
        return
    if code is None:
        if str(_event_plaintext(event)).strip():
            await bot.send_private_msg(user_id=event.user_id, message=error)
        return
    game = get_bingo_manager().resolve_code(code)
    if game is not None and numbers is None:
        message = await reject_bingo_submission(
            game=game,
            user_id=event.user_id,
            message=error,
        )
        if message:
            await bot.send_private_msg(user_id=event.user_id, message=message)
        return
    result = await submit_answer(
        code=code,
        user_id=event.user_id,
        numbers=numbers or [],
    )
    if result.get("message"):
        await bot.send_private_msg(user_id=event.user_id, message=result["message"])


_private_registered = False


def activate_owned_vendor():
    global _private_registered
    if _private_registered:
        return
    manager = get_bingo_manager()

    @nonebot.get_driver().on_bot_connect
    async def restore_bingo_games():
        await manager.restore()

    matcher = on_message(
        rule=Rule(lambda event: isinstance(event, PrivateMessageEvent)),
        priority=0,
        block=False,
    )

    @matcher.handle()
    async def _(event: PrivateMessageEvent):
        await handle_private_bingo_answer(event)

    _private_registered = True


__all__ = [
    "BingoGameManager",
    "LogicBingoService",
    "activate_owned_vendor",
    "get_bingo_manager",
    "matrix_to_numbers",
    "numbers_to_matrix",
    "parse_group_answer",
    "parse_private_answer",
    "reject_bingo_submission",
    "render_bingo_board",
    "submit_answer",
]
