"""群级汉字与英语 Wordle 游戏服务。"""

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment

from src.support.core import EmptyInput, Services, ai_tool
from src.support.group import Group

from ._wordle import (
    CHINESE_GUESS_LIMIT,
    ChineseGame,
    EnglishGame,
    WordleGameStore,
    chinese_hint,
    english_unused_letters,
    render_chinese_board,
    render_english_board,
)
from .base import BaseService, check_enabled, config_property, service_action


CHINESE_MODE = "chinese"
ENGLISH_MODE = "english"


def _plaintext(arg: Message | None) -> str:
    return arg.extract_plain_text().strip() if arg is not None else ""


class WordleService(BaseService):
    service_type = Services.Wordle
    service_toggle_name = "文字猜词服务"
    default_config = {"enabled": False}
    enabled = config_property("enabled")

    def __init__(self, group: Group):
        super().__init__(group)

    @property
    def store(self) -> WordleGameStore:
        store = getattr(self, "_wordle_store", None)
        if store is None:
            store = WordleGameStore()
            self._wordle_store = store
        return store

    async def _send_board(self, text: str, image: bytes, label: str):
        receipt = await self.group.send_msg(
            Message(MessageSegment.text(text)) + MessageSegment.image(image)
        )
        from src.services._ai.message_bridge import record_group_media_output

        record_group_media_output(
            self.group.group_id,
            text=label,
            image_bytes_list=[image],
            message_result=receipt,
            self_id=getattr(self.group, "self_id", None),
        )

    @staticmethod
    def _chinese_help_text() -> str:
        return (
            "🈶 汉字 Wordle\n"
            "猜一个四字成语，共 10 次机会。\n"
            "青色：汉字或拼音成分位置正确\n"
            "橙色：存在但位置不对\n"
            "灰色：不存在\n\n"
            "/汉字Wordle 开始\n"
            "/汉字Wordle 全力以赴\n"
            "/汉字Wordle 提示\n"
            "/汉字Wordle 结束"
        )

    @staticmethod
    def _english_help_text() -> str:
        return (
            "🔤 英语 Wordle\n"
            "猜一个英文单词，共 6 次机会。\n"
            "绿色：字母和位置正确\n"
            "黄色：字母存在但位置不对\n"
            "灰色：字母不存在\n\n"
            "/英语Wordle 开始 5\n"
            "/英语Wordle apple\n"
            "/英语Wordle 提示\n"
            "/英语Wordle 结束"
        )

    def _new_chinese_game(self) -> ChineseGame:
        return ChineseGame.new()

    def _new_english_game(self, length: int) -> EnglishGame:
        return EnglishGame.new(length)

    def _save_settlement(
        self,
        *,
        event: GroupMessageEvent | None,
        game_id: str,
        game_type: str,
        status: str,
        winner_id: int = 0,
        guesses: list[str] | None = None,
        answer: str = "",
    ) -> None:
        try:
            from src.services.game_records import save_game_settlement

            save_game_settlement(
                bot_id=str(getattr(event, "self_id", 0) or 0),
                group_id=self.group.group_id,
                game=game_type,
                payload={
                    "game_id": game_id,
                    "status": status,
                    "winner_id": int(winner_id or 0),
                    "guesses": list(guesses or []),
                    "answer": answer,
                },
                record_id=game_id,
            )
        except Exception:
            pass

    async def _start_chinese_game(self) -> ChineseGame:
        game = self._new_chinese_game()
        self.store.save(self.group.group_id, CHINESE_MODE, game.to_payload())
        await self._send_board(
            "🈶 汉字 Wordle 已开始。猜一个四字成语，共 10 次机会。",
            render_chinese_board(game),
            "汉字 Wordle 开局",
        )
        return game

    async def _start_english_game(self, length: int) -> EnglishGame:
        game = self._new_english_game(length)
        self.store.save(self.group.group_id, ENGLISH_MODE, game.to_payload())
        await self._send_board(
            f"🔤 英语 Wordle 已开始。单词长度 {length}，共 6 次机会。",
            render_english_board(game),
            "英语 Wordle 开局",
        )
        return game

    @service_action(
        cmd="汉字Wordle",
        aliases={"汉字wordle", "猜成语"},
        need_arg=True,
        desc="汉字 Wordle：开始、猜成语、提示或结束",
    )
    @check_enabled
    async def chinese_wordle(
        self,
        event: GroupMessageEvent,
        arg: Message = None,
    ):
        text = _plaintext(arg)
        payload = self.store.load(self.group.group_id, CHINESE_MODE)
        game = ChineseGame.from_payload(payload) if payload else None

        if not text or text.lower() in {"帮助", "help"}:
            if game is not None:
                await self._send_board(
                    f"🈶 本群汉字 Wordle 进行中，已猜 {len(game.guesses)}/{CHINESE_GUESS_LIMIT} 次。",
                    render_chinese_board(game),
                    "汉字 Wordle 当前棋盘",
                )
            else:
                await self.group.send_msg(self._chinese_help_text())
            return

        if text in {"开始", "开局", "新游戏"}:
            if game is not None:
                await self.group.send_msg("本群已有汉字 Wordle 正在进行。")
                return
            await self._start_chinese_game()
            return

        if game is None:
            await self.group.send_msg(
                "本群当前没有汉字 Wordle。发送 /汉字Wordle 开始 开局。"
            )
            return

        if text in {"提示", "hint"}:
            await self._send_board(
                f"🈶 汉字 Wordle 提示：{chinese_hint(game)}\n"
                f"已猜 {len(game.guesses)}/{CHINESE_GUESS_LIMIT} 次。",
                render_chinese_board(game),
                "汉字 Wordle 提示",
            )
            return

        if text in {"结束", "放弃"}:
            self.store.delete(self.group.group_id, CHINESE_MODE)
            await self._send_board(
                f"🈶 汉字 Wordle 已结束。\n答案：{game.answer}\n释义：{game.explanation}",
                render_chinese_board(game),
                "汉字 Wordle 结束",
            )
            self._save_settlement(
                event=event,
                game_id=game.game_id,
                game_type="chinese_wordle",
                status="abandoned",
                guesses=game.guesses,
                answer=game.answer,
            )
            return

        result = game.guess(text)
        if result == "invalid":
            await self.group.send_msg("请输入一个四字汉字词语。")
            return
        if result == "illegal":
            await self.group.send_msg("词库里没有这个四字成语。")
            return
        if result == "duplicate":
            await self.group.send_msg("这个成语本轮已经猜过了。")
            return

        if result in {"won", "lost"}:
            self.store.delete(self.group.group_id, CHINESE_MODE)
            prefix = "🎉 猜中了！" if result == "won" else "⌛ 10 次机会已用完。"
            self._save_settlement(
                event=event,
                game_id=game.game_id,
                game_type="chinese_wordle",
                status=result,
                winner_id=event.user_id if result == "won" else 0,
                guesses=game.guesses,
                answer=game.answer,
            )
            await self._send_board(
                f"{prefix}\n答案：{game.answer}\n释义：{game.explanation}",
                render_chinese_board(game),
                "汉字 Wordle 结算",
            )
            return

        self.store.save(self.group.group_id, CHINESE_MODE, game.to_payload())
        await self._send_board(
            f"🈶 已记录「{text}」，还剩 {CHINESE_GUESS_LIMIT - len(game.guesses)} 次。",
            render_chinese_board(game),
            f"汉字 Wordle 猜测：{text}",
        )

    @service_action(
        cmd="英语Wordle",
        aliases={"英语wordle", "猜单词"},
        need_arg=True,
        desc="英语 Wordle：开始、猜单词、提示或结束",
    )
    @check_enabled
    async def english_wordle(
        self,
        event: GroupMessageEvent,
        arg: Message = None,
    ):
        text = _plaintext(arg)
        payload = self.store.load(self.group.group_id, ENGLISH_MODE)
        game = EnglishGame.from_payload(payload) if payload else None

        if not text or text.lower() in {"帮助", "help"}:
            if game is not None:
                await self._send_board(
                    f"🔤 本群英语 Wordle 进行中，已猜 {len(game.guesses)}/6 次。",
                    render_english_board(game),
                    "英语 Wordle 当前棋盘",
                )
            else:
                await self.group.send_msg(self._english_help_text())
            return

        parts = text.split()
        if parts[0] in {"开始", "开局", "新游戏"}:
            if game is not None:
                await self.group.send_msg("本群已有英语 Wordle 正在进行。")
                return
            length = 5
            if len(parts) >= 2:
                try:
                    length = int(parts[1])
                except ValueError:
                    await self.group.send_msg("单词长度必须是 4 到 12 的整数。")
                    return
            if not 4 <= length <= 12:
                await self.group.send_msg("单词长度必须是 4 到 12。")
                return
            await self._start_english_game(length)
            return

        if game is None:
            await self.group.send_msg(
                "本群当前没有英语 Wordle。发送 /英语Wordle 开始 5 开局。"
            )
            return

        if text.lower() in {"提示", "hint"}:
            await self._send_board(
                f"🔤 英语 Wordle 提示\n"
                f"未使用字母：{english_unused_letters(game.guesses) or '无'}\n"
                f"已猜 {len(game.guesses)}/6 次。",
                render_english_board(game),
                "英语 Wordle 提示",
            )
            return

        if text in {"结束", "放弃"}:
            self.store.delete(self.group.group_id, ENGLISH_MODE)
            await self._send_board(
                f"🔤 英语 Wordle 已结束。\n答案：{game.answer}",
                render_english_board(game),
                "英语 Wordle 结束",
            )
            self._save_settlement(
                event=event,
                game_id=game.game_id,
                game_type="english_wordle",
                status="abandoned",
                guesses=game.guesses,
                answer=game.answer,
            )
            return

        result = game.guess(text)
        if result == "invalid":
            await self.group.send_msg(
                f"请输入长度为 {len(game.answer)} 的英文单词。"
            )
            return
        if result == "illegal":
            await self.group.send_msg("词库里没有这个英文单词。")
            return
        if result == "duplicate":
            await self.group.send_msg("这个单词本轮已经猜过了。")
            return

        if result in {"won", "lost"}:
            self.store.delete(self.group.group_id, ENGLISH_MODE)
            prefix = "🎉 猜中了！" if result == "won" else "⌛ 6 次机会已用完。"
            self._save_settlement(
                event=event,
                game_id=game.game_id,
                game_type="english_wordle",
                status=result,
                winner_id=event.user_id if result == "won" else 0,
                guesses=game.guesses,
                answer=game.answer,
            )
            await self._send_board(
                f"{prefix}\n答案：{game.answer}",
                render_english_board(game),
                "英语 Wordle 结算",
            )
            return

        self.store.save(self.group.group_id, ENGLISH_MODE, game.to_payload())
        await self._send_board(
            f"🔤 已记录「{text}」，还剩 {6 - len(game.guesses)} 次。",
            render_english_board(game),
            f"英语 Wordle 猜测：{text}",
        )

    @ai_tool(
        name="start_chinese_wordle",
        category="wordle",
        input_model=EmptyInput,
        desc="用户明确要开始汉字 Wordle/猜成语游戏时调用。程序会创建群内对局并发送空棋盘。",
    )
    async def start_chinese_wordle_core(
        self,
        user_id: int,
        group_id: int,
        **kwargs,
    ):
        if not self.enabled:
            return {"success": False, "message": self.get_disabled_tool_message()}
        if self.store.load(self.group.group_id, CHINESE_MODE):
            return {"success": False, "message": "本群已有汉字 Wordle 正在进行。"}
        await self._start_chinese_game()
        return {"success": True, "message": "汉字 Wordle 已开始。", "terminal": True}

    @ai_tool(
        name="show_chinese_wordle_help",
        category="wordle",
        input_model=EmptyInput,
        desc="用户询问汉字 Wordle/猜成语规则时调用，只回答规则，不创建游戏。",
    )
    async def show_chinese_wordle_help_core(self, **kwargs):
        return {"success": True, "message": self._chinese_help_text()}

    @ai_tool(
        name="start_english_wordle",
        category="wordle",
        parameters={
            "type": "object",
            "properties": {
                "length": {
                    "type": "integer",
                    "description": "单词长度，4 到 12，默认 5",
                    "default": 5,
                }
            },
            "required": [],
        },
        desc="用户明确要开始英语 Wordle 时调用。默认五字母，共六次机会。",
    )
    async def start_english_wordle_core(
        self,
        user_id: int,
        group_id: int,
        length: int = 5,
        **kwargs,
    ):
        if not self.enabled:
            return {"success": False, "message": self.get_disabled_tool_message()}
        if not 4 <= int(length) <= 12:
            return {"success": False, "message": "单词长度必须是 4 到 12。"}
        if self.store.load(self.group.group_id, ENGLISH_MODE):
            return {"success": False, "message": "本群已有英语 Wordle 正在进行。"}
        await self._start_english_game(int(length))
        return {"success": True, "message": "英语 Wordle 已开始。", "terminal": True}

    @ai_tool(
        name="show_english_wordle_help",
        category="wordle",
        input_model=EmptyInput,
        desc="用户询问英语 Wordle 规则时调用，只回答规则，不创建游戏。",
    )
    async def show_english_wordle_help_core(self, **kwargs):
        return {"success": True, "message": self._english_help_text()}


__all__ = ["WordleService"]
