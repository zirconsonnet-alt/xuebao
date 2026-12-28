import asyncio
import nonebot
import random
import uuid
from typing import Optional
from functools import partial
from arclet.alconna import Arparma, Alconna
from nonebot.internal.matcher import Matcher
from nonebot.internal.rule import Rule
from nonebot import logger, on_message
from nonebot_plugin_alconna import on_alconna
from nonebot.adapters.onebot.v11 import MessageEvent, PrivateMessageEvent, GroupMessageEvent
from transitions.extensions.asyncio import AsyncMachine, AsyncState
from .ai_players import AIPlayers
from .achievements import format_new_achievements, settle_achievements
from .game_mode import GameMode
from .handler import FormalHandler
from .player_manager import PlayerManager
from .player_registry import PlayerRegistry
from .player import PlayerDatabase, WhiteWolf, Rider
from .scoring import format_scoreboard, score_game
from .tool import wait_for, is_valid_name, wait_for_condition
from .transmitter import Transmitter
from .enum import Role, Phase, Mode, data_dir, MessageType, Kind, role_emojis
from .presets import werewolf_guide, player_guide
from src.support.points import format_points_insufficient_message
from src.support.economy_rewards import award_game_win
from src.services.game_records import save_game_settlement


AI_PLAYER_NAMES = (
    '马勒', '勃拉姆斯', '贝多芬', '莫扎特', '舒伯特',
    '舒曼', '瓦格纳', '门德尔松', '柴可夫斯基',
    '李斯特', '肖邦', '巴赫', '维瓦尔第', '亨德尔',
    '肖斯塔科维奇', '拉赫玛尼诺夫', '海顿',
)


class WerewolfAIModelUnavailable(Exception):
    def __init__(self, reason):
        self.reason = str(reason or '服务不可用')

    def __str__(self):
        return f'AI 模型服务不可用（{self.reason}），本局已终止。'


