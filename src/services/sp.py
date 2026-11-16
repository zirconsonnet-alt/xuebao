from typing import Callable, List, Tuple, Union

import nonebot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.internal.matcher import Matcher

from src.support.core import Services
from src.vendorlibs.command_handler import CommandHandler
from src.vendors.nonebot_plugin_sp.game import TurtleSoupGameManager
from src.vendors.nonebot_plugin_sp.tools import wait_for, wait_for_event

from .base import BaseService, check_enabled, config_property, service_action


class _TurtleSoupCommandHandler(CommandHandler):
    def __init__(self, matcher: Matcher, event: GroupMessageEvent, arg: Union[Message, str]):
        super().__init__(matcher, event, arg)
        self.manager = TurtleSoupGameManager()

    @property
    def name(self) -> str:
        return "海龟汤"

    @property
    def background(self) -> str:
        return "sp.jpg"

    def get_commands(self) -> List[Tuple[str, Callable]]:
        return [("启动", self.start_game), ("1人模式", self.start_solo_game)]

    async def start_solo_game(self) -> None:
        if not self.manager.start_solo_game(self.event.group_id, self.event.user_id, self.event.self_id):
            if self.matcher is not None:
                await self.matcher.finish("⚠️ 本群已有一个进行中的海龟汤游戏")
            return {"success": False, "message": "本群已有一个进行中的海龟汤游戏"}
        return {"success": True, "message": "已提交抽题任务，正在准备汤面。", "pending": True, "terminal": True}

    async def start_game(self) -> None:
        group_id = self.event.group_id
        host_id = self.event.user_id
        manager = TurtleSoupGameManager()
        if manager.is_game_active(group_id):
            await self.matcher.finish("⚠️ 本群已有一个进行中的海龟汤游戏")
        if not self.event.reply:
            await self.matcher.send("🐢 请发送汤面")
            response = await wait_for_event(30)
            if not response:
                await self.matcher.send("⏱️ 汤面超时未发送")
                return
            self.msg = response.message_id
        await self.matcher.send("🍲 请设置提问次数上限(0-50)，9999代表次数不限")
        max_questions = await wait_for(30)
        if not max_questions.isdigit() or (int(max_questions) > 50 and int(max_questions) != 9999):
            await self.matcher.finish("⚠️ 最大提问次数不合法")
        await self.matcher.send("🍲 海龟汤游戏创建中...")
        host_info = await nonebot.get_bot().get_group_member_info(group_id=group_id, user_id=host_id)
        host_name = host_info["card"] if host_info["card"] else host_info["nickname"]
        manager.start_game(group_id, host_id, host_name, int(self.msg), int(max_questions))


class TurtleSoupService(BaseService):
    service_type = Services.TurtleSoup
    default_config = {"enabled": False}
    enabled = config_property("enabled")

    @service_action(cmd="海龟汤单人", aliases={"单人海龟汤"},
                    desc="群友要求玩海龟汤、来一局海龟汤或让雪豹主持时调用；从本地题库随机抽题，雪豹主持，一个人即可开始。",
                    visible=False, tool_callable=True, tool_name="start_turtle_soup")
    @check_enabled
    async def solo_turtle_soup(self, event: GroupMessageEvent, matcher: Matcher = None):
        return await _TurtleSoupCommandHandler(matcher, event, "").start_solo_game()

    @service_action(cmd="海龟汤操作", visible=False, tool_callable=True, tool_name="play_turtle_soup",
                    desc="操作本群正在进行的海龟汤。action 为 question（提问或还原真相）、hint（提示）、end（结束并公布保存的真实汤底，仅发起者）、surface（汤面）、records（线索）。不得自行编造本题答案。")
    @check_enabled
    async def play_turtle_soup(self, event: GroupMessageEvent, action: str):
        # ServiceBridge 的工具事件是轻量对象，转成与原生消息相同的游戏入口。
        if not isinstance(event, GroupMessageEvent):
            text = event.get_message().extract_plain_text()
            event = GroupMessageEvent(time=0, self_id=int(event.self_id), post_type='message',
                message_type='group', sub_type='normal', user_id=int(event.user_id),
                group_id=int(event.group_id), message_id=int(event.message_id), message=Message(text),
                raw_message=text, font=0, sender={'user_id': int(event.user_id)})
        actions = {'question': 'question', 'hint': 'hint', 'end': 'end', 'surface': '汤面', 'records': '线索'}
        game = TurtleSoupGameManager().active_games.get(event.group_id)
        from src.vendors.nonebot_plugin_sp.solo import SoloTurtleSoupGame
        if not isinstance(game, SoloTurtleSoupGame) or not game.in_scope(event):
            return {'success': False, 'message': '本群没有正在进行的雪豹主持海龟汤。'}
        if action not in actions:
            return {'success': False, 'message': '不支持的游戏操作。'}
        await game.perform_action(event, actions[action])
        return {'success': True, 'message': '本局操作结果已直接发送。', 'terminal': True}

    @service_action(cmd="海龟汤", need_arg=True, desc="打开海龟汤菜单")
    @check_enabled
    async def turtle_soup_menu(self, event: GroupMessageEvent, matcher: Matcher, arg: Message):
        if getattr(event, "reply", None):
            handler = _TurtleSoupCommandHandler(matcher, event, str(event.reply.message_id))
            await handler.start_game()
            return
        handler = _TurtleSoupCommandHandler(matcher, event, arg)
        await handler.execute()


_recovery_registered = False


def activate_owned_vendor():
    global _recovery_registered
    if _recovery_registered:
        return
    nonebot.get_driver().on_bot_connect(TurtleSoupGameManager().restore_solo_games)
    _recovery_registered = True


__all__ = ["TurtleSoupService", "activate_owned_vendor"]
