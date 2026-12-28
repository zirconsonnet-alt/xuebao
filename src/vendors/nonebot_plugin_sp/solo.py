"""一个群友即可开始的 AI 主持游戏：雪豹亲自主持或作为玩家陪玩。"""

import asyncio
from dataclasses import asdict
import inspect
import json
from pathlib import Path
import random
import re
import tempfile
import time
from types import SimpleNamespace
import uuid

import nonebot
from nonebot import on_message
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment
from nonebot.internal.rule import Rule
from nonebot.typing import T_State

from . import ai_host
from .game import TurtleSoupGame, TurtleSoupGameManager
from .question_bank import Puzzle, candidates, load_puzzles, topic
from .intents import is_question, source_text
from src.support.economy_rewards import award_game_win
from src.support.achievements import (
    format_new_achievements,
    record_game_result,
)
from src.services.game_records import save_game_settlement


STATE_DIR = Path('data/turtle_soup/games')


def _call_ai_host(func, *args, scope):
    try:
        parameters = inspect.signature(func).parameters.values()
        accepts_scope = any(
            parameter.name == "scope"
            or parameter.kind == inspect.Parameter.VAR_KEYWORD
            for parameter in parameters
        )
    except (TypeError, ValueError):
        accepts_scope = False
    if accepts_scope:
        return func(*args, scope=scope)
    return func(*args)


class StartRejected(ValueError):
    """只包含可以直接告知发起者的开局校验结果。"""


def _saved_game(group_id, self_id, *, include_ended=True):
    game = TurtleSoupGameManager().active_games.get(int(group_id))
    if isinstance(game, SoloTurtleSoupGame) and game.self_id == str(self_id):
        return game if game.game_is_running or include_ended else None
    if game is not None or not include_ended:
        return None
    path = STATE_DIR / f'{int(self_id)}-{int(group_id)}.json'
    try:
        game = SoloTurtleSoupGame.restore(path)
        if not game.game_is_running:
            return game
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def public_game_state(group_id, self_id):
    game = _saved_game(group_id, self_id)
    return game.public_state() if game is not None else None


def chat_game_state(group_id, self_id, *, include_ended=True):
    game = _saved_game(group_id, self_id, include_ended=include_ended)
    if game is None:
        return None
    value = game.public_state()
    if game.mode == 'host' and game.game_is_running and game._started and game.puzzle is not None:
        value['host_bottom'] = game.puzzle.bottom
    return value


