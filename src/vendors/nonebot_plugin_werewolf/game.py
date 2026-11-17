import asyncio
import nonebot
from typing import Optional
from functools import partial
from contextlib import suppress
from arclet.alconna import Arparma, Alconna
from nonebot.internal.matcher import Matcher
from nonebot.internal.rule import Rule
from nonebot import logger, on_message
from nonebot_plugin_alconna import on_alconna
from nonebot.adapters.onebot.v11 import MessageEvent, PrivateMessageEvent, GroupMessageEvent
from transitions.extensions.asyncio import AsyncMachine, AsyncState
from .ai_players import AIPlayers
from .game_mode import GameMode
from .handler import FormalHandler
from .player_manager import PlayerManager
from .player_registry import PlayerRegistry
from .player import PlayerDatabase, WhiteWolf, Rider
from .tool import wait_for, is_valid_name, wait_for_condition
from .transmitter import Transmitter
from .enum import Role, Phase, data_dir, MessageType, Kind, role_emojis
from .presets import werewolf_guide, player_guide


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
        self.active_matchers = set()
        self.ai_task = None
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
        await self.transmitter.send(f"🙋🏻‍♀️ 游戏开始，请需要竞选警长的玩家发送消息“举手”！不竞选的玩家可以发送“弃权”。")
        await self.player_manager.set_players_able_to_act(
            players=self.player_manager.player_list,
            phase=Phase.BEFORE_ELECTION
        )
        logger.info("等待玩家竞选")
        act = self.action_matcher(block=True)
        act.append_handler(FormalHandler.handler(self.player_manager, Phase.BEFORE_ELECTION))
        await self.wait_and_notify(
            wait_time1=30,
            wait_time2=0,
            timeout_callback=partial(self.skip_rest_players, Phase.BEFORE_ELECTION),
            message_type=MessageType.GROUP_MESSAGE
        )
        self.release_matcher(act)

    async def begin_election(self):
        if not [player for player in self.player_manager.player_list if not player.can_act(Phase.ELECTION)]:
            return
        await self.transmitter.send(
            f"📮 请未举手的玩家发送“我投xxx”选举警长！"
        )
        await self.player_manager.set_players_able_to_act(
            players=self.player_manager.player_list,
            phase=Phase.ELECTION
        )
        logger.info("等待玩家投票")
        act = self.action_matcher(block=True)
        act.append_handler(FormalHandler.handler(self.player_manager, Phase.ELECTION))
        await self.wait_and_notify(
            wait_time1=25,
            wait_time2=5,
            message="❗ 投票时间仅剩5秒，请尽快完成投票！",
            timeout_callback=partial(self.skip_rest_players, Phase.ELECTION),
            message_type=MessageType.GROUP_MESSAGE
        )
        self.release_matcher(act)
        await self.player_manager.end_vote_at_election()

    async def begin_morning(self):
        self.day_account += 1
        await self.transmitter.send(
            f"------🙀🙀🙀第{self.day_account}天🙀🙀🙀------\n"
            f"{self.player_manager.alive_players()}\n"
            f"🎙️ 每位玩家有60秒时间进行发言。"
        )
        await self.transmitter.play_music(f'第{self.day_account}天', 'morning.wav')
        for player in list(self.player_manager.player_list):
            if player.dead:
                continue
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
            white_wolves = self.player_manager.player_dict.get(Role.WHITE_WOLF, [])
            if white_wolves:
                white_wolf = white_wolves[0]
                if isinstance(white_wolf, WhiteWolf) and white_wolf.have_exploded:
                    self.special_state = True
                    return
            riders = self.player_manager.player_dict.get(Role.RIDER, [])
            if riders:
                if any(isinstance(rider, Rider) and rider.have_found_wolf for rider in riders):
                    self.special_state = True
                    return

    async def begin_day(self):
        await asyncio.sleep(1)
        self.day_account += 1
        for p in self.player_manager.player_list:
            await self.transmitter.ban(p.id, 0)
        await self.transmitter.send(
            f"{self.player_manager.alive_players()}\n"
            f"📮 请在60秒内完成投票。发送“我投”并指定目标玩家即可投票，您也可以发送“弃权”。"
        )
        await self.player_manager.set_players_able_to_act(
            players=self.player_manager.player_list,
            phase=Phase.DAY
        )
        logger.info("等待玩家投票")
        act = self.action_matcher(block=True)
        act.append_handler(FormalHandler.handler(self.player_manager, Phase.DAY))
        await self.wait_and_notify(
            wait_time1=50,
            wait_time2=10,
            message="投票时间仅剩10秒，请尽快完成投票！",
            timeout_callback=partial(self.skip_rest_players, Phase.DAY),
            message_type=MessageType.GROUP_MESSAGE
        )
        self.release_matcher(act)
        await self.player_manager.end_vote_at_day()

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

    async def begin_night(self):
        self.player_manager.night_number += 1
        await self.transmitter.send("🌙 夜幕降临")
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
            await self.transmitter.send(f"{role_emojis[role]} 请职业为{role.value}的玩家及时操作！")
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
                f"😿 昨晚{'，'.join(victim.name for victim in victims)}遇害了。"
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

    async def begin_end(self):
        if self.winner == "None":
            await self.transmitter.send('😿 无人取得胜利...')
        werewolves = [player for player in self.player_manager.all_players if player.kind == Kind.WEREWOLF]
        villagers = [player for player in self.player_manager.all_players if player.kind == Kind.VILLAGER]
        cupids = [player for player in self.player_manager.all_players if player.kind == Kind.CUPID]
        if self.winner == Kind.WEREWOLF:
            await self.transmitter.send(f'🥷 {self.winner.value}取得了胜利😈')
            await self.game_result(werewolves, villagers + cupids)
            await self.transmitter.play_music(f'{Role.WEREWOLF.value}胜利', 'mw3.wav')
        elif self.winner == Kind.VILLAGER:
            await self.transmitter.send(f'🐆 {self.winner.value}取得了胜利😸')
            await self.game_result(villagers, werewolves + cupids)
            await self.transmitter.play_music(f'{Role.VILLAGER.value}胜利', 'promise.wav')
        elif self.winner == Kind.CUPID:
            await self.transmitter.send(f'{'，'.join(player.name for player in villagers)}取得了胜利😸')
            await self.game_result(cupids, werewolves + villagers)
        logger.info("游戏已结束")
        for p in self.player_manager.all_players:
            await self.transmitter.ban(p.id, 0)
            await self.transmitter.set_name(p.id, p.group_name)
            print(p.group_name)
        await self.transmitter.send("🕹️ 游戏已结束！再来一局？")

    async def game_result(self, winners, losers):
        player_db = PlayerDatabase(data_dir)
        winner_message = "📈游戏结算：\n\n😼 胜利者：\n"
        winner_message += '\n'.join(f"{player.name}（{player.role.value}）" for player in winners) + "\n"
        loser_message = "\n😿 失败者：\n"
        loser_message += '\n'.join(f"{player.name}（{player.role.value}）" for player in losers)
        await self.transmitter.send(winner_message + loser_message)
        for player in winners:
            if player.is_ai:
                continue
            player_db.update_player_stats(player.id, wins=1, losses=0)
        for player in losers:
            if player.is_ai:
                continue
            player_db.update_player_stats(player.id, wins=0, losses=1)
        player_db.finalize_game()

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
        if ai_players and phase != Phase.NIGHT:
            await ai_players.report_failures(self.transmitter)

    async def stop_ai_turn(self):
        if self.ai_task:
            self.ai_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.ai_task
            self.ai_task = None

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
            await player.handle_command('SKIP', phase, funcs)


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
        join = self.track_matcher(on_alconna(Alconna(r're:我要参加\s*(?:[\u3001、，;:]*\s*我是\s*(?P<name>[^\s]+))?'), rule=group_checker(group_id)))
        join.append_handler(self.join_handler(player_info_list, group_id, is_joining, game_mode))
        join_close = self.track_matcher(on_alconna(Alconna(r're:参与结束'), rule=group_checker(group_id)))
        join_close.append_handler(lambda: is_joining.update({'is_joining': False}))
        return join, join_close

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
            index = 1
            while len(player_info_list) < target:
                name = f'AI候补{index}'
                if name not in player_info_list:
                    player_info_list[name] = -index
                index += 1
        if len(player_info_list) != target:
            raise ValueError(f'报名人数不足：本局需要{target}人，实际{len(player_info_list)}人。')
        if self.game_mode is None:
            self.game_mode = GameMode(game_mode=game_mode, num_players=target)
        elif self.game_mode.game_mode != game_mode:
            raise ValueError('游戏模式与已选配置不一致。')
        roles = self.game_mode.generate_role_list()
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
        if self.ai_players:
            self.transmitter.public_observer = self.ai_players.observe_public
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
            base_message = (f'🎖️ {player.name}，您是{role_emojis[player.role]} {player.role.value}，'
                            f'您无法在夜间行动。请运用您的智慧，找出真正的{Role.WEREWOLF.value}😼!')
        elif player.role in [Role.WEREWOLF, Role.WHITE_WOLF]:
            base_message = (f'🎖️ {player.name}，您是{role_emojis[player.role]} {player.role.value}！'
                            f'您的任务是骗过所有人，成为最后的赢家😈。')
            if len(werewolves) > 1:
                base_message += f'\n本局的您的队友是\n{'；\n'.join([
                    f"{i + 1}. {p.name}\n(职业：{p.role.value})" for i, p in enumerate(werewolves)
                ]) + '。'}。'
        else:
            base_message = f'🎖️ {player.name}，您的职业是：{role_emojis[player.role]} {player.role.value}😺！'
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
            await self.transmitter.send('您确定要终止游戏的运行吗？回复1确定，回复其他内容取消。')
            resp = await wait_for(10, group_id=self.transmitter.group_id, user_id=event.user_id)
            if resp == '1':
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
            name = next((p.name for p in self.player_manager.all_players if p.id == event.user_id), str(event.user_id))
            self.ai_players.observe_public(f'{name}：{event.get_message().extract_plain_text()}')
        return _

    def track_matcher(self, matcher):
        self.matchers.add(matcher)
        return matcher

    def release_matcher(self, matcher):
        self.matchers.discard(matcher)
        matcher.destroy()

    def clean_up(self):
        if self.state_machine:
            self.state_machine.clean_up()
        for matcher in list(self.matchers):
            self.release_matcher(matcher)
        self.game_interrupt_matcher = None
        self.player_help_matcher = None
        self.transmitter.public_observer = None


class GameInterrupted(Exception):
    def __str__(self):
        return f"游戏已被终止。"


def command_checker(player_manager: PlayerManager):
    async def _checker(event: MessageEvent) -> bool:
        group_id = getattr(event, 'group_id', None)
        if group_id is not None and group_id != player_manager.group_id:
            return False
        if group_id is None and not isinstance(event, PrivateMessageEvent):
            return False
        player_id = event.user_id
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
