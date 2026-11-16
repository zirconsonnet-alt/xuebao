import traceback
from typing import Callable, List, Tuple

from nonebot import logger
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.internal.matcher import Matcher

from src.support.core import Services
from src.vendorlibs.command_handler import CommandHandler
from src.vendors.nonebot_plugin_werewolf.enum import Mode, data_dir
from src.vendors.nonebot_plugin_werewolf.game import Game
from src.vendors.nonebot_plugin_werewolf.menu_creator import WerewolfMenuCreator
from src.vendors.nonebot_plugin_werewolf.player import PlayerDatabase
from src.vendors.nonebot_plugin_werewolf.player_registry import PlayerRegistry
from src.vendors.nonebot_plugin_werewolf.tool import wait_for
from src.vendors.nonebot_plugin_werewolf.transmitter import Transmitter

from .base import BaseService, check_enabled, config_property, service_action


def _ai_completion(group_id):
    async def complete(messages):
        from ._ai.assistant import get_ai_assistant_manager
        from ._ai.model_requests import create_completion, detached_model_run

        assistant = get_ai_assistant_manager().get_group_server(group_id)
        client = assistant._get_client_for_model(assistant.model).with_options(timeout=15, max_retries=0)
        # 只复用模型配置；每个候补请求的上下文由游戏单独提供。
        with detached_model_run():
            response = await create_completion(
                client, model=assistant.model, temperature=assistant.temperature,
                messages=messages, response_format={'type': 'json_object'}, max_tokens=600,
                extra_body={'thinking': {'type': 'disabled'}},
            )
        return response.choices[0].message.content
    return complete


class _WerewolfCommandHandler(CommandHandler):
    def __init__(self, matcher: Matcher, event: GroupMessageEvent, arg: Message):
        super().__init__(matcher, event, arg)
        self.player_registry = PlayerRegistry()

    @property
    def name(self) -> str:
        return "雪豹杀"

    @property
    def background(self) -> str:
        return "werewolf.jpg"

    def get_commands(self) -> List[Tuple[str, Callable]]:
        return [
            ("启动", self._start_game),
            ("总榜", self._show_leaderboard),
        ]

    async def _check_game_availability(self) -> bool:
        if self.event.group_id in self.player_registry.games_info.keys():
            await self.matcher.send("❌ 本群已有游戏正在进行！")
            return False
        return True

    async def _start_game(self) -> None:
        if not await self._check_game_availability():
            return
        self.player_registry.add_group(self.event.group_id)
        transmitter = Transmitter(self.event.group_id)
        game = None
        try:
            await transmitter.send(
                "请选择游戏模式：\n"
                f"1.{Mode.CLASSIC.value}（3-9人）\n"
                f"2.{Mode.HUNTER.value}（3-9人）\n"
                f"3.{Mode.RIDER.value}（3-9人）\n"
                f"4.{Mode.GUARD.value}（3-9人）\n"
                f"5.{Mode.SUPER_HUNTER.value}（3-5人）\n"
                "如10秒内未选择，将自动使用经典模式"
            )
            scope = {'group_id': self.event.group_id, 'user_id': self.event.user_id}
            choice = await wait_for(10, choices={'1', '2', '3', '4', '5'}, **scope)
            mode_mapping = {
                "1": Mode.CLASSIC, "2": Mode.HUNTER, "3": Mode.RIDER,
                "4": Mode.GUARD, "5": Mode.SUPER_HUNTER,
            }
            game_mode = mode_mapping.get(choice, Mode.CLASSIC)
            await transmitter.send('是否启用 AI 候补？\n1.启用（报名结束后补至最低开局人数）\n2.关闭\n10秒未选择则关闭。')
            ai_enabled = await wait_for(10, choices={'1', '2'}, **scope) == '1'
            await transmitter.send(
                f"{game_mode.value}已准备就绪！AI候补：{'开启' if ai_enabled else '关闭'}\n"
                "✅发送【我要参加】可加入游戏，等待时间为120秒，发送【参与结束】可提前开始，"
                "如果您不清楚游戏规则，请发送“help”进行查看！"
            )
            game = Game(transmitter, ai_complete=_ai_completion(self.event.group_id) if ai_enabled else None)
            await transmitter.transform_in()
            await game.join_game(game_mode, self.event.group_id)
            await game.state_machine.start_game()
        except Exception as exc:
            logger.error(f"游戏运行出错: {str(exc)}")
            traceback.print_exc()
            await transmitter.send(f"游戏异常终止: {str(exc)}")
        finally:
            try:
                if game:
                    game.clean_up()
            finally:
                self.player_registry.clear_game(self.event.group_id)
                await transmitter.transform_out()

    async def _show_leaderboard(self) -> None:
        player_db = PlayerDatabase(data_dir)
        player_db.create_table()
        await WerewolfMenuCreator(self.matcher).show_top_players(player_db.all_players())


class WerewolfService(BaseService):
    service_type = Services.Werewolf
    default_config = {"enabled": False}
    enabled = config_property("enabled")

    @service_action(cmd="雪豹杀", aliases={"狼人杀"}, need_arg=True, desc="打开雪豹杀菜单")
    @check_enabled
    async def werewolf_menu(self, event: GroupMessageEvent, matcher: Matcher, arg: Message):
        handler = _WerewolfCommandHandler(matcher, event, arg)
        await handler.execute()


__all__ = ["WerewolfService"]