class StateMachine:
    ROLE_IN_ORDER_AT_NIGHT = [Role.CUPID, Role.WEREWOLF, Role.EXPLORER, Role.SEER, Role.WITCH, Role.GUARD, Role.HUNTER]
    ROLE_IN_ORDER_AT_DUSK = [Role.WHITE_WOLF, Role.HUNTER, Role.NERD]
    states = [
        AsyncState(
            name='Init'
        ),
        AsyncState(
            name='BeforeElection'
        ),
        AsyncState(
            name='Election'
        ),
        AsyncState(
            name='Night'
        ),
        AsyncState(
            name='Dawn',
        ),
        AsyncState(
            name='Morning',
        ),
        AsyncState(
            name='Day',
        ),
        AsyncState(
            name='Dusk'
        ),
        AsyncState(
            name='End'
        )
    ]

    def __init__(self, game_mode: GameMode, transmitter: Transmitter, player_manager: PlayerManager):
        self.player_manager = player_manager
        self.game_mode = game_mode
        self.day_account = 0
        self.is_running = True
        self.transmitter = transmitter
        self.winner = None
        self.special_state = False
        self.election_candidates = []
        self.active_matchers = set()
        self.ai_task = None
        self.reward_event_id = (
            f'werewolf:{player_manager.group_id}:{uuid.uuid4().hex}'
        )
        self.machine = AsyncMachine(
            model=self,
            states=StateMachine.states,
            initial='Init'
        )
        self.machine.add_transition(
            trigger='to_before_election',
            source='Init',
            dest='BeforeElection',
            after='begin_before_election',
        )
        self.machine.add_transition(
            trigger='to_election',
            source='BeforeElection',
            dest='Election',
            after='begin_election',
        )
        self.machine.add_transition(
            trigger='to_night',
            source=['Dusk', 'Election', 'Morning', 'Init'],
            dest='Night',
            after='begin_night',
        )
        self.machine.add_transition(
            trigger='to_dawn',
            source='Night',
            dest='Dawn',
            after='begin_dawn'
        )
        self.machine.add_transition(
            trigger='to_morning',
            source='Dawn',
            dest='Morning',
            after='begin_morning'
        )
        self.machine.add_transition(
            trigger='to_day',
            source='Morning',
            dest='Day',
            after='begin_day'
        )
        self.machine.add_transition(
            trigger='to_dusk',
            source=['Day'],
            dest='Dusk',
            after='begin_dusk'
        )
        self.machine.add_transition(
            trigger='to_end',
            source='*',
            dest='End',
            after='begin_end'
        )

    async def start_game(self):
        if self.game_mode.has_sheriff:
            await self.to_before_election()
            await self.to_election()
        while self.is_running:
            await self.refresh_alive_player_list()
            await self.to_night()
            if self.check_game_end():
                break
            await self.to_dawn()
            await self.refresh_alive_player_list()
            if self.check_game_end():
                break
            await self.to_morning()
            await self.refresh_alive_player_list()
            if self.check_game_end():
                break
            if not self.special_state:
                await self.to_day()
                await self.to_dusk()
                if self.check_game_end():
                    break
            else:
                self.special_state = False
        await self.to_end()

    async def refresh_alive_player_list(self):
        await self.player_manager.refresh()

    async def begin_before_election(self):
        self.election_candidates = []
        for player in self.player_manager.player_list:
            await self.transmitter.ban(player.id, 300)
        await self.player_manager.set_players_able_to_act(
            players=self.player_manager.player_list,
            phase=Phase.BEFORE_ELECTION
        )
        for player in self.player_manager.players_able_to_act:
            if not player.is_ai:
                await player.send(
                    "🙋 是否参加警长竞选？\n"
                    "请在30秒内私聊回复：\n"
                    "- 举手\n"
                    "- 弃权\n\n"
                    "警长竞选期间群内禁言。"
                )
        logger.info("等待玩家竞选")
        act = self.action_matcher(block=True)
        act.append_handler(FormalHandler.handler(self.player_manager, Phase.BEFORE_ELECTION))
        try:
            await self.transmitter.send(
                "🙋 警长竞选报名开始，群内暂时禁言。请在30秒内私聊雪豹回复「举手」或「弃权」。"
            )
            await self.wait_and_notify(
                wait_time1=25,
                wait_time2=5,
                message="⏳ 上警确认仅剩5秒，请私聊回复。",
                timeout_callback=self.finish_election_signup_timeout,
                message_type=MessageType.PRIVATE_MESSAGE,
            )
        finally:
            self.release_matcher(act)
        self.election_candidates = [
            player for player in self.player_manager.player_list
            if player._is_police
        ]
        if not self.election_candidates:
            await self.transmitter.send("🙅 本局没有玩家上警，警长空缺。")
            for player in self.player_manager.player_list:
                await self.transmitter.ban(player.id, 0)
            return
        await self.transmitter.send(
            "👮 警长候选名单\n"
            + "\n".join(
                f"• {player.display_name}"
                for player in self.election_candidates
            )
        )

    async def begin_election(self):
        eligible_voters = [
            player for player in self.player_manager.player_list
            if player.can_act(Phase.ELECTION)
        ]
        if not self.election_candidates:
            return
        if not eligible_voters:
            await self.transmitter.send("🧑‍⚖️ 没有可投票的警长选民，警长空缺。")
            for player in self.player_manager.player_list:
                await self.transmitter.ban(player.id, 0)
            return
        await self.player_manager.set_players_able_to_act(
            players=eligible_voters,
            phase=Phase.ELECTION
        )
        for player in self.player_manager.players_able_to_act:
            if not player.is_ai:
                await player.send(
                    "🗳️ 警长投票开始\n"
                    "候选名单：\n"
                    + "\n".join(
                        f"• {candidate.display_name}"
                        for candidate in self.election_candidates
                    )
                    + "\n请在30秒内私聊回复：\n"
                    "- 我投 玩家序号/玩家名\n"
                    "- 弃权\n\n"
                    "投票期间群内禁言。"
                )
        logger.info("等待警长投票")
        act = self.action_matcher(block=True)
        act.append_handler(FormalHandler.handler(self.player_manager, Phase.ELECTION))
        try:
            await self.transmitter.send(
                "🗳️ 警长投票开始，群内暂时禁言。未上警的玩家请在30秒内私聊雪豹投票或弃权。"
            )
            await self.wait_and_notify(
                wait_time1=25,
                wait_time2=5,
                message="⏳ 警长投票仅剩5秒，请私聊完成。",
                timeout_callback=self.finish_election_vote_timeout,
                message_type=MessageType.PRIVATE_MESSAGE,
            )
        finally:
            self.release_matcher(act)
            for player in self.player_manager.player_list:
                await self.transmitter.ban(player.id, 0)
        await self.player_manager.end_vote_at_election()

    async def finish_election_signup_timeout(self):
        for player in list(self.player_manager.players_able_to_act):
            player.set_handled(True)

    async def finish_election_vote_timeout(self):
        for player in list(self.player_manager.players_able_to_act):
            player.set_handled(True)

    async def begin_morning(self):
        self.day_account += 1
        self.player_manager.round_number = self.day_account
        await self.transmitter.send(
            f"------🙀🙀🙀第{self.day_account}天🙀🙀🙀------\n"
            f"🎙️ 每位玩家有60秒时间进行发言。"
        )
        await self.transmitter.send(self.player_manager.alive_players())
        await self.transmitter.play_music(f'第{self.day_account}天', 'morning.wav')
        speech_order = self._morning_speech_order()
        self.player_manager.set_speech_order(speech_order)
        if self.game_mode.game_mode == Mode.STANDARD:
            await self.transmitter.send(
                '📣 今日发言顺序：\n'
                + self.player_manager.format_day_speech_order(speech_order)
            )
        for player in speech_order:
            await self.player_manager.set_players_able_to_act(
                players=[player],
                phase=Phase.MORNING
            )
            act = self.action_matcher(block=True)
            act.append_handler(FormalHandler.handler(self.player_manager, Phase.MORNING))
            await self.wait_and_notify(
                wait_time1=90,
                wait_time2=30,
                message="❗ 您的发言时间仅剩10秒！",
                timeout_callback=partial(self.skip_rest_players, Phase.MORNING),
                message_type=MessageType.GROUP_MESSAGE
            )
            self.release_matcher(act)
            self.player_manager.mark_speech_spoken(player)
            white_wolves = self.player_manager.player_dict.get(Role.WHITE_WOLF, [])
            if white_wolves:
                white_wolf = white_wolves[0]
                if isinstance(white_wolf, WhiteWolf) and white_wolf.have_exploded:
                    self.special_state = True
                    await self.resolve_sheriff_transfer()
                    return
            riders = self.player_manager.player_dict.get(Role.RIDER, [])
            if riders:
                if any(isinstance(rider, Rider) and rider.have_found_wolf for rider in riders):
                    self.special_state = True
                    await self.resolve_sheriff_transfer()
                    return
        await self.resolve_sheriff_transfer()

    def _morning_speech_order(self):
        alive = [player for player in self.player_manager.all_players if not player.dead]
        if self.game_mode.game_mode != Mode.STANDARD:
            return alive
        chief = next((player for player in alive if player._is_chief), None)
        regular = [player for player in alive if player is not chief]
        if not regular:
            return [chief] if chief else []
        direction = random.choice((1, -1))
        start = random.choice(regular)
        stable_seats = list(self.player_manager.all_players)
        start_index = stable_seats.index(start)
        ordered = []
        for offset in range(len(stable_seats)):
            candidate = stable_seats[(start_index + direction * offset) % len(stable_seats)]
            if candidate in regular and candidate not in ordered:
                ordered.append(candidate)
            if len(ordered) == len(regular):
                break
        if chief:
            ordered.append(chief)
        return ordered

    async def begin_day(self):
        await asyncio.sleep(1)
        self.player_manager.round_number = self.day_account
        for p in self.player_manager.player_list:
            await self.transmitter.ban(p.id, 300)
        await self.player_manager.set_players_able_to_act(
            players=self.player_manager.player_list,
            phase=Phase.DAY
        )
        for player in self.player_manager.players_able_to_act:
            if not player.is_ai:
                await player.send(
                    "🗳️ 今日投票已开始\n"
                    "请在60秒内私聊回复：\n"
                    "- 我投 玩家序号\n"
                    "- 我投 玩家名\n"
                    "- 弃权\n\n"
                    "投票期间群内禁言，结束后统一公布票型。"
                )
        logger.info("等待玩家投票")
        act = self.action_matcher(block=True)
        act.append_handler(FormalHandler.handler(self.player_manager, Phase.DAY))
        try:
            await self.transmitter.send(
                "🗳️ 放逐投票开始，群内暂时禁言。请存活玩家在60秒内私聊雪豹投票或弃权。"
            )
            await self.wait_and_notify(
                wait_time1=50,
                wait_time2=10,
                message="⏳ 投票时间仅剩10秒，请私聊完成投票。",
                timeout_callback=self.finish_day_vote_timeout,
                message_type=MessageType.PRIVATE_MESSAGE
            )
        finally:
            self.release_matcher(act)
            for p in self.player_manager.player_list:
                await self.transmitter.ban(p.id, 0)
        await self.player_manager.end_vote_at_day()

    async def finish_day_vote_timeout(self):
        for player in list(self.player_manager.players_able_to_act):
            player.set_handled(True)

    async def begin_dusk(self):
        await self.transmitter.send("🌅 黄昏时刻")
        roles = []
        for role in StateMachine.ROLE_IN_ORDER_AT_DUSK:
            if role == Role.HUNTER:
                continue
            if role in self.player_manager.player_dict.keys():
                roles.append(role)
        for role in roles:
            await self.player_manager.set_players_able_to_act(
                players=self.player_manager.player_dict[role],
                phase=Phase.DUSK
            )
            if not self.player_manager.players_able_to_act:
                continue
            logger.info(f"等待{role.value}操作")
            act = self.action_matcher(block=True)
            act.append_handler(FormalHandler.handler(self.player_manager, Phase.DUSK))
            await self.wait_and_notify(
                wait_time1=50,
                wait_time2=10,
                timeout_callback=partial(self.skip_rest_players, Phase.DUSK),
                message_type=MessageType.GROUP_MESSAGE
            )
            self.release_matcher(act)

        await self.resolve_hunter_shots(Phase.DUSK)
        await self.resolve_sheriff_transfer()

    async def resolve_hunter_shots(self, phase):
        # 逐枪结算；新中枪的猎人加入后续行动，整条链结束前不检查胜负。
        while self.is_running:
            hunter = next((p for p in self.player_manager.player_dict.get(Role.HUNTER, [])
                           if p.can_act(phase)), None)
            if hunter is None:
                return
            await self.player_manager.set_players_able_to_act([hunter], phase)
            act = self.action_matcher(block=phase != Phase.NIGHT)
            act.append_handler(FormalHandler.handler(self.player_manager, phase))
            try:
                await self.wait_and_notify(50, 10, timeout_callback=partial(self.skip_rest_players, phase),
                                           message_type=MessageType.PRIVATE_MESSAGE if phase == Phase.NIGHT else MessageType.GROUP_MESSAGE)
            finally:
                self.release_matcher(act)

    async def resolve_sheriff_transfer(self):
        """警长死亡后移交或销毁警徽；死讯已经公布后才调用。"""
        if not self.game_mode.has_sheriff:
            return
        sheriff = next(
            (player for player in self.player_manager.all_players if player._is_chief),
            None,
        )
        if sheriff is None or not sheriff.dead:
            return

        candidates = [
            player for player in self.player_manager.all_players
            if not player.dead and player is not sheriff
        ]
        await self.transmitter.send(
            f"👑 警长{sheriff.display_name}已出局，进入警徽移交阶段。"
        )
        target = None
        if candidates:
            if sheriff.is_ai and self.player_manager.ai_players:
                target = await self.player_manager.ai_players.choose_sheriff_transfer(
                    sheriff,
                    self.player_manager,
                )
            else:
                # 夜间阶段可能仍在禁言，先解除警长禁言；同时私下发送明确操作说明。
                await self.transmitter.ban(sheriff.id, 0)
                await self.transmitter.send(
                    f'👑 请警长{sheriff.display_name}在20秒内发送“移交 玩家序号/玩家名”，'
                    '或发送“销毁”；超时自动销毁。'
                )
                await sheriff.send(
                    '👑 你已出局，请选择警徽移交目标：\n'
                    '- 发送“移交 玩家序号”或“移交 玩家名”\n'
                    '- 发送“销毁”放弃警徽\n'
                    '20秒未操作或目标无效，警徽将自动销毁。'
                )
                response = await wait_for(
                    20,
                    user_id=sheriff.id,
                )
                if response:
                    text = str(response).strip()
                    if text not in {'销毁', '放弃', 'SKIP', '跳过'}:
                        for prefix in ('移交给', '移交', '交给', '给'):
                            if text.startswith(prefix):
                                text = text[len(prefix):].strip()
                                break
                        try:
                            candidate = self.player_manager.get_target_player(text)
                        except Exception:
                            candidate = None
                        if candidate in candidates:
                            target = candidate
                        else:
                            await self.transmitter.send(
                                '❌ 警徽移交目标无效，警徽将销毁。'
                            )

        sheriff.set_chief(False)
        if target is not None:
            target.set_chief(True)
            await self.transmitter.send(
                f"👑 {sheriff.display_name}将警徽移交给{target.display_name}，"
                f"新警长立即获得1.5票和末位发言权。"
            )
        else:
            await self.transmitter.send(
                '👑 警徽已销毁，本局不再有警长。'
            )

    async def begin_night(self):
        self.player_manager.night_number += 1
        await self.transmitter.send("🌙 夜幕降临，请留意雪豹的私聊，收到提示后在私聊中操作。")
        progress = asyncio.create_task(self._notify_night_progress())
        try:
            await self._run_night_actions()
        finally:
            progress.cancel()
            await asyncio.gather(progress, return_exceptions=True)

    async def _notify_night_progress(self):
        # 按整夜计时，不让群消息的发送时机暴露角色切换或技能触发。
        loop = asyncio.get_running_loop()
        next_notice = loop.time() + 60
        while self.is_running:
            await asyncio.sleep(next_notice - loop.time())
            if not self.is_running:
                return
            await self.transmitter.send("🌙 夜间行动仍在进行，请留意私聊，等待天亮。")
            next_notice += 60

    async def _run_night_actions(self):
        await self.transmitter.play_music('夜幕降临', 'mellohi.wav')
        for p in self.player_manager.player_list:
            await self.transmitter.ban(p.id, 300)
        roles = []
        for role in StateMachine.ROLE_IN_ORDER_AT_NIGHT:
            if role == Role.HUNTER:
                continue
            if role in self.player_manager.player_dict.keys():
                roles.append(role)
        for role in roles:
            players = self.player_manager.player_dict[role].copy()
            if role == Role.WEREWOLF:
                players += self.player_manager.player_dict.get(Role.WHITE_WOLF, [])
            await self.player_manager.set_players_able_to_act(
                players=players,
                phase=Phase.NIGHT
            )
            if not self.player_manager.players_able_to_act:
                continue
            act = self.action_matcher(block=False)
            act.append_handler(FormalHandler.handler(self.player_manager, Phase.NIGHT))
            await self.wait_and_notify(
                wait_time1=100 if role == Role.WEREWOLF else 50,
                wait_time2=20 if role == Role.WEREWOLF else 10,
                message="❗ 时间仅剩10秒，请尽快完成操作！",
                timeout_callback=partial(self.skip_rest_players, Phase.NIGHT)
            )
            self.release_matcher(act)
        await self.resolve_hunter_shots(Phase.NIGHT)
        if self.player_manager.ai_players:
            await self.player_manager.ai_players.report_failures(self.transmitter)

    async def begin_dawn(self):
        if victims := [p for p in self.player_manager.player_list if p.dead]:
            await self.transmitter.send(
                f"😿 昨晚{'，'.join(victim.display_name for victim in victims)}遇害了。"
            )
            if self.day_account == 0:
                for player in victims:
                    await self.player_manager.set_players_able_to_act(
                        players=[player],
                        phase=Phase.DAWN
                    )
                    act = self.action_matcher(block=True)
                    act.append_handler(FormalHandler.handler(self.player_manager, Phase.DAWN))
                    await self.wait_and_notify(
                        wait_time1=25,
                        wait_time2=5,
                        message="❗ 您的发言时间仅剩5秒！",
                        timeout_callback=partial(self.skip_rest_players, Phase.DAWN),
                        message_type=MessageType.GROUP_MESSAGE
                    )
                    self.release_matcher(act)
        else:
            await self.transmitter.send(f"🙏🏻 昨晚是一个平安夜！")
        await self.resolve_sheriff_transfer()

    async def begin_end(self):
        scoring_winners = []
        scoring_results = []
        if self.winner == "None":
            scoring_results = score_game(self.player_manager, [])
            achievement_unlocks = settle_achievements(
                self.player_manager,
                [],
                mode=self.game_mode.game_mode.value,
                game_id=self.reward_event_id,
            )
            await self.transmitter.send(
                '😿 无人取得胜利...\n\n'
                + format_scoreboard(scoring_results)
                + (
                    '\n\n' + format_new_achievements(achievement_unlocks)
                    if achievement_unlocks else ''
                )
            )
        werewolves = [player for player in self.player_manager.all_players if player.kind == Kind.WEREWOLF]
        villagers = [player for player in self.player_manager.all_players if player.kind == Kind.VILLAGER]
        cupids = [player for player in self.player_manager.all_players if player.kind == Kind.CUPID]
        if self.winner == Kind.WEREWOLF:
            scoring_winners = werewolves
            scoring_results = score_game(self.player_manager, scoring_winners)
            achievement_unlocks = settle_achievements(
                self.player_manager,
                scoring_winners,
                mode=self.game_mode.game_mode.value,
                game_id=self.reward_event_id,
            )
            await self.transmitter.send(f'🥷 {self.winner.value}取得了胜利😈')
            await self.game_result(
                werewolves,
                villagers + cupids,
                scores=scoring_results,
                achievement_unlocks=achievement_unlocks,
            )
            await self.transmitter.play_music(f'{Role.WEREWOLF.value}胜利', 'mw3.wav')
        elif self.winner == Kind.VILLAGER:
            scoring_winners = villagers
            scoring_results = score_game(self.player_manager, scoring_winners)
            achievement_unlocks = settle_achievements(
                self.player_manager,
                scoring_winners,
                mode=self.game_mode.game_mode.value,
                game_id=self.reward_event_id,
            )
            await self.transmitter.send(f'🐆 {self.winner.value}取得了胜利😸')
            await self.game_result(
                villagers,
                werewolves + cupids,
                scores=scoring_results,
                achievement_unlocks=achievement_unlocks,
            )
            await self.transmitter.play_music(f'{Role.VILLAGER.value}胜利', 'promise.wav')
        elif self.winner == Kind.CUPID:
            scoring_winners = cupids
            scoring_results = score_game(self.player_manager, scoring_winners)
            achievement_unlocks = settle_achievements(
                self.player_manager,
                scoring_winners,
                mode=self.game_mode.game_mode.value,
                game_id=self.reward_event_id,
            )
            await self.transmitter.send(
                f"{'，'.join(player.display_name for player in villagers)}取得了胜利😸"
            )
            await self.game_result(
                cupids,
                werewolves + villagers,
                scores=scoring_results,
                achievement_unlocks=achievement_unlocks,
            )
        if self.player_manager.ai_players and self.winner not in (None, 'None'):
            try:
                await self.player_manager.ai_players.send_post_game_comments(
                    self.transmitter,
                    self.winner.value if hasattr(self.winner, 'value') else str(self.winner),
                    manager=self.player_manager,
                )
            except Exception as exc:
                logger.warning(f'AI 赛后感想生成失败：{type(exc).__name__}')
        logger.info("游戏已结束")
        for p in self.player_manager.all_players:
            await self.transmitter.ban(p.id, 0)
            await self.transmitter.set_name(p.id, p.group_name)
            print(p.group_name)
        await self.transmitter.send("🕹️ 游戏已结束！再来一局？")
        self.settled = True

    async def game_result(
        self,
        winners,
        losers,
        scores=None,
        achievement_unlocks=None,
    ):
        player_db = PlayerDatabase(data_dir)
        winner_message = "📈游戏结算：\n\n😼 胜利者：\n"
        winner_message += '\n'.join(
            f"{player.display_name}"
            f"（{role_emojis[player.role]} {player.role.value}）"
            for player in winners
        ) + "\n"
        loser_message = "\n😿 失败者：\n"
        loser_message += '\n'.join(
            f"{player.display_name}"
            f"（{role_emojis[player.role]} {player.role.value}）"
            for player in losers
        )
        settlement_message = winner_message + loser_message
        if scores:
            settlement_message += "\n\n" + format_scoreboard(scores)
        achievement_message = format_new_achievements(
            achievement_unlocks or [],
            {
                player.id: player.display_name
                for player in self.player_manager.all_players
            },
        )
        if achievement_message:
            settlement_message += "\n\n" + achievement_message
        await self.transmitter.send(settlement_message)
        for player in winners:
            if player.is_ai:
                continue
            try:
                bot_id = str(getattr(nonebot.get_bot(), 'self_id', 'default'))
            except Exception:
                bot_id = 'default'
            award_game_win(
                bot_id=bot_id,
                group_id=self.player_manager.group_id,
                user_id=player.id,
                game='werewolf',
                event_id=self.reward_event_id,
            )
            player_db.update_player_stats(player.id, wins=1, losses=0)
        for player in losers:
            if player.is_ai:
                continue
            player_db.update_player_stats(player.id, wins=0, losses=1)
        player_db.finalize_game()
        try:
            bot_id = str(getattr(nonebot.get_bot(), 'self_id', 'default'))
        except Exception:
            bot_id = 'default'
        details = {
            'mode': self.game_mode.game_mode.value,
            'players': self.game_mode.num_players,
            'scores': [
                {
                    'user_id': int(item.player.id),
                    'name': item.player.name,
                    'seat': int(getattr(item.player, 'seat', 0) or 0),
                    'role': item.player.role.value,
                    'score': item.score,
                    'positive_tags': item.positive_tags,
                    'negative_tags': item.negative_tags,
                }
                for item in (scores or [])
            ],
        }
        ai_players = getattr(self.player_manager, 'ai_players', None)
        context = getattr(ai_players, 'context', None)
        if context is not None:
            try:
                from .replay import build_replay, public_report
                details['replay'] = public_report(build_replay(context, self.player_manager))
            except Exception as exc:
                logger.warning(f'狼人杀脱敏回放生成失败：{type(exc).__name__}')
        try:
            save_game_settlement(
                bot_id=bot_id,
                group_id=self.player_manager.group_id,
                game='werewolf',
                record_id=self.reward_event_id,
                participants=[
                    {
                        'user_id': int(player.id),
                        'name': player.name,
                        'seat': int(getattr(player, 'seat', 0) or 0),
                        'role': player.role.value,
                        'camp': player.kind.value,
                        'is_ai': bool(player.is_ai),
                        'dead': bool(player.dead),
                        'winner': player in winners,
                    }
                    for player in self.player_manager.all_players
                ],
                result={
                    'winner': self.winner.value if hasattr(self.winner, 'value') else str(self.winner),
                    'winners': [player.name for player in winners],
                    'losers': [player.name for player in losers],
                },
                key_events=[
                    f'第{self.day_account}天结束',
                    f'最终阵营：{self.winner.value if hasattr(self.winner, "value") else self.winner}',
                ],
                details=details,
            )
        except Exception as exc:
            logger.warning(f'狼人杀结算记录保存失败：{type(exc).__name__}')

    def check_game_end(self):
        print('正在检查游戏是否结束')
        game_over, winner = self.game_mode.check_victory(self.player_manager)
        if game_over:
            self.winner = winner
            if winner == 'None':
                logger.info("无人幸免")
            else:
                logger.info(f"{winner.value}胜利")
        return game_over

    # 等待并提醒玩家进行操作
    async def wait_for_player_action(self, wait_time: int):
        return await wait_for_condition(
            wait_condition=lambda: self.player_manager.players_able_to_act,
            wait_time=wait_time,
            game_is_running=lambda: self.is_running,
            interruption_exception=GameInterrupted
        )

    # 等待并提醒玩家进行操作
    async def wait_and_notify(
            self,
            wait_time1,
            wait_time2,
            message=None,
            timeout_callback=None,
            message_type=MessageType.PRIVATE_MESSAGE
    ):
        ai_players = self.player_manager.ai_players
        phase = self.player_manager.phase
        if ai_players:
            self.ai_task = asyncio.create_task(ai_players.act_pending(self.player_manager, phase))
        try:
            is_timeout = await self.wait_for_player_action(wait_time1)
            if is_timeout:
                if message:
                    if message_type == MessageType.PRIVATE_MESSAGE:
                        if phase in (Phase.BEFORE_ELECTION, Phase.ELECTION, Phase.DAY) and any(
                            not player.is_ai for player in self.player_manager.players_able_to_act
                        ):
                            await self.transmitter.send(message)
                        for player in self.player_manager.players_able_to_act:
                            await player.send(message)
                    elif message_type == MessageType.GROUP_MESSAGE:
                        await self.transmitter.send(message)
                is_timeout = await self.wait_for_player_action(wait_time2)
                if is_timeout and timeout_callback:
                    await self.stop_ai_turn()
                    if ai_players and phase == Phase.NIGHT:
                        await ai_players.finish_wolf_turn(self.player_manager)
                    await timeout_callback()
        finally:
            await self.stop_ai_turn()
        if ai_players and ai_players.provider_blocked_reason:
            raise WerewolfAIModelUnavailable(ai_players.provider_blocked_reason)
        if ai_players and phase != Phase.NIGHT:
            await ai_players.report_failures(self.transmitter)

    async def stop_ai_turn(self):
        task = self.ai_task
        self.ai_task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning(f'AI 回合任务异常结束：{type(exc).__name__}')

    def action_matcher(self, *, block):
        matcher = on_message(rule=command_checker(self.player_manager), block=block)
        self.active_matchers.add(matcher)
        return matcher

    def release_matcher(self, matcher):
        self.active_matchers.discard(matcher)
        matcher.destroy()

    def clean_up(self):
        if self.ai_task:
            self.ai_task.cancel()
        for matcher in list(self.active_matchers):
            self.release_matcher(matcher)

    async def skip_rest_players(self, phase):
        for player in list(self.player_manager.players_able_to_act):
            funcs = {
                'get_target_player': self.player_manager.get_target_player,
                'get_target_players': self.player_manager.get_target_players,
                'get_chat_room': lambda: self.player_manager.chat_room
            }
            try:
                await player.handle_command('SKIP', phase, funcs)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # 平台异常或角色没有跳过入口时，至少释放本阶段等待，不能继续空等。
                logger.warning(f'{player.name}跳过失败：{type(exc).__name__}')
                player.set_handled(True)


