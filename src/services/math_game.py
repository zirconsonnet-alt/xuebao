import asyncio
from typing import Callable, List, Literal, Tuple

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.internal.matcher import Matcher
from pydantic import BaseModel

from src.support.core import EmptyInput, Services, ai_tool
from src.vendorlibs.command_handler import CommandHandler
from src.vendors.nonebot_plugin_math_game.math_game import (
    LeaderboardType,
    PlayerDatabase,
    PlayerManager,
    TwentyFourGame,
)
from src.vendors.nonebot_plugin_math_game.menu_creator import MenuCreator

from .base import BaseService, check_enabled, config_property, service_action


class _MathGameStartInput(BaseModel):
    mode: Literal['normal', 'long'] = 'normal'


class _TwentyFourCommandHandler(CommandHandler):
    def __init__(self, matcher: Matcher, event: GroupMessageEvent, arg: Message):
        super().__init__(matcher, event, arg)
        self.player_manager = PlayerManager()

    @property
    def name(self) -> str:
        return "24点"

    @property
    def background(self) -> str:
        return "24.jpg"

    def get_commands(self) -> List[Tuple[str, Callable]]:
        commands = [
            ("启动", self._start_normal_game),
            ("连战", self._start_long_game),
        ]
        for leaderboard_type in LeaderboardType:
            commands.append((leaderboard_type.value, self._show_leaderboard))
        return commands

    async def _check_game_availability(self) -> bool:
        if self.player_manager.is_player_in_game(self.event.user_id) or self.player_manager.is_group_in_game(
            self.event.group_id
        ):
            await self.matcher.send("本群已有游戏正在进行！")
            return False
        return True

    async def _start_normal_game(self) -> None:
        if not await self._check_game_availability():
            return
        self.player_manager.add_group(self.event.group_id)
        self.player_manager.add_player(self.event.group_id, self.event.user_id)
        game = TwentyFourGame(self.event.group_id, self.event.user_id)
        await game.start_game()

    async def _start_long_game(self) -> None:
        if not await self._check_game_availability():
            return
        self.player_manager.add_group(self.event.group_id)
        self.player_manager.add_player(self.event.group_id, self.event.user_id)
        game = TwentyFourGame(self.event.group_id, self.event.user_id)
        await game.start_long_game()

    async def _show_leaderboard(self) -> None:
        if self.msg.isdigit():
            index = int(self.msg) - 1
            if 0 <= index < len(self.commands):
                self.msg = self.commands[index][0]
        leaderboard_type = LeaderboardType(self.msg)
        player_database = PlayerDatabase(self.event.group_id)
        leaderboard_data = player_database.get_leaderboard(leaderboard_type)
        await MenuCreator(self.matcher).show_top_players(leaderboard_data, self.msg)


class MathGameService(BaseService):
    service_type = Services.MathGame
    default_config = {"enabled": False}
    enabled = config_property("enabled")

    @service_action(cmd="24点", need_arg=True, desc="打开 24 点菜单")
    @check_enabled
    async def math_game_menu(self, event: GroupMessageEvent, matcher: Matcher, arg: Message):
        handler = _TwentyFourCommandHandler(matcher, event, arg)
        await handler.execute()

    @ai_tool(
        name='start_math24_game',
        category='math_game',
        input_model=_MathGameStartInput,
        desc=(
            '用户明确要开始 24 点时调用。mode=normal 为普通单题，mode=long 为连战。'
            '复用现有开局检查；24 点免费，不扣积分。'
        ),
    )
    async def start_math24_core(
        self,
        user_id: int,
        group_id: int,
        mode: str = 'normal',
        self_id: int = 0,
        **kwargs,
    ):
        if not self.enabled:
            return {'success': False, 'message': self.get_disabled_tool_message()}
        manager = PlayerManager()
        if manager.is_player_in_game(user_id) or manager.is_group_in_game(group_id):
            return {'success': False, 'message': '本群已有游戏正在进行。'}
        manager.add_group(group_id)
        manager.add_player(group_id, user_id)
        game = TwentyFourGame(group_id, user_id)

        async def run_game():
            try:
                if mode == 'long':
                    await game.start_long_game()
                else:
                    await game.start_game()
            except Exception as exc:
                await self.group.send_msg(f'24 点启动失败：{exc}')

        asyncio.create_task(run_game())
        return {
            'success': True,
            'message': '24 点已开始，请按群内题目作答。',
            'terminal': True,
        }

    @ai_tool(
        name='show_math24_help',
        category='math_game',
        input_model=EmptyInput,
        desc=(
            '用户询问 24 点怎么玩、规则、连战或费用时调用。只回答实际规则，'
            '不创建游戏、不扣积分。'
        ),
    )
    async def show_math24_help_core(self, **kwargs):
        return {
            'success': True,
            'message': (
                '普通 24 点每题使用四个数字和加减乘除、括号，结果等于 24；'
                '发起者每题有 3 次作答机会，其他人也可抢答。'
                '连战连续进行最多 10 题。普通局和连战都免费。'
                '每题正式答对者获得 1 积分，每日最多 3 分，并与其他四款游戏共享每日 15 分奖励上限。'
            ),
        }


__all__ = ["MathGameService"]
