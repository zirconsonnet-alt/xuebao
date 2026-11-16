"""一个群友即可开始的雪豹主持模式。"""

import asyncio
from dataclasses import asdict
import json
from pathlib import Path
import random
import re
import tempfile
import time

import nonebot
from nonebot import on_message
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment
from nonebot.internal.rule import Rule
from nonebot.typing import T_State

from . import ai_host
from .game import TurtleSoupGame, TurtleSoupGameManager
from .question_bank import Puzzle, load_puzzles


STATE_DIR = Path('data/turtle_soup/games')


def public_game_state(group_id, self_id):
    game = TurtleSoupGameManager().active_games.get(int(group_id))
    if isinstance(game, SoloTurtleSoupGame) and game.self_id == str(self_id):
        return game.public_state()
    if game is not None:
        return None
    path = STATE_DIR / f'{int(self_id)}-{int(group_id)}.json'
    try:
        game = SoloTurtleSoupGame.restore(path)
        if not game.game_is_running:
            return game.public_state()
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


class SoloTurtleSoupGame(TurtleSoupGame):
    def __init__(self, group_id: int, player_id: int, self_id: str):
        super().__init__(group_id, int(self_id), "雪豹", 0, 9999)
        self.self_id = str(self_id)
        self.player_id = player_id
        self.puzzle = None
        self.records = []
        self.hint_index = 0
        self.last_player_activity = time.time()
        self._lock = asyncio.Lock()
        self._ended = asyncio.Event()
        self._revealed = False

    @property
    def state_path(self):
        return STATE_DIR / f'{int(self.self_id)}-{self.group_id}.json'

    def save_state(self):
        if self.puzzle is None:
            return
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        value = dict(group_id=self.group_id, self_id=self.self_id, player_id=self.player_id,
                     puzzle=asdict(self.puzzle), records=self.records, hint_index=self.hint_index,
                     last_player_activity=self.last_player_activity, running=self.game_is_running,
                     revealed=self._revealed, winner=self.winner)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=STATE_DIR, delete=False) as output:
            json.dump(value, output, ensure_ascii=False)
            temporary = Path(output.name)
        temporary.replace(self.state_path)

    @classmethod
    def restore(cls, path):
        value = json.loads(path.read_text(encoding='utf-8'))
        game = cls(int(value['group_id']), int(value['player_id']), str(value['self_id']))
        fields = value['puzzle']
        fields['hints'] = tuple(fields.get('hints', []))
        fields['sources'] = tuple(fields.get('sources', []))
        game.puzzle = Puzzle(**fields)
        if not game.puzzle.surface or not game.puzzle.bottom:
            raise ValueError('游戏快照缺少题目')
        game.records = value['records']
        game.hint_index = int(value['hint_index'])
        game.last_player_activity = float(value['last_player_activity'])
        game.game_is_running = bool(value['running'])
        game._revealed = bool(value['revealed'])
        game.winner = value.get('winner')
        return game

    def public_state(self):
        if self.puzzle is None:
            return {'status': 'preparing', 'player_id': self.player_id}
        value = dict(status='running' if self.game_is_running else 'ended', player_id=self.player_id,
                     puzzle_id=self.puzzle.id, title=self.puzzle.title, surface=self.puzzle.surface,
                     sources=self.puzzle.sources, records=self.records[-30:],
                     end_conditions=['已确认线索和本次提问合起来还原核心真相时自动结束',
                                     '发起者要求结束', '连续10分钟没有有效游戏操作自动结束'])
        if self._revealed:
            value['published_bottom'] = self.puzzle.bottom
        return value

    @staticmethod
    def intent(text: str) -> str:
        text = text.strip().lstrip("/*／").strip()
        plain = text.rstrip("。！!？?～~ ")
        if re.fullmatch(r"(?:结束(?:游戏)?|不玩了|不想玩了|停止(?:游戏)?|退出(?:游戏)?)(?:吧|了)?", plain):
            return "end"
        if plain in {"提示", "给个提示", "给我提示", "提示一下", "来个提示"}:
            return "hint"
        if plain in {"汤面", "线索"}:
            return plain
        if re.search(r'[\w\u3400-\u9fff]', text) and text.endswith(("?", "？")):
            return "question"
        return ""

    def accepts(self, event) -> bool:
        return self.in_scope(event) and bool(self.intent(event.get_plaintext()))

    def in_scope(self, event) -> bool:
        return (isinstance(event, GroupMessageEvent)
                and event.group_id == self.group_id and str(event.self_id) == self.self_id
                and event.user_id != self.host_id and self.game_is_running)

    async def resolve_action(self, event):
        text = event.get_plaintext().strip()
        action = self.intent(text)
        if text.startswith(('/', '*', '／')):
            return action if action in {'end', 'hint', '汤面', '线索'} else ''
        if not re.search(r'[\w\u3400-\u9fff]', text):
            return ''
        if action in {'end', 'hint', '汤面', '线索'}:
            return action
        # 其他已注册指令也优先交给原有处理器。
        from src.services._ai.conversation_runtime import _is_command
        if _is_command(None, text):
            return ''
        return await ai_host.classify_message(self.public_state(), text)

    async def route_message(self, event: GroupMessageEvent, state: T_State):
        if not self.in_scope(event):
            return False
        try:
            action = await self.resolve_action(event)
        except Exception:
            # 本局仍在，不允许问答故障退回普通聊天后编造汤底。
            if self.intent(event.get_plaintext()) == 'question' or re.search(r'汤底|公布.*答案', event.get_plaintext()):
                action = 'unavailable'
            else:
                return False
        state['_turtle_soup_action'] = action
        return bool(action)

    async def start_game(self):
        matcher = None
        try:
            restored = self.puzzle is not None
            if not restored:
                puzzles = await asyncio.to_thread(load_puzzles)
                if not puzzles:
                    raise ValueError("没有可用题目")
                self.puzzle = await ai_host.prepare_chinese(random.choice(puzzles))
            # 在公开汤面前确认主持模型已配置。
            from src.support.ai import get_llm_models_to_try, has_llm_upstream_for_model
            if not any(has_llm_upstream_for_model(model) for model in get_llm_models_to_try()):
                raise ValueError("未配置主持模型")
            matcher = on_message(rule=Rule(self.route_message), priority=0, block=True)
            matcher.append_handler(self.handle_message)
            if not restored:
                self.last_player_activity = time.time()
                self.save_state()
                await self.send(MessageSegment.text(
                    f"🐢 {self.puzzle.title}\n{self.puzzle.surface}\n\n"
                    "雪豹主持，大家都可直接提问，不必加问号。\n"
                    "提示：/提示；记录：/线索；题面：/汤面。\n"
                    "发起者说“结束吧”或“公布汤底”可结束并公布答案。"
                ))
            warned = False
            while self.game_is_running:
                inactive = time.time() - self.last_player_activity
                if inactive >= 600:
                    await self.finish_game("10分钟无人参与，游戏结束。")
                    break
                if inactive >= 540 and not warned:
                    await self.send("1分钟内无人参与将结束游戏。")
                    warned = True
                if inactive < 540:
                    warned = False
                try:
                    await asyncio.wait_for(self._ended.wait(), timeout=1)
                except asyncio.TimeoutError:
                    pass
            await self._ended.wait()
        except Exception:
            self.game_is_running = False
            self.save_state()
            # 不把含汤底的上游响应或异常文本发到群中。
            await self.send("海龟汤启动失败，请检查题库和 DeepSeek 配置后重试。")
        finally:
            self.game_is_running = False
            if matcher is not None:
                matcher.destroy()
            manager = TurtleSoupGameManager()
            if manager.active_games.get(self.group_id) is self:
                manager.end_game(self.group_id)

    async def finish_game(self, reason: str):
        if self._revealed or not self.game_is_running:
            return
        self.game_is_running = False
        self._revealed = True
        self.save_state()
        try:
            await self.send(MessageSegment.text(f"{reason}\n\n汤底：\n{self.puzzle.bottom}"))
        finally:
            self._ended.set()

    async def handle_message(self, event: GroupMessageEvent, state: T_State = None):
        if not self.in_scope(event):
            return
        action = (state or {}).get('_turtle_soup_action') or await self.resolve_action(event)
        await self.perform_action(event, action)

    async def perform_action(self, event, action):
        if not self.in_scope(event) or not action:
            return
        if action == 'unavailable':
            await self.send('暂时无法判断本局操作，请稍后重试；也可用 /提示 或 /结束。')
            return
        if action == "end":
            if event.user_id != self.player_id:
                await self.send("只有本局发起者可以主动结束。")
                return
            self.last_player_activity = time.time()
            await self.finish_game("游戏结束。")
            return
        self.last_player_activity = time.time()
        self.save_state()
        async with self._lock:
            if not self.game_is_running:
                return
            if action == "汤面":
                await self.soup_handler()
            elif action == "线索":
                await self.recorder_handler()
            elif action == "hint":
                await self.hint_handler(event)
            elif action == "question":
                await self.handle_question(event)

    async def handle_question(self, event: GroupMessageEvent):
        question = event.get_plaintext().strip()
        try:
            result = await ai_host.answer_question(self.puzzle, self.records, question)
        except Exception:
            if self.game_is_running:
                await self.send("暂时无法判断，请稍后重试。")
            return
        if not self.game_is_running:
            return
        self.records.append({"user_id": event.user_id, "question": question, "answer": result["answer"]})
        self.save_state()
        if result["solved"]:
            self.winner = event.user_id
            await self.finish_game("猜中了，游戏结束！")
        else:
            await self.send(MessageSegment.reply(event.message_id) + MessageSegment.text(result["answer"]))

    async def hint_handler(self, event: GroupMessageEvent):
        try:
            hint = (self.puzzle.hints[self.hint_index] if self.hint_index < len(self.puzzle.hints)
                    else await ai_host.generate_hint(self.puzzle, self.records))
        except Exception:
            if self.game_is_running:
                await self.send("暂时无法生成提示，请稍后重试。")
            return
        if not self.game_is_running:
            return
        self.hint_index += 1
        self.records.append({"hint": hint})
        self.save_state()
        await self.send(MessageSegment.text(f"提示：{hint}"))

    async def soup_handler(self):
        await self.send(MessageSegment.text(f"{self.puzzle.title}\n{self.puzzle.surface}"))

    async def recorder_handler(self):
        bot = nonebot.get_bot(self.self_id)
        contents = [f"{self.puzzle.title}\n{self.puzzle.surface}"]
        contents.extend(record.get("hint") or f"问：{record['question']}\n答：{record['answer']}"
                        for record in self.records)
        # 分段转发完整记录，避免单条群消息过长；线索中始终不放汤底。
        for start in range(0, len(contents), 50):
            await bot.send_group_forward_msg(group_id=self.group_id, messages=[
                MessageSegment.node_custom(user_id=self.host_id, nickname="雪豹主持",
                                           content=Message(MessageSegment.text(content)))
                for content in contents[start:start + 50]
            ])