# 游戏整体类
class Game:
    """游戏主体"""
    def __init__(self, transmitter: Transmitter, ai_complete=None, configuration=None):
        self.game_mode: Optional[GameMode] = configuration
        self.state_machine: Optional[StateMachine] = None
        self.game_interrupt_matcher = None
        self.transmitter: Optional[Transmitter] = transmitter
        self.player_manager: Optional[PlayerManager] = None
        self.player_registry: Optional[PlayerRegistry] = PlayerRegistry()
        self.player_help_matcher: Optional[Matcher] = None
        self.matchers = set()
        self.ai_players = AIPlayers(ai_complete) if ai_complete is not None else None
        self.points_db = None
        self.payer_id = 0
        self.game_request_id = None
        self.ai_assist_charge_key = None
        self.ai_assist_charged = 0
        self.settled = False

    # 玩家开始参与游戏
    async def join_game(self, game_mode, group_id):
        """启动玩家参与阶段"""
        logger.info("初始化玩家信息")
        player_info_list = {}
        is_joining = {'is_joining': True}
        join, join_close = await self.setup_join_handlers(group_id, player_info_list, is_joining, game_mode)
        game_help_matcher = self.track_matcher(on_alconna('help', rule=group_checker(group_id)))
        game_help_matcher.append_handler(self.game_help_handler())
        try:
            await self.wait_and_notify(player_info_list, is_joining)
        finally:
            self.release_matcher(join)
            self.release_matcher(join_close)
            self.release_matcher(game_help_matcher)
        await self.initialize_game(game_mode, group_id, player_info_list)
        await self.broadcast_player_roles()
        await self.transmitter.set_name(nonebot.get_bot().self_id, '🙀雪豹杀🙀')
        await self.transmitter.send(f'🎉 游戏开始！\n本局的职业配置是：\n{self.game_mode.display_role_list()}')
        await self.transmitter.send(self.player_manager.alive_players())

    async def setup_join_handlers(self, group_id, player_info_list, is_joining, game_mode):
        join = None
        join_close = None
        try:
            join = self.track_matcher(on_alconna(
                Alconna(r're:(?:我要参加|算我一个|报名狼人杀|我也参加)\s*(?:[\u3001、，;:]*\s*我是\s*(?P<name>[^\s]+))?'),
                rule=group_checker(group_id),
            ))
            join.append_handler(self.join_handler(player_info_list, group_id, is_joining, game_mode))
            join_close = self.track_matcher(on_alconna(
                Alconna(r're:(?:参与结束|结束报名|开始游戏吧)'),
                rule=group_checker(group_id),
            ))
            join_close.append_handler(lambda: is_joining.update({'is_joining': False}))
            return join, join_close
        except Exception:
            # 第二个动态命令注册失败时，不能让第一个 Alconna 命令留在管理器里。
            if join_close is not None:
                self.release_matcher(join_close)
            if join is not None:
                self.release_matcher(join)
            raise

    async def wait_and_notify(self, player_info_list, is_joining):
        is_timeout = await Game.wait_for_player_action(player_info_list, is_joining, 110)
        if is_timeout:
            await self.transmitter.send('❗ 10秒后将停止游戏的参与...')
            await Game.wait_for_player_action(player_info_list, is_joining, 10)

    async def initialize_game(self, game_mode, group_id, player_info_list):
        player_info_list = player_info_list.copy()
        target = self.game_mode.num_players if self.game_mode else min(GameMode.supported_counts(game_mode))
        if len(player_info_list) > target:
            raise ValueError(f'报名人数超过本局目标人数（{target}人）。')
        if not player_info_list:
            raise ValueError('至少需要一名玩家报名。')
        if self.ai_players:
            missing = target - len(player_info_list)
            available_names = [
                name for name in AI_PLAYER_NAMES
                if name not in player_info_list
            ]
            if missing > len(available_names):
                raise ValueError(f'AI 音乐家名字不足，无法补齐到{target}人。')
            for index, name in enumerate(random.sample(available_names, missing), 1):
                player_info_list[name] = -index
        if len(player_info_list) != target:
            raise ValueError(f'报名人数不足：本局需要{target}人，实际{len(player_info_list)}人。')
        if self.game_mode is None:
            self.game_mode = GameMode(game_mode=game_mode, num_players=target)
        elif self.game_mode.game_mode != game_mode:
            raise ValueError('游戏模式与已选配置不一致。')
        roles = self.game_mode.generate_role_list()
        shuffled_players = list(player_info_list.items())
        random.shuffle(shuffled_players)
        player_info_list = dict(shuffled_players)
        humans = {name: pid for name, pid in player_info_list.items() if pid > 0}
        if any(self.player_registry.is_player_in_game(pid) for pid in humans.values()):
            raise ValueError('有玩家已在其他群的游戏中，请结束该局后再参加。')
        await PlayerDatabase(data_dir).update_db(humans, group_id)
        # 更新昵称会等待平台接口，期间另一群可能已经完成了同一玩家的开局。
        if any(self.player_registry.is_player_in_game(pid) for pid in humans.values()):
            raise ValueError('有玩家已在其他群的游戏中，请结束该局后再参加。')
        self.player_manager = PlayerManager(
            group_id=group_id,
            player_registry=self.player_registry,
            transmitter=self.transmitter,
            ai_players=self.ai_players,
        )
        self.state_machine = StateMachine(
            self.game_mode,
            self.transmitter,
            self.player_manager
        )
        self.player_manager.set_player_list(player_info_list, roles.copy())
        await self.charge_ai_assistance()
        if self.ai_players:
            self.transmitter.public_observer = (
                lambda message: self.ai_players.observe_public(
                    message,
                    phase=self.player_manager.phase,
                    manager=self.player_manager,
                )
            )
            observer = self.track_matcher(on_message(rule=group_checker(group_id), priority=0, block=False))
            observer.append_handler(self.public_message_handler())
        logger.info(f"玩家信息如下：{self.player_manager.alive_players()}")
        self.game_interrupt_matcher = self.track_matcher(on_alconna('游戏结束', rule=group_checker(group_id), priority=0))
        self.game_interrupt_matcher.append_handler(self.game_interrupt_handler())
        self.player_help_matcher = self.track_matcher(on_alconna('help', aliases={'帮助'}, rule=private_player_checker(self.player_manager), priority=0, block=True))
        self.player_help_matcher.append_handler(self.player_help_handler())

    async def broadcast_player_roles(self):
        """广播玩家角色信息"""
        werewolves = [player for player in self.player_manager.player_list if player.kind == Kind.WEREWOLF]
        for player in self.player_manager.player_list:
            msg = Game.create_role_message(player, werewolves)
            await player.send(msg)
            await self.transmitter.set_name(player.id, player.name)

    @staticmethod
    def create_role_message(player, werewolves):
        if player.role == Role.VILLAGER:
            base_message = (
                f'🎖️ {player.display_name}，您是{role_emojis[player.role]} {player.role.value}，'
                            f'您无法在夜间行动。请运用您的智慧，找出真正的{Role.WEREWOLF.value}😼!')
        elif player.role in [Role.WEREWOLF, Role.WHITE_WOLF]:
            base_message = (
                f'🎖️ {player.display_name}，您是{role_emojis[player.role]} {player.role.value}！'
                            f'您的任务是骗过所有人，成为最后的赢家😈。')
            if len(werewolves) > 1:
                base_message += f'\n本局的您的队友是\n{'；\n'.join([
                    f"{p.display_name}\n"
                    f"(职业：{role_emojis[p.role]} {p.role.value})"
                    for p in werewolves
                ]) + '。'}。'
        else:
            base_message = (
                f'🎖️ {player.display_name}，您的职业是：'
                f'{role_emojis[player.role]} {player.role.value}😺！'
            )
        base_message += "\n发送help可查看角色指引。"
        return base_message

    @staticmethod
    async def wait_for_player_action(player_info_list, is_joining, wait_time):
        return await wait_for_condition(
            wait_condition=lambda: is_joining['is_joining'],
            wait_time=wait_time,
            game_is_running=lambda: True,
            interruption_exception=GameInterrupted
        )

    def join_handler(self, player_info_list, group_id, is_joining, game_mode):
        async def _(event: MessageEvent, result: Arparma):
            if getattr(event, 'group_id', None) != group_id or not is_joining['is_joining']:
                return
            target = self.game_mode.num_players if self.game_mode else min(GameMode.supported_counts(game_mode))
            if len(player_info_list) >= target:
                await self.transmitter.send(f'本局报名已满（{target}人）。')
                return
            if self.player_registry.is_player_in_game(event.user_id):
                await self.transmitter.send('❌ 您已在其他游戏中，请结束后再参加。')
                return
            if event.user_id in [2017823739]:
                await self.transmitter.send(f"❌ 您已被永久禁赛！")
                return
            friend_desc = {}
            friend_list = await nonebot.get_bot().get_friend_list()
            for i in friend_list:
                friend_desc[i['user_id']] = f"{i['remark']}/{i['nickname']}"
            if event.user_id not in friend_desc:
                await self.transmitter.send(f"❌ 您需要先加机器人为好友才能加入游戏！")
                return
            if event.user_id in player_info_list.values():
                await self.transmitter.send(f"❌ 您已在游戏中！")
                return
            name = result.header["name"]
            if not name:
                player_id = event.user_id
                player_info = await nonebot.get_bot().get_group_member_info(group_id=group_id, user_id=player_id)
                if player_info["card"]:
                    name = player_info["card"]
                else:
                    name = player_info["nickname"]
            name = name.strip()
            # 平台查询期间可能有其他报名完成，写入前再次核对席位和账号。
            if len(player_info_list) >= target or not is_joining['is_joining']:
                await self.transmitter.send(f'本局报名已结束（目标{target}人）。')
                return
            if event.user_id in player_info_list.values():
                await self.transmitter.send('您已在游戏中。')
                return
            if name in player_info_list:
                await self.transmitter.send(f'❌ {name} 该名称已有玩家采用。')
            else:
                if is_valid_name(name) and not (name.isdigit() and int(name) < 12):
                    player_id = event.user_id
                    player_info_list[name] = player_id
                    await self.transmitter.send(f'✅ {name} 您已进入游戏。')
                    max_players = target
                    if len(player_info_list) >= max_players:
                        await self.transmitter.set_name(
                            nonebot.get_bot().self_id,
                            f'✅ 人数已满({max_players}人)，游戏开始...'
                        )
                        is_joining['is_joining'] = False
                    else:
                        await self.transmitter.set_name(
                            nonebot.get_bot().self_id,
                            f'🐆{len(player_info_list)}人已参与...🥷'
                        )
                else:
                    await self.transmitter.send(f'❌ 您的名称不合法！')
        return _

    def game_interrupt_handler(self):
        async def _(event: GroupMessageEvent):
            if event.user_id != self.payer_id:
                return await self.transmitter.send("只有本局发起者可以主动结束。")
            from src.services.registry import service_manager
            from src.support.authorization import confirm
            group = service_manager.get_group(event.group_id, self_id=event.self_id)
            if await confirm(group, event, "结束雪豹杀", "强制结束本局，现有阶段计时继续。", timeout=10):
                self.state_machine.is_running = False
        return _

    def player_help_handler(self):
        async def _(event: PrivateMessageEvent):
            _ = asyncio.create_task(
                nonebot.get_bot().send_forward_msg(
                    message_type='private',
                    user_id=event.user_id,
                    messages=[
                        player_guide[next(p for p in self.player_manager.player_list if p.id == event.user_id).role]
                      ]
                )
            )
        return _

    def game_help_handler(self):
        async def _():
            await self.transmitter.send_forward_msg(werewolf_guide)
        return _

    def public_message_handler(self):
        async def _(event: GroupMessageEvent):
            if event.group_id != self.transmitter.group_id:
                return
            name = next(
                (
                    p.display_name
                    for p in self.player_manager.all_players
                    if p.id == event.user_id
                ),
                str(event.user_id),
            )
            self.ai_players.observe_public(
                f'{name}：{event.get_message().extract_plain_text()}',
                phase=self.player_manager.phase,
                manager=self.player_manager,
            )
        return _

    def track_matcher(self, matcher):
        self.matchers.add(matcher)
        return matcher

    def release_matcher(self, matcher):
        self.matchers.discard(matcher)
        # AlconnaMatcher 需要同时注销 command_manager，普通 destroy 不会减少计数。
        clean = getattr(matcher, 'clean', None)
        if callable(clean):
            clean()
        else:
            matcher.destroy()

    def clean_up(self):
        if self.state_machine:
            self.state_machine.clean_up()
        for matcher in list(self.matchers):
            self.release_matcher(matcher)
        self.game_interrupt_matcher = None
        self.player_help_matcher = None
        self.transmitter.public_observer = None

    async def charge_ai_assistance(self):
        if self.ai_assist_charged:
            return self.ai_assist_charged
        count = sum(1 for player in self.player_manager.all_players if player.is_ai)
        cost = count * 2
        if cost <= 0 or self.points_db is None:
            return 0
        from src.support.authorization import payment
        from src.services.registry import service_manager
        event = getattr(self, "payment_event", None)
        if not event or event.user_id != self.payer_id:
            raise ValueError("缺少真实发起者，不能扣费。")
        group = service_manager.get_group(event.group_id, self_id=event.self_id)
        players = tuple((p.id, p.is_ai) for p in self.player_manager.all_players)
        if not await payment(group, event, "雪豹杀开局", cost,
                             f"{len(players)} 人局，真人 {len(players)-count} 人，AI 候补 {count} 名，每名 2 积分", db=self.points_db):
            raise ValueError("未取得付款授权，取消开局。")
        if players != tuple((p.id, p.is_ai) for p in self.player_manager.all_players):
            raise ValueError("报名已变化，未扣费。")
        request_id = self.game_request_id or 'active'
        self.ai_assist_charge_key = (
            f'werewolf_ai:{self.player_manager.group_id}:{self.payer_id}:{request_id}'
        )
        allowed, balance, _ = self.points_db.apply_points_cost(
            user_id=self.payer_id,
            cost_points=cost,
            reason='werewolf_ai_assist',
            ref_type='werewolf',
            ref_id=str(request_id),
            idempotency_key=self.ai_assist_charge_key,
        )
        if not allowed:
            raise ValueError(format_points_insufficient_message(
                required_points=cost,
                current_balance=balance,
                action_label='雪豹杀 AI 候补',
            ))
        self.ai_assist_charged = cost
        return cost

    def refund_ai_assistance(self):
        if self.settled or not self.ai_assist_charged or self.points_db is None:
            return 0
        refunded = self.points_db.refund_points_cost(
            user_id=self.payer_id,
            idempotency_key=self.ai_assist_charge_key,
        )
        self.ai_assist_charged = 0
        return refunded


