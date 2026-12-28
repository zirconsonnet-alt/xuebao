from typing import Union
from nonebot.matcher import Matcher
from nonebot.adapters.onebot.v11 import GroupMessageEvent, PrivateMessageEvent
from .enum import Kind, Phase
from .player import Player
from .player_manager import PlayerManager


class FormalHandler:
    @staticmethod
    def handler(player_manager: PlayerManager, phase: Phase):
        async def _(event: Union[GroupMessageEvent, PrivateMessageEvent], matcher: Matcher = None):
            raw_message = str(event.get_message()).strip()
            this_player: Player = player_manager.get_target_player(event.user_id)
            # 夜间 matcher 允许其他消息继续传播，但已识别的游戏指令只能由游戏处理。
            if matcher is not None and any(raw_message.startswith(trigger)
                    for command in this_player.command_dict.get(phase, []) for trigger in command['triggers']):
                matcher.stop_propagation()
            if phase == Phase.NIGHT and raw_message.startswith('chat') and isinstance(event, GroupMessageEvent):
                await this_player.send('狼队交流请私聊机器人，发送 chat 加内容。')
                return
            if (phase == Phase.NIGHT
                    and this_player.kind == Kind.WEREWOLF
                    and this_player.wolf_chat_observer
                    and any(token in raw_message for token in (
                        '你决定', '你来决定', '交给你', '你定刀', '由你定',
                        '你来定', '听你的安排',
                    ))):
                this_player.wolf_chat_observer(this_player, raw_message)
                return
            funcs = {
                'get_target_player': player_manager.get_target_player,
                'get_target_players': player_manager.get_target_players,
                'get_chat_room': lambda: player_manager.chat_room
            }
            await this_player.handle_command(raw_message, phase, funcs)

        return _


class TestHandler:
    @staticmethod
    def handler(player_manager: PlayerManager, phase: Phase):
        async def _(event: Union[GroupMessageEvent, PrivateMessageEvent]):
            try:
                user_input = str(event.get_message()).strip()
                raw_message = user_input[1:]
                if not user_input[0].isdigit() and int(user_input[0]) < len(player_manager.player_list):
                    return
                this_player: Player = player_manager.get_target_player(int(user_input[0]))
                funcs = {
                    'get_target_player': player_manager.get_target_player,
                    'get_target_players': player_manager.get_target_players,
                    'get_chat_room': lambda: player_manager.chat_room
                }
                await this_player.handle_command(raw_message, phase, funcs)
            except Exception as e:
                print(e)
        return _
