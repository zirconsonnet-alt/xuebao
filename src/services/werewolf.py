import asyncio
import traceback
from itertools import combinations
from types import SimpleNamespace
from typing import Callable, List, Tuple

from nonebot import logger
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.internal.matcher import Matcher

from src.support.core import EmptyInput, Services, ai_tool
from src.vendorlibs.command_handler import CommandHandler
from src.vendors.nonebot_plugin_werewolf.enum import Mode, data_dir, role_emojis
from src.support.achievements import format_achievement_profile
from src.vendors.nonebot_plugin_werewolf.game import Game
from src.vendors.nonebot_plugin_werewolf.game_mode import GameMode
from src.vendors.nonebot_plugin_werewolf.strategy import MEDIUM_ROLES, WEAK_ROLES
from src.vendors.nonebot_plugin_werewolf.menu_creator import WerewolfMenuCreator
from src.vendors.nonebot_plugin_werewolf.player import PlayerDatabase
from src.vendors.nonebot_plugin_werewolf.player_registry import PlayerRegistry
from src.vendors.nonebot_plugin_werewolf.presets import werewolf_guide
from src.vendors.nonebot_plugin_werewolf.tool import wait_for
from src.vendors.nonebot_plugin_werewolf.transmitter import Transmitter

from .base import BaseService, check_enabled, config_property, service_action


def _ai_completion(group_id, self_id=None):
    async def complete(messages):
        from ._ai.assistant import get_ai_assistant_manager
        from ._ai.model_requests import create_completion, detached_model_run

        manager = get_ai_assistant_manager()
        assistant = (
            manager.get_group_server(group_id, self_id=self_id)
            if self_id not in (None, "")
            else manager.get_group_server(group_id)
        )
        client = assistant._get_client_for_model(assistant.model).with_options(timeout=10, max_retries=0)
        # 只复用模型配置；每个候补请求的上下文由游戏单独提供。
        with detached_model_run(bot_id=self_id, group_id=group_id, flow="game"):
            response = await create_completion(
                client, model=assistant.model, temperature=assistant.temperature,
                messages=messages, response_format={'type': 'json_object'},
                max_tokens=180 if '"wolf_turn":' in messages[-1]['content'] else 300,
                extra_body={'thinking': {'type': 'disabled'}},
            )
        return response.choices[0].message.content
    return complete


