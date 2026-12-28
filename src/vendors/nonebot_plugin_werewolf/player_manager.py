import re
from typing import Dict, Optional, List, Union
from nonebot import logger
from .player import CIRCLED_SEAT_NUMBERS, PlayerFactory, PlayerDatabase, Player
from .enum import Role, Phase, role_emojis
from .player_registry import PlayerRegistry
from .transmitter import Transmitter


class PlayerManager:
    """
    游戏状态类，管理玩家状态，并负责与玩家行动的交互。
    Attributes:
        victims (List[Any]): 临时受害人列表，用于存储当前游戏中的受害者。
        player_list (List[Any]): 全部玩家列表，包含所有参与游戏的玩家。
        player_registry (PlayerManager): 游戏玩家管理实例，负责管理玩家的增删改查。
        player_dict (Dict[str, List[Any]]): 根据职业划分的玩家字典，角色名称为键，玩家列表为值。
        last_words (Dict[Any, str]): 遗言字典，用于存储已死亡玩家的遗言。
    """
    def __init__(self, group_id: int, player_registry: PlayerRegistry, transmitter: Transmitter, ai_players=None):
        self.group_id = group_id
        self.player_registry = player_registry
        self.transmitter = transmitter
        self.victims: List[Player] = []
        self.player_list: List[Player] = []
        self.all_players: List[Player] = []
        self.player_dict: Dict[Role, List[Player]] = {}
        self.last_words = {}
        self.ai_players = ai_players
        self.phase = None
        self.active_players = []
        self.night_number = 0
        self.round_number = 0
        self.speech_order = []
        self.speech_spoken = []
        self.action_records = []
        self.vote_results = []

    @property
    def players_able_to_act(self):
        return [player for player in self.player_list if not player.handled]

    @property
    def chat_room(self):
        if self.phase != Phase.NIGHT:
            return []
        return [player for player in self.active_players
                if player.role in (Role.WEREWOLF, Role.WHITE_WOLF) and not player.dead and not player.handled]

    def set_player_list(self, player_info_list: Dict[str, int], role_list: List[Role]):
        """
        根据玩家信息字典初始化玩家对象，并将其添加到管理器和角色字典中。
        Args:
            player_info_list (Dict[str, int]): 包含玩家名称和id的字典，键为玩家名称（str），值为玩家ID（int）。
            role_list: List (List[Role]): 玩家职业列表。
        """
        if len(role_list) < len(player_info_list):
            raise ValueError("角色数量不足")
        for name, player_id in player_info_list.items():
            role = role_list.pop(0)
            self._add_player_to_list(player_id, name, role)
        for seat, player in enumerate(self.player_list, 1):
            player.seat = seat
        has_ai = any(player.is_ai for player in self.player_list)
        has_human = any(not player.is_ai for player in self.player_list)
        for player in self.player_list:
            player.display_markers = has_ai and has_human
        for player in self.player_list:
            role = player.role
            if role not in self.player_dict:
                self.player_dict[role] = []
            self.player_dict[role].append(player)
        self.player_registry.add_players(self.group_id, [pid for pid in player_info_list.values() if pid > 0])
        self.all_players = self.player_list.copy()

    def _add_player_to_list(self, player_id: int, name: str, role: Role):
        """
        增加玩家实例并将其添加到玩家列表中。
        Args:
            player_id (int): 要添加的玩家的id
            name (str): 要添加的玩家的昵称
            role (str): 要添加的玩家的职业
        """
        player_group_name = name if player_id < 0 else PlayerDatabase().get_player_name(player_id)
        player = PlayerFactory.create_player(
            player_id=player_id,
            name=name,
            group_name=player_group_name,
            role=role,
            transmitter=self.transmitter
        )
        if player_id < 0:
            self.ai_players.register(player)
        if self.ai_players:
            player.wolf_chat_observer = self.ai_players.observe_wolf_chat
        player.action_observer = self.record_player_action
        self.player_list.append(player)

    def record_player_action(
        self,
        player,
        *,
        phase,
        command,
        action_type,
        targets,
        success,
        before_dead,
        after_dead,
    ):
        self.action_records.append({
            'round_id': self.round_number,
            'phase': phase.value,
            'player_id': player.id,
            'player_name': player.name,
            'role': player.role.value,
            'camp': player.kind.value,
            'command': command,
            'action_type': action_type,
            'success': bool(success),
            'targets': [
                {
                    **target,
                    'dead_before': bool(before_dead.get(target['id'], False)),
                    'dead_after': bool(after_dead.get(target['id'], False)),
                }
                for target in targets
            ],
        })

    @staticmethod
    def format_day_speech_order(players: List[Player]) -> str:
        return '；\n'.join(
            player.display_name
            for player in players
        )

    def set_speech_order(self, players: List[Player]):
        self.speech_order = list(players)
        self.speech_spoken = []

    def mark_speech_spoken(self, player: Player):
        if player not in self.speech_spoken:
            self.speech_spoken.append(player)

    def speech_state(self):
        order = list(self.speech_order)
        spoken = [player for player in order if player in self.speech_spoken]
        unspoken = [player for player in order if player not in self.speech_spoken]
        return {
            'order': [
                {'seat': player.seat, 'name': player.name, 'alive': not player.dead}
                for player in order
            ],
            'spoken': [
                {'seat': player.seat, 'name': player.name}
                for player in spoken
            ],
            'not_spoken': [
                {'seat': player.seat, 'name': player.name}
                for player in unspoken
            ],
            'current': [
                {'seat': player.seat, 'name': player.name}
                for player in self.players_able_to_act
            ],
        }

    def _get_player_by_name(self, name: str) -> Optional[Player]:
        try:
            logger.info(f"正在寻找名为{name}的玩家")
            exact = next((player for player in self.player_list if player.name == name), None)
            if exact is not None:
                return exact
            normalized = self._normalize_player_name(name)
            aliases = [
                player for player in self.player_list
                if self._normalize_player_name(player.name) == normalized
            ]
            return aliases[0] if len(aliases) == 1 else None
        except Exception as e:
            print(e)
            return None

    def _get_player_by_id(self, player_id: str) -> Optional[Player]:
        try:
            if not str(player_id).isdigit():
                return None
            logger.info(f"正在寻找id为{player_id}的玩家")
            return next((player for player in self.player_list if player.id == int(player_id)), None)
        except Exception as e:
            print(e)
            return None

    def _get_player_by_index(self, index: str) -> Optional[Player]:
        try:
            if not str(index).isdigit():
                return None
            logger.info(f"正在寻找索引为{index}的玩家")
            target_player = self.all_players[int(index)-1]
            return target_player if target_player in self.player_list else None
        except Exception as e:
            print(e)
            return None

    def _get_player_by_circled_seat(self, info: str) -> Optional[Player]:
        text = str(info or '').strip()
        if not text or text[0] not in CIRCLED_SEAT_NUMBERS:
            return None
        seat = CIRCLED_SEAT_NUMBERS.index(text[0]) + 1
        try:
            target_player = self.all_players[seat - 1]
            return target_player if target_player in self.player_list else None
        except IndexError:
            return None

    def _get_player_by_seat_label(self, info: str) -> Optional[Player]:
        """兼容模型常见的“2号玩家”“2. 🤖玩家”目标写法。"""
        match = re.match(r'^\s*(\d+)\s*(?:号|[.．、])?\s*(.*?)\s*$', str(info))
        if match is None:
            return None
        seat_text, name_text = match.groups()
        try:
            target_player = self.all_players[int(seat_text) - 1]
        except (IndexError, ValueError):
            return None
        if target_player not in self.player_list:
            return None
        if not name_text:
            return target_player
        normalized = self._normalize_player_name(name_text)
        aliases = {
            self._normalize_player_name(target_player.name),
            target_player.name,
        }
        return target_player if normalized in aliases else None

    @staticmethod
    def _normalize_player_name(value):
        text = str(value or '').strip()
        if text and text[0] in CIRCLED_SEAT_NUMBERS:
            text = text[1:].lstrip()
        text = re.sub(r'^\d+\s*(?:号|[.．、])\s*', '', text)
        return text.lstrip('🤖👤').strip()

    def _get_player_by_at(self, msg: str) -> Optional[Player]:
        try:
            cq_code_match = re.match(r'\[CQ:at,qq=(\d+)]', str(msg))
            target_player = self._get_player_by_id(cq_code_match.group(1))
            return target_player
        except Exception as e:
            print(e)
            return None

    def get_target_player(self, info: Union[int, str]) -> Player:
        info = str(info)
        target_player = self._get_player_by_circled_seat(info)
        if target_player:
            return target_player
        target_player = self._get_player_by_name(info)
        if target_player:
            return target_player
        target_player = self._get_player_by_seat_label(info)
        if target_player:
            return target_player
        target_player = self._get_player_by_index(info)
        if target_player:
            return target_player
        target_player = self._get_player_by_id(info)
        if target_player:
            return target_player
        target_player = self._get_player_by_at(info)
        if target_player:
            return target_player
        raise ValueError(
            '❌ 您未成功指定玩家。请使用如下方式指定目标玩家：\n序号：『您要使用的指令』1\n（如“杀害1”：杀害序号为1的玩家）\n'
            '玩家名：『您要使用的指令』雪豹\n（如“预言雪豹”:预言“雪豹”的身份）\n@（群内使用）：『您要使用的指令』@目标玩家\n（如“我投@牢雪豹”：投“牢雪豹”一票）'
        )

    def get_target_players(self, combined_info: str) -> List[Player]:
        parts = combined_info.split('+')
        if len(parts) != 2:
            raise ValueError("参数必须由两个部分通过 '+' 连接")
        part1, part2 = parts
        player1 = self.get_target_player(part1)
        player2 = self.get_target_player(part2)
        return [player1, player2]

    async def _remove_player(self, player: Player):
        """
        从游戏和玩家管理器中移除玩家。
        Args:
            player (Player): 要移除的玩家对象。
        """
        logger.info(f"{player.name}已被移除。")
        self.player_list.remove(player)
        self.player_dict[player.role].remove(player)
        self.player_registry.remove_player(self.group_id, player.id)
        await self.transmitter.ban(player.id, 300)

    def alive_players(self) -> str:
        return '🐆-------玩家列表-------🥷\n' + '；\n'.join([
            f"{p.display_name}{self._revealed_role_label(p)}"
            f"{' ❌' if p.dead else ' ✅'}"
            for p in self.all_players
        ]) + '。'

    @staticmethod
    def _revealed_role_label(player) -> str:
        revealed = (
            player.role == Role.NERD and getattr(player, 'have_revealed', False)
            or player.role == Role.HUNTER and getattr(player, 'have_shot', False)
            or player.role == Role.RIDER and getattr(player, 'have_dueled', False)
            or player.role == Role.WHITE_WOLF and getattr(player, 'have_exploded', False)
        )
        return (
            f'（{role_emojis[player.role]} {player.role.value}）'
            if revealed else ''
        )

    async def end_vote_at_day(self):
        """
        根据投票结果，令得票最高的玩家死亡。
        """
        alive_players = [player for player in self.player_list if not player.dead]
        eligible_players = [
            player for player in alive_players
            if player.can_act(Phase.DAY)
        ]
        voted_targets = [
            player for player in alive_players
            if player.vote_count > 0
        ]
        top_players = []
        if voted_targets:
            max_votes = max(player.vote_count for player in voted_targets)
            top_players = [
                player for player in voted_targets
                if player.vote_count == max_votes
            ]

        target_player = top_players[0] if len(top_players) == 1 else None
        if target_player is not None:
            target_player.set_dead(True, 'vote')
            target_voters = [
                player for player in alive_players
                if player.vote_target is target_player
            ]
            self.vote_results.append({
                'round_id': self.round_number,
                'target': target_player.name,
                'target_id': target_player.id,
                'voters': [player.name for player in target_voters],
                'eliminated': True,
            })
            if self.ai_players:
                self.ai_players.record_vote_result(
                    target_player,
                    target_voters,
                )

        lines = ["🗳️ 今日投票票型", ""]
        for candidate in sorted(
            voted_targets,
            key=lambda player: (-player.vote_count, player.seat),
        ):
            voters = [
                player for player in alive_players
                if player.vote_target is candidate
            ]
            lines.append(
                f"🎯【{candidate.vote_count:g}票】{candidate.display_name}"
            )
            lines.append(
                "👥 投票人：" + "、".join(
                    f"{player.display_name}"
                    f"{'（👑 警长）' if player._is_chief else ''}"
                    for player in sorted(voters, key=lambda item: item.seat)
                )
            )
            lines.append("")

        abstained = [
            player for player in eligible_players
            if player.abstained
        ]
        if abstained:
            lines.extend([
                "🚫【弃权】",
                "👥 投票人：" + "、".join(
                    player.display_name
                    for player in sorted(abstained, key=lambda item: item.seat)
                ),
                "",
            ])
        not_voted = [
            player for player in eligible_players
            if player.vote_target is None and not player.abstained
        ]
        if not_voted:
            lines.extend([
                "⏳【未投票】",
                "👥 投票人：" + "、".join(
                    player.display_name
                    for player in sorted(not_voted, key=lambda item: item.seat)
                ),
                "",
            ])

        if target_player is not None:
            lines.append(f"⚔️ {target_player.display_name}被放逐")
        elif top_players:
            lines.append("⚖️ 平票，本轮无人被放逐")
        else:
            lines.append("⚖️ 无人获得有效票，本轮无人被放逐")
        await self.transmitter.send("\n".join(lines).rstrip())

    async def end_vote_at_election(self):
        """
        根据投票结果，令得票最高的玩家死亡。
        """
        candidates = [
            player for player in self.player_list
            if player._is_police
        ]
        voters = [
            player for player in self.player_list
            if not player._is_police
        ]
        voted_targets = [
            candidate for candidate in candidates
            if candidate.vote_count > 0
        ]
        top_players = []
        if voted_targets:
            max_votes = max(candidate.vote_count for candidate in voted_targets)
            top_players = [
                candidate for candidate in voted_targets
                if candidate.vote_count == max_votes
            ]
        target_player = top_players[0] if len(top_players) == 1 else None
        if target_player is not None:
            target_player.set_chief(True)

        lines = ["🗳️ 警长投票票型", ""]
        for candidate in sorted(
            voted_targets,
            key=lambda player: (-player.vote_count, player.seat),
        ):
            candidate_voters = [
                voter for voter in voters
                if voter.vote_target is candidate
            ]
            lines.append(
                f"🎯【{candidate.vote_count:g}票】{candidate.display_name}"
            )
            lines.append(
                "👥 投票人：" + "、".join(
                    voter.display_name
                    for voter in sorted(candidate_voters, key=lambda item: item.seat)
                )
            )
            lines.append("")

        abstained = [voter for voter in voters if voter.abstained]
        if abstained:
            lines.extend([
                "🚫【弃权】",
                "👥 投票人：" + "、".join(
                    voter.display_name
                    for voter in sorted(abstained, key=lambda item: item.seat)
                ),
                "",
            ])
        not_voted = [
            voter for voter in voters
            if voter.vote_target is None and not voter.abstained
        ]
        if not_voted:
            lines.extend([
                "⏳【未投票】",
                "👥 投票人：" + "、".join(
                    voter.display_name
                    for voter in sorted(not_voted, key=lambda item: item.seat)
                ),
                "",
            ])
        if target_player is not None:
            lines.append(f"👑 {target_player.display_name}成为警长")
        elif top_players:
            lines.append("⚖️ 平票，警长空缺")
        else:
            lines.append("⚖️ 无人获得有效票，警长空缺")
        await self.transmitter.send("\n".join(lines).rstrip())
        return

    async def set_players_able_to_act(
            self,
            players: List[Player],
            phase: Phase
    ):
        self.phase = phase
        print(f'{','.join([p.name for p in players])}')
        print(f'{','.join([str(p.handled) for p in players])}')
        players_able_to_act = [player for player in players if player.can_act(phase)]
        self.active_players = players_able_to_act
        for player in self.player_list:
            player.set_in_room(False)
        # 先激活整个行动组，再发送通知，避免首位玩家操作时其他队友尚未进入房间。
        for player in players_able_to_act:
            player.set_in_room(True)
            player.set_handled(False)
            player.night_number = self.night_number
        for player in set(players_able_to_act):
            await player.notice(info={
                'phase': phase,
                'alive_players': self.alive_players,
                'other_werewolves': len(players_able_to_act) > 1,
                'victims': lambda: [victim for victim in self.player_list if victim.dead]
            })

    async def refresh(self):
        for player in list(self.player_list):
            if player.dead:
                await self._remove_player(player)
                continue
            player.reset_states()
