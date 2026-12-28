import asyncio
from typing import Callable, List, Literal, Tuple, Union

import nonebot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
from nonebot.internal.matcher import Matcher

from src.support.core import EmptyInput, Services, ai_tool
from pydantic import BaseModel, Field
from src.vendorlibs.command_handler import CommandHandler
from src.vendors.nonebot_plugin_sp.game import TurtleSoupGameManager
from src.vendors.nonebot_plugin_sp.tools import wait_for, wait_for_event
from src.vendors.nonebot_plugin_sp.intents import is_question, requested_mode, source_text

from .base import BaseService, check_enabled, config_property, service_action

_mode_choices = {}


async def wait_mode_choice(origin):
    from nonebot_plugin_waiter import waiter
    @waiter(waits=['message'], matcher=Matcher, block=True)
    async def receive(event: GroupMessageEvent):
        if (event.self_id, event.group_id, event.user_id) != (origin.self_id, origin.group_id, origin.user_id):
            return None
        text = source_text(event)
        if text in {'退出', '取消'} or requested_mode(text):
            return event
        return None
    return await receive.wait(timeout=120, default=None)


class _AskHostInput(BaseModel):
    question: str = Field(pattern=r'[?？]\s*$')


class _PlayInput(BaseModel):
    action: Literal['question', 'hint', 'end', 'surface', 'records']


