import traceback
from typing import Callable, List, Tuple

from nonebot import logger
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.internal.matcher import Matcher

from src.support.core import Services
from src.vendorlibs.command_handler import CommandHandler
from src.vendors.nonebot_plugin_werewolf.enum import Mode, data_dir
from src.vendors.nonebot_plugin_werewolf.game import Game
from src.vendors.nonebot_plugin_werewolf.game_mode import GameMode
from src.vendors.nonebot_plugin_werewolf.strategy import MEDIUM_ROLES, WEAK_ROLES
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
                messages=messages, response_format={'type': 'json_object'},
                max_tokens=250 if '"wolf_turn":' in messages[-1]['content'] else 600,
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
        transformed = False
        try:
            await transmitter.send(
                "请选择游戏模式：\n"
                f"1.{Mode.STANDARD.value}（5-9人）\n"
                f"2.{Mode.SUPER_RIDER.value}（6-9人）\n"
                f"3.{Mode.SUPER_HUNTER.value}（5-9人）\n"
                "10秒未选择则使用标准模式。"
            )
            scope = {'group_id': self.event.group_id, 'user_id': self.event.user_id}
            choice = await wait_for(10, choices={'1', '2', '3'}, **scope)
            game_mode = {'1': Mode.STANDARD, '2': Mode.SUPER_RIDER, '3': Mode.SUPER_HUNTER}.get(choice, Mode.STANDARD)
            counts = GameMode.supported_counts(game_mode)
            await transmitter.send(f"请选择本局人数：{'、'.join(map(str, counts))}。\n30秒未选择则取消开局。")
            count = await wait_for(30, choices={str(n) for n in counts}, **scope)
            if not count:
                await transmitter.send('未选择人数，本次开局已取消。')
                return
            configuration = GameMode(game_mode, int(count))
            for quantity, pool, attr, label in (
                (configuration.template.medium_count, MEDIUM_ROLES, 'medium_role', '中神'),
                (configuration.template.weak_count, WEAK_ROLES, 'weak_role', '弱神'),
            ):
                if not quantity:
                    continue
                options = {str(i): role for i, role in enumerate(pool, 1)}
                await transmitter.send(f"请选择本局{label}：\n" + '\n'.join(f'{key}.{role.value}' for key, role in options.items()))
                selected = await wait_for(30, choices=set(options), **scope)
                if not selected:
                    await transmitter.send(f'未选择{label}，本次开局已取消。')
                    return
                setattr(configuration, attr, options[selected])
            configuration.generate_role_list()
            await transmitter.send(f'本局配置（{configuration.num_players}人）：\n{configuration.display_role_list()}\n胜负规则：屠城；双方全部出局为平局。')
            await transmitter.send(f'是否启用 AI 候补？\n1.启用（报名结束后补至{configuration.num_players}人）\n2.关闭\n10秒未选择则关闭。')
            ai_enabled = await wait_for(10, choices={'1', '2'}, **scope) == '1'
            await transmitter.send(
                f"{game_mode.value}已准备就绪！AI候补：{'开启' if ai_enabled else '关闭'}\n"
                "✅发送【我要参加】可加入游戏，等待时间为120秒，发送【参与结束】可提前开始，"
                "如果您不清楚游戏规则，请发送“help”进行查看！"
            )
            game = Game(transmitter, ai_complete=_ai_completion(self.event.group_id) if ai_enabled else None,
                        configuration=configuration)
            await transmitter.transform_in()
            transformed = True
            await game.join_game(game_mode, self.event.group_id)
            await game.state_machine.start_game()
        except ValueError as exc:
            await transmitter.send(f'无法开局：{exc}')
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
                if transformed:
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