class _WerewolfCommandHandler(CommandHandler):
    def __init__(self, matcher: Matcher, event: GroupMessageEvent, arg: Message, points_db=None):
        super().__init__(matcher, event, arg)
        self.player_registry = PlayerRegistry()
        self.points_db = points_db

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
            ("成就", self._show_achievements),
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
                f"1.{Mode.STANDARD.value}（5-11人）\n"
                f"2.{Mode.SUPER_RIDER.value}（6-9人）\n"
                f"3.{Mode.SUPER_HUNTER.value}（5-11人）\n"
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
            medium_count = configuration.template.medium_count
            weak_count = configuration.template.weak_count
            options = {}
            if medium_count or weak_count:
                role_choices = list(
                    combinations(MEDIUM_ROLES, medium_count)
                ) if medium_count else [()]
                weak_choices = list(WEAK_ROLES) if weak_count else [None]
                for mediums in role_choices:
                    for weak in weak_choices:
                        index = str(len(options) + 1)
                        options[index] = (list(mediums), weak)
            if options:
                option_lines = []
                for key, (mediums, weak) in options.items():
                    names = [
                        f'{role_emojis[role]} {role.value}'
                        for role in mediums
                    ]
                    if weak is not None:
                        names.append(f'{role_emojis[weak]} {weak.value}')
                    option_lines.append(f"{key}.{' + '.join(names)}")
                await transmitter.send(
                    '请选择本局角色组合：\n'
                    + '\n'.join(option_lines)
                    + '\n30秒未选择则取消开局。'
                )
                selected = await wait_for(
                    30,
                    choices=set(options),
                    **scope,
                )
                if not selected:
                    await transmitter.send('未选择角色组合，本次开局已取消。')
                    return
                selected_mediums, selected_weak = options[selected]
                configuration.medium_roles = selected_mediums
                configuration.medium_role = (
                    selected_mediums[0]
                    if len(selected_mediums) == 1
                    else None
                )
                configuration.weak_role = selected_weak
            configuration.generate_role_list()
            victory_rule = '屠边' if game_mode == Mode.STANDARD else '屠城'
            await transmitter.send(
                f'本局配置（{configuration.num_players}人）：\n'
                f'{configuration.display_role_list()}\n'
                f'胜负规则：{victory_rule}；双方全部出局为平局。'
            )
            await transmitter.send(f'是否启用 AI 候补？\n1.启用（报名结束后补至{configuration.num_players}人）\n2.关闭\n10秒未选择则关闭。')
            ai_enabled = await wait_for(10, choices={'1', '2'}, **scope) == '1'
            await transmitter.send(
                f"{game_mode.value}已准备就绪！AI候补：{'开启' if ai_enabled else '关闭'}\n"
                "✅发送【我要参加】可加入游戏，等待时间为120秒，发送【参与结束】可提前开始，"
                "如果您不清楚游戏规则，请发送“help”进行查看！"
            )
            game = Game(transmitter, ai_complete=_ai_completion(
                self.event.group_id, getattr(self.event, "self_id", None)
            ) if ai_enabled else None,
                        configuration=configuration)
            game.points_db = self.points_db
            game.payment_event = self.event
            game.payer_id = self.event.user_id
            game.game_request_id = getattr(self.event, 'message_id', 0)
            await transmitter.transform_in()
            transformed = True
            await game.join_game(game_mode, self.event.group_id)
            await game.state_machine.start_game()
        except ValueError as exc:
            if game and hasattr(game, 'refund_ai_assistance'):
                game.refund_ai_assistance()
            await transmitter.send(f'无法开局：{exc}')
        except Exception as exc:
            if game and hasattr(game, 'refund_ai_assistance'):
                game.refund_ai_assistance()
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

    async def _show_achievements(self) -> None:
        await self.matcher.send(format_achievement_profile(self.event.user_id))


class WerewolfService(BaseService):
    service_type = Services.Werewolf
    default_config = {"enabled": False}
    enabled = config_property("enabled")

    @service_action(cmd="雪豹杀", aliases={"狼人杀"}, need_arg=True, desc="打开雪豹杀菜单")
    @check_enabled
    async def werewolf_menu(self, event: GroupMessageEvent, matcher: Matcher, arg: Message):
        handler = _WerewolfCommandHandler(matcher, event, arg, points_db=self.group.db)
        await handler.execute()

    @ai_tool(
        name='start_werewolf_game',
        category='werewolf',
        input_model=EmptyInput,
        desc=(
            '用户明确要开始雪豹杀/狼人杀时调用。只启动现有模式、人数、角色和报名流程，'
            '不替用户选择配置；复用同一功能开关与检查。'
        ),
    )
    async def start_werewolf_core(
        self,
        user_id: int,
        group_id: int,
        self_id: int = 0,
        message_id: int = 0,
        message: str = '',
        _tool_context=None,
        **kwargs,
    ):
        if not self.enabled:
            return {'success': False, 'message': self.get_disabled_tool_message()}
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
        matcher = SimpleNamespace(send=self.group.send_msg)
        handler = _WerewolfCommandHandler(
            matcher,
            event,
            Message('启动'),
            points_db=self.group.db,
        )

        async def run_game():
            await handler._start_game()

        asyncio.create_task(run_game())
        return {
            'success': True,
            'message': '雪豹杀开局流程已启动，请在群内继续选择配置。',
            'terminal': True,
        }

    @ai_tool(
        name='show_werewolf_help',
        category='werewolf',
        input_model=EmptyInput,
        desc=(
            '用户询问雪豹杀/狼人杀怎么玩、角色、流程、操作或结算时调用。'
            '直接发送项目维护的合并帮助记录，不创建游戏、不扣积分。'
        ),
    )
    async def show_werewolf_help_core(self, **kwargs):
        await self.group.send_forward_msg(werewolf_guide)
        return {
            'success': True,
            'message': '雪豹杀帮助已发送。',
            'delivered': True,
            'terminal': True,
        }


__all__ = ["WerewolfService"]