class SoloTurtleSoupGame(TurtleSoupGame):
    def __init__(self, group_id: int, player_id: int, self_id: str, *, mode='host', points_db=None, request_id=0):
        if mode not in {'host', 'companion'}:
            raise ValueError('未知海龟汤模式')
        super().__init__(group_id, int(self_id), "主持人" if mode == 'companion' else "雪豹", 0, 0)
        self.mode = mode
        self._points_db = points_db
        self._started = False
        self._charged = False
        self.charge_key = f'turtle_soup:{self_id}:{group_id}:{player_id}:{request_id or uuid.uuid4().hex}'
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
                     revealed=self._revealed, winner=self.winner, mode=self.mode,
                     max_questions=self.max_questions, remaining_questions=self.remaining_questions,
                     started=self._started, charge_key=self.charge_key)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=STATE_DIR, delete=False) as output:
            json.dump(value, output, ensure_ascii=False)
            temporary = Path(output.name)
        temporary.replace(self.state_path)

    @classmethod
    def restore(cls, path):
        value = json.loads(path.read_text(encoding='utf-8'))
        game = cls(int(value['group_id']), int(value['player_id']), str(value['self_id']), mode=value.get('mode', 'host'))
        fields = value['puzzle']
        fields['hints'] = tuple(fields.get('hints', []))
        fields['sources'] = tuple(fields.get('sources', []))
        game.puzzle = ai_host.simplified_puzzle(Puzzle(**fields))
        if not game.puzzle.surface or not game.puzzle.bottom:
            raise ValueError('游戏快照缺少题目')
        game.records = value['records']
        for record in game.records:
            for key in ('hint', 'answer'):
                if isinstance(record.get(key), str):
                    record[key] = ai_host.simplify(record[key])
        game.hint_index = int(value['hint_index'])
        game.last_player_activity = float(value['last_player_activity'])
        game.game_is_running = bool(value['running'])
        game._revealed = bool(value['revealed'])
        game.winner = value.get('winner')
        game.max_questions = int(value.get('max_questions', 0))
        game.remaining_questions = int(value.get('remaining_questions', 0))
        game._started = bool(value.get('started', True))
        game.charge_key = value.get('charge_key', game.charge_key)
        return game

    def public_state(self):
        if self.puzzle is None or self.game_is_running and not self._started:
            return {'status': 'preparing', 'player_id': self.player_id, 'mode': self.mode}
        value = dict(source='turtle_soup_host', mode=self.mode, status='running' if self.game_is_running else 'ended', player_id=self.player_id,
                     puzzle_id=self.puzzle.id, title=self.puzzle.title, surface=self.puzzle.surface,
                     sources=self.puzzle.sources, topic=topic(self.puzzle), difficulty_questions=self.max_questions,
                     max_questions=self.max_questions, remaining_questions=self.remaining_questions,
                     records=[dict(record, source='turtle_soup_host') for record in self.records[-30:]],
                     end_conditions=['已确认线索和本次提问合起来还原核心真相时自动结束',
                                     '提问次数用尽', '发起者要求结束', '连续10分钟没有有效游戏操作自动结束'])
        if self._revealed:
            value['published_bottom'] = self.puzzle.bottom
        return value

    @staticmethod
    def intent(text: str) -> str:
        text = text.strip().lstrip("/*／").strip()
        text = re.sub(r'^(?:主持人|雪豹)[，,\s：:]*', '', text)
        plain = text.rstrip("。！!？?～~ ")
        if re.fullmatch(r"(?:结束(?:游戏)?|不玩了|不想玩了|停止(?:游戏)?|退出(?:游戏)?)(?:吧|了)?", plain):
            return "end"
        if plain in {"提示", "给个提示", "给我提示", "提示一下", "来个提示"}:
            return "hint"
        if re.fullmatch(r'(?:请|麻烦)?(?:给|来)(?:我|我们|大家)?(?:一点|点|个|一个)?提示(?:吧|一下)?', plain):
            return 'hint'
        if re.fullmatch(r'(?:(?:我|我们)?(?:猜不出来|不玩了)[，,\s]*)?(?:你)?(?:请)?(?:公布|揭晓|给出)(?:本题|本局)?(?:汤底|答案)(?:吧|了)?', plain):
            return 'end'
        if plain in {"汤面", "线索"}:
            return plain
        if is_question(text):
            return "question"
        return ""

    def accepts(self, event) -> bool:
        return self.in_scope(event) and bool(self.intent(event.get_plaintext()))

    def in_scope(self, event) -> bool:
        return (isinstance(event, GroupMessageEvent)
                and event.group_id == self.group_id and str(event.self_id) == self.self_id
                and event.user_id != self.host_id and self.game_is_running and self._started)

    def _ai_scope(self, event=None):
        from src.services._ai.model_requests import (
            current_model_run,
            current_task_id,
            stable_task_id,
            task_id_for_event,
        )

        run = current_model_run()
        self_id = str(
            getattr(run, "bot_id", "")
            or getattr(event, "self_id", "")
            or self.self_id
            or ""
        )
        group_id = (
            getattr(run, "group_id", "")
            or getattr(event, "group_id", "")
            or self.group_id
        )
        user_id = (
            getattr(run, "user_id", "")
            or getattr(event, "user_id", "")
            or self.player_id
        )
        task_id = current_task_id()
        if not task_id and event is not None:
            task_id = task_id_for_event("turtle_soup", event)
        if not task_id:
            task_id = stable_task_id(
                "turtle_soup",
                self_id,
                group_id,
                user_id,
                getattr(self, "charge_key", ""),
            )
        return {
            "self_id": self_id,
            "group_id": group_id,
            "user_id": user_id,
            "task_id": task_id,
        }

    async def resolve_action(self, event):
        text = source_text(event)
        action = self.intent(text)
        if text.startswith(('/', '*', '／')):
            return action if action in {'end', 'hint', '汤面', '线索'} else ''
        if not text.strip('?？ \t\n'):
            return ''
        if self.mode == 'companion' and not text.startswith('主持人'):
            original = getattr(event, 'original_message', event.get_message())
            at_snow = any(segment.type == 'at' and str(segment.data.get('qq')) == self.self_id for segment in original)
            if at_snow or re.match(r'^雪豹[，,\s：:]|^雪豹(?:你|给|帮|陪)', text):
                return ''
        if action in {'end', 'hint', '汤面', '线索'}:
            return action
        # 其他已注册指令也优先交给原有处理器。
        from src.services._ai.conversation_runtime import _is_command
        if _is_command(None, text):
            return ''
        if is_question(text):
            return 'question'
        action = await _call_ai_host(
            ai_host.classify_message,
            self.public_state(),
            text,
            scope=self._ai_scope(event),
        )
        return '' if action == 'question' else action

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
        ai_scope = self._ai_scope()
        try:
            restored = self._started
            if self.puzzle is None:
                puzzles = candidates(await asyncio.to_thread(load_puzzles), self._points_db, self.self_id)
                if not puzzles:
                    raise ValueError("没有可用题目")
                self.puzzle = await _call_ai_host(
                    ai_host.prepare_chinese,
                    random.choice(puzzles),
                    scope=ai_scope,
                )
            # 在公开汤面前确认主持模型已配置。
            from src.support.ai import get_llm_models_to_try, has_llm_upstream_for_model
            if not any(has_llm_upstream_for_model(model) for model in get_llm_models_to_try()):
                raise ValueError("未配置主持模型")
            if self.max_questions <= 0:
                self.max_questions = await _call_ai_host(
                    ai_host.assess_question_limit,
                    self.puzzle,
                    scope=ai_scope,
                )
                self.remaining_questions = max(0, self.max_questions - sum('answer' in record for record in self.records))
            matcher = on_message(rule=Rule(self.route_message), priority=0, block=True)
            matcher.append_handler(self.handle_message)
            if not restored:
                self._charge_start()
                self.last_player_activity = time.time()
                rules = (
                    '雪豹亲自主持。向雪豹提问或求提示。'
                    if self.mode == 'host' else
                    '独立主持人出题，雪豹陪大家猜，不知道汤底。\n找主持请称呼“主持人”；找雪豹讨论请称呼“雪豹”。'
                )
                await self.send(MessageSegment.text(
                    f"🐢 {self.puzzle.title}\n{self.puzzle.surface}\n\n"
                    f"{rules}\n正式提问须以问号结尾，纯问号不算；本局共可问{self.max_questions}次，按本题难度设定。\n"
                    "提示：/提示；记录：/线索；题面：/汤面。\n"
                    "发起者说“结束吧”或“公布汤底”可结束并公布答案。开局消耗5积分。"
                ))
                self._started = True
                try:
                    self.save_state()
                except Exception:
                    self._started = False
                    raise
                try:
                    if hasattr(self._points_db, "upsert_service_state_entry"):
                        self._points_db.upsert_service_state_entry("turtle_soup", "recent", self.self_id,
                            {"id": self.puzzle.id, "topic": topic(self.puzzle), "questions": self.max_questions})
                except Exception:
                    import logging
                    logging.getLogger(__name__).warning("海龟汤近期选题记录写入失败")
            if self.remaining_questions <= 0:
                await self.finish_game('提问次数已用尽，游戏结束。')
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
        except StartRejected as exc:
            self.game_is_running = False
            self._refund_start()
            await self.send(str(exc))
        except asyncio.CancelledError:
            if not self._started:
                self._refund_start()
            raise
        except Exception:
            self.game_is_running = False
            if self._started:
                self.save_state()
            else:
                self._refund_start()
            # 不把含汤底的上游响应或异常文本发到群中。
            await self.send("海龟汤启动失败，请检查题库和 DeepSeek 配置后重试。")
        finally:
            self.game_is_running = False
            if matcher is not None:
                matcher.destroy()
            manager = TurtleSoupGameManager()
            if manager.active_games.get(self.group_id) is self:
                manager.end_game(self.group_id)

    def _charge_start(self):
        from src.support.points import format_points_insufficient_message
        if self._points_db is None:
            from src.support.group import group_context_factory
            self._points_db = group_context_factory.get_group(self.group_id, self_id=self.self_id).db
        if self._points_db.get_points_refund(user_id=self.player_id, idempotency_key=self.charge_key):
            raise StartRejected('本次请求已退分，请重新发起。')
        allowed, balance, already = self._points_db.apply_points_cost(
            user_id=self.player_id, cost_points=5, reason='turtle_soup_start',
            ref_type='turtle_soup', ref_id=self.charge_key, idempotency_key=self.charge_key,
        )
        if not allowed:
            raise StartRejected(format_points_insufficient_message(required_points=5, current_balance=balance, action_label='海龟汤开局'))
        if already:
            raise StartRejected('本次开局请求已处理，请重新发起。')
        self._charged = True

    def _refund_start(self):
        if self._charged and self._points_db is not None:
            self._points_db.refund_points_cost(user_id=self.player_id, idempotency_key=self.charge_key)
            self._charged = False

    async def send(self, message):
        if self.mode == 'companion':
            message = Message('🐢 主持人：') + message
        receipt = await super().send(message)
        if receipt is None:
            raise RuntimeError('主持消息发送失败')
        return receipt

    def _record_finished_achievements(self) -> str:
        participant_ids = {
            int(self.player_id),
            *(
                int(record["user_id"])
                for record in self.records
                if record.get("user_id") is not None
            ),
        }
        if self.winner is not None:
            participant_ids.add(int(self.winner))
        achievement_unlocks = []
        for user_id in participant_ids:
            achievement_unlocks.extend(record_game_result(
                user_id,
                'turtle_soup',
                won=user_id == self.winner,
                game_id=f'turtle_soup:{self.charge_key}',
                group_id=self.group_id,
            ))
        return format_new_achievements(
            achievement_unlocks,
            {
                user_id: str(MessageSegment.at(user_id))
                for user_id in participant_ids
            },
        )

    async def finish_game(self, reason: str):
        if self._revealed or not self.game_is_running:
            return
        self.game_is_running = False
        self._revealed = True
        self.save_state()
        achievement_text = self._record_finished_achievements()
        final_message = Message(MessageSegment.text(f"{reason}\n\n"))
        if achievement_text:
            # 只解析程序生成的成就提及，题库文字始终作为纯文本发送。
            final_message += Message(achievement_text)
            final_message += MessageSegment.text("\n\n")
        final_message += MessageSegment.text(f"汤底：\n{self.puzzle.bottom}")
        try:
            await self.send(final_message)
        finally:
            try:
                bot_id = str(getattr(nonebot.get_bot(), 'self_id', 'default'))
            except Exception:
                bot_id = 'default'
            try:
                participant_ids = {
                    int(self.player_id),
                    *(
                        int(record["user_id"])
                        for record in self.records
                        if record.get("user_id") is not None
                    ),
                }
                save_game_settlement(
                    bot_id=bot_id,
                    group_id=self.group_id,
                    game='turtle_soup',
                    record_id=self.charge_key,
                    participants=[
                        *[
                            {'user_id': user_id, 'role': '发起者' if user_id == int(self.player_id) else '参与者', 'is_ai': False}
                            for user_id in sorted(participant_ids)
                        ],
                        {'user_id': int(self.host_id), 'name': self.host_name, 'role': '主持人', 'is_ai': True},
                    ],
                    result={
                        'winner': int(self.winner) if self.winner is not None else 0,
                        'reason': reason,
                        'solved': self.winner is not None,
                    },
                    key_events=[
                        record.get('hint') or f"问：{record.get('question', '')} 答：{record.get('answer', '')}"
                        for record in self.records[-20:]
                    ],
                    details={
                        'mode': self.mode,
                        'title': self.puzzle.title,
                        'surface': self.puzzle.surface,
                        'bottom': self.puzzle.bottom,
                        'remaining_questions': self.remaining_questions,
                    },
                )
            except Exception:
                pass
            try:
                if self.winner is not None:
                    award_game_win(
                        bot_id=bot_id,
                        group_id=self.group_id,
                        user_id=int(self.winner),
                        game='turtle_soup',
                        event_id=f'turtle_soup:{self.charge_key}',
                    )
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
            from src.support.authorization import offer
            from src.services.registry import service_manager
            group = service_manager.get_group(event.group_id, self_id=event.self_id)

            async def finish():
                if self.game_is_running and self.in_scope(event):
                    await self.finish_game("游戏结束。")
                else:
                    return {"message": "本局已经结束。"}

            return await offer(group, event, "结束海龟汤", "结束本局并公布真实汤底。", finish)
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
        if not is_question(question):
            return
        if self.remaining_questions <= 0:
            await self.finish_game('提问次数已用尽，游戏结束。')
            return
        try:
            result = await _call_ai_host(
                ai_host.answer_question,
                self.puzzle,
                self.records,
                question,
                scope=self._ai_scope(event),
            )
        except Exception:
            if self.game_is_running:
                await self.send("暂时无法判断，请稍后重试。")
            return
        if not self.game_is_running:
            return
        self.records.append({"user_id": event.user_id, "question": question, "answer": result["answer"]})
        self.remaining_questions -= 1
        self.save_state()
        if result["solved"]:
            self.winner = event.user_id
            await self.finish_game("猜中了，游戏结束！")
        else:
            await self.send(MessageSegment.reply(event.message_id) + MessageSegment.text(
                f'{result["answer"]}（剩余{self.remaining_questions}次）'))
            if self.remaining_questions == 0:
                await self.finish_game('提问次数已用尽，游戏结束。')

    async def ask_as_companion(self, question: str):
        if self.mode != 'companion' or not self.game_is_running or not self._started or not is_question(question):
            return {'success': False, 'message': '仅陪玩中的雪豹可提交以问号结尾的正式问题。'}
        async with self._lock:
            if not self.game_is_running:
                return {'success': False, 'message': '本局已结束。'}
            receipt = await super().send(Message(f'雪豹：主持人，{question}'))
            if not receipt:
                return {'success': False, 'message': '雪豹的提问未发送，请稍后重试。'}
            self.last_player_activity = time.time()
            self.save_state()
            event = SimpleNamespace(user_id=self.host_id, message_id=receipt['message_id'], get_plaintext=lambda: question)
            before = len(self.records)
            await self.handle_question(event)
            if len(self.records) == before:
                return {'success': False, 'message': '主持暂时无法判断，未扣提问次数。'}
        return {'success': True, 'message': '雪豹的提问和主持回答已发送。', 'terminal': True}

    async def hint_handler(self, event: GroupMessageEvent):
        try:
            hint = (self.puzzle.hints[self.hint_index] if self.hint_index < len(self.puzzle.hints)
                    else await _call_ai_host(
                        ai_host.generate_hint,
                        self.puzzle,
                        self.records,
                        scope=self._ai_scope(event),
                    ))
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
            receipt = await bot.send_group_forward_msg(group_id=self.group_id, messages=[
                MessageSegment.node_custom(user_id=self.host_id, nickname=self.host_name,
                                           content=Message(MessageSegment.text(content)))
                for content in contents[start:start + 50]
            ])
            from src.support.tool_delivery import record_delivery
            record_delivery(receipt, kind='forward')