class GameInterrupted(Exception):
    def __str__(self):
        return f"游戏已被终止。"


def command_checker(player_manager: PlayerManager):
    async def _checker(event: MessageEvent) -> bool:
        group_id = getattr(event, 'group_id', None)
        if (
            getattr(player_manager, 'phase', None) in {Phase.DAY, Phase.ELECTION}
            and isinstance(event, GroupMessageEvent)
        ):
            return False
        if group_id is not None and group_id != player_manager.group_id:
            return False
        if group_id is None and not isinstance(event, PrivateMessageEvent):
            return False
        player_id = event.user_id
        if isinstance(event, PrivateMessageEvent):
            player = next(
                (
                    item for item in getattr(
                        player_manager,
                        'all_players',
                        player_manager.players_able_to_act,
                    )
                    if item.id == player_id
                ),
                None,
            )
            text = event.get_message().extract_plain_text().strip()
            if player is not None and any(
                text.startswith(trigger)
                for command in getattr(player, 'command_dict', {}).get(
                    getattr(player_manager, 'phase', None),
                    [],
                )
                for trigger in command['triggers']
            ):
                return True
        if player_id in [player.id for player in player_manager.players_able_to_act]:
            return True
        elif player_id in [player.id for player in player_manager.chat_room]:
            return True
        return False
    return Rule(_checker)


def to_player(pid: int):
    async def _checker(event: MessageEvent) -> bool:
        print(f'正在判断是否是{pid}发送')
        print(pid == event.user_id)
        return pid == event.user_id
    return Rule(_checker)


def group_checker(group_id):
    async def _checker(event: MessageEvent) -> bool:
        return getattr(event, 'group_id', None) == group_id
    return Rule(_checker)


def private_player_checker(player_manager):
    async def _checker(event: MessageEvent) -> bool:
        return isinstance(event, PrivateMessageEvent) and any(p.id == event.user_id for p in player_manager.player_list)
    return Rule(_checker)