def _game_event(user_id, group_id, self_id, message_id, message):
    return GroupMessageEvent(time=0, self_id=int(self_id), post_type='message', message_type='group',
        sub_type='normal', user_id=int(user_id), group_id=int(group_id), message_id=int(message_id),
        message=Message(message), raw_message=message, font=0, sender={'user_id': int(user_id)})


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
        from src.services.registry import service_manager
        service = await service_manager.get_service(self.event.group_id, Services.TurtleSoup, self_id=self.event.self_id)
        return await service.solo_turtle_soup(self.event, self.matcher)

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
                    desc="从题库开一局海龟汤，选择雪豹主持或陪玩；每局发起者5积分，提问预算按题目难度评估。",
                    visible=False)
    @check_enabled
    async def solo_turtle_soup(self, event: GroupMessageEvent, matcher: Matcher = None):
        async def reject(message):
            if matcher is not None:
                await self.group.send_msg(message)
            return {'success': False, 'message': message}
        if TurtleSoupGameManager().is_game_active(event.group_id):
            return await reject('本群已有一个进行中的海龟汤游戏。')
        mode = requested_mode(source_text(event))
        if not mode:
            key = (event.self_id, event.group_id, event.user_id)
            task = _mode_choices.get(key)
            if task is None or task.done():
                task = asyncio.create_task(self._complete_mode_choice(event))
                _mode_choices[key] = task
                def finished(done):
                    if _mode_choices.get(key) is done:
                        _mode_choices.pop(key, None)
                    if not done.cancelled() and done.exception() is not None:
                        nonebot.logger.warning('海龟汤模式选择未完成：{}', type(done.exception()).__name__)
                task.add_done_callback(finished)
                await asyncio.sleep(0)
            await self.group.send_msg('要我亲自主持，还是陪你一起猜？回复“你来主持”或“陪我玩”。每局5积分。')
            return {'success': True, 'message': '已询问主持方式，等待用户选择；尚未开局或扣分。', 'terminal': True}
        from src.support.points import format_points_insufficient_message
        balance = self.group.db.get_balance(user_id=event.user_id, currency='points')
        if balance < 5:
            return await reject(format_points_insufficient_message(
                required_points=5, current_balance=balance, action_label='海龟汤开局'))
        from src.support.authorization import offer

        async def launch():
            if not self.enabled or self.group.db.get_balance(user_id=event.user_id, currency="points") < 5:
                return {"success": False, "message": "服务已关闭或余额不足，未开局。"}
            if not TurtleSoupGameManager().start_solo_game(
                event.group_id, event.user_id, event.self_id, mode=mode, points_db=self.group.db,
                request_id=event.message_id,
            ):
                return await reject('本群已有一个进行中的海龟汤游戏。')
            return {'success': True, 'message': '已提交抽题任务；题目准备成功后开局并扣5积分。', 'pending': True, 'terminal': True}

        label = "独立 AI 主持、雪豹陪玩" if mode == "companion" else "雪豹主持"
        return await offer(self.group, event, "海龟汤开局", f"{label}，由 {event.user_id} 支付 5 积分，余额 {balance} → {balance-5}。", launch)

    async def _complete_mode_choice(self, origin):
        selected = await wait_mode_choice(origin)
        if selected is None or source_text(selected) in {'退出', '取消'}:
            return
        result = await self.solo_turtle_soup(selected)
        if not result.get('success') and not result.get('delivered'):
            await self.group.send_msg(result['message'])

    @ai_tool(name='start_turtle_soup', category='turtle_soup', input_model=EmptyInput,
             desc='用户要开海龟汤时调用，每局发起者5积分。两种模式：雪豹亲自出题主持，知道答案；或独立AI主持人出题，雪豹和群友一起猜，都不知道答案，绝不是让用户出题。模式由程序根据用户原话确定；用户没明确选择时也必须调用本工具，由程序询问两种模式，不要自行解释成其他玩法或替用户选择。次数按抽中题目的难度设定。')
    async def start_solo_core(self, user_id: int, group_id: int, self_id: int = 0, message_id: int = 0,
                              message: str = '', _tool_context=None, **kwargs):
        # 原始消息和付费者只取自工具上下文，不允许模型改写消息后替用户选择模式。
        event = (_tool_context or {}).get('event') or _game_event(user_id, group_id, self_id, message_id, message)
        return await self.solo_turtle_soup(event)

    @service_action(cmd="海龟汤操作", visible=False,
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
            return {'success': False, 'message': '本群没有可操作的 AI 海龟汤。'}
        if game.mode == 'companion':
            return {'success': False, 'message': '本局雪豹是陪玩玩家。请直接称呼“主持人”操作游戏；雪豹只能用 ask_turtle_soup_host 以玩家身份提问。'}
        if action == 'question' and not is_question(event.get_plaintext()):
            return {'success': False, 'message': '请提出明确问题，纯问号不算提问；未扣次数。'}
        if action not in actions:
            return {'success': False, 'message': '不支持的游戏操作。'}
        result = await game.perform_action(event, actions[action])
        if isinstance(result, dict):
            return result
        return {'success': True, 'message': '本局操作结果已直接发送。', 'terminal': True}

    @ai_tool(name='play_turtle_soup', category='turtle_soup', input_model=_PlayInput,
             desc='仅雪豹亲自主持时，依据用户原消息操作本局。question 正式提问须以问号结尾；hint 提示；end 结束并公布答案（仅发起者）；surface 汤面；records 线索。陪玩模式找独立主持人，雪豹不能使用此主持工具。',
             parameters={'type': 'object', 'properties': {'action': {'type': 'string', 'enum': ['question', 'hint', 'end', 'surface', 'records']}}, 'required': ['action']})
    async def play_core(self, user_id: int, group_id: int, action: str, self_id: int = 0, message_id: int = 0,
                        message: str = '', _tool_context=None, **kwargs):
        event = (_tool_context or {}).get('event') or _game_event(user_id, group_id, self_id, message_id, message)
        return await self.play_turtle_soup(event, action)

    @ai_tool(name='ask_turtle_soup_host', category='turtle_soup', input_model=_AskHostInput,
             desc='仅在海龟汤陪玩模式使用：雪豹像普通玩家一样，把自己的推理问题提交给独立主持人。question 必须以问号结尾；与所有玩家共用本局次数，不能查询隐藏答案、索要提示或代替发起者结束。',
             parameters={'type': 'object', 'properties': {'question': {'type': 'string', 'pattern': r'[?？]\s*$', 'description': '雪豹自己提出的推理问题，例如“门铃是自己响的吗？”；必须保留句末问号'}}, 'required': ['question']})
    async def ask_host_core(self, user_id: int, group_id: int, question: str, self_id: int = 0, **kwargs):
        from src.vendors.nonebot_plugin_sp.solo import SoloTurtleSoupGame
        game = TurtleSoupGameManager().active_games.get(group_id)
        if not isinstance(game, SoloTurtleSoupGame) or game.self_id != str(self_id):
            return {'success': False, 'message': '本群没有对应的海龟汤游戏。'}
        return await game.ask_as_companion(question.strip())

    @ai_tool(
        name='show_turtle_soup_help',
        category='turtle_soup',
        input_model=EmptyInput,
        desc=(
            '用户询问海龟汤怎么玩、主持模式、陪玩模式、提问、提示、结束或费用时调用。'
            '只回答实际规则，不创建游戏、不扣积分。'
        ),
    )
    async def show_turtle_soup_help_core(self, **kwargs):
        return {
            'success': True,
            'message': (
                '海龟汤从题库抽题。雪豹可亲自主持并知道汤底，也可作为陪玩和群友一起猜。'
                '正式提问以问号结尾，主持人回答是/不是/无关；可用“提示”和“线索”。'
                '发起者可用“结束”公布汤底。AI 模式每局发起者 5 积分，真人主持免费。'
                '正式猜中者每次获得 3 积分，每日最多 6 分，并与其他四款游戏共享每日 15 分奖励上限。'
            ),
        }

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
