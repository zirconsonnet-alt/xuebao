import random

import nonebot
from nonebot.adapters.onebot.v11 import GroupMessageEvent

from src.support.core import Services
from src.support.group import run_flow

from .base import BaseService, config_property, service_action, service_message

class ChatService(BaseService):
    service_type = Services.Chat
    default_config = {
        "enabled": False,
        "auto_emoji_enabled": True,
        "auto_like_enabled": True,
        "emoji_ids": [2, 63, 76, 109, 201],
    }
    settings_schema = [
        {"key": "auto_emoji_enabled", "title": "自动表情回复", "description": "控制机器人是否自动给消息点表情。", "type": "bool", "group": "互动开关"},
        {"key": "auto_like_enabled", "title": "自动点赞", "description": "控制机器人是否自动给好友点赞。", "type": "bool", "group": "互动开关"},
    ]
    enabled = config_property("enabled")
    auto_emoji_enabled = config_property("auto_emoji_enabled")
    auto_like_enabled = config_property("auto_like_enabled")
    emoji_ids = config_property("emoji_ids")

    def __init__(self, group):
        super().__init__(group)
        self._liked_users = []

    @service_message(desc="自动表情回复和点赞", priority=5, block=False)
    async def auto_react(self, event: GroupMessageEvent):
        if not self.enabled:
            return
        await self._auto_emoji_react(event)
        await self._auto_like_user(event)

    async def _auto_emoji_react(self, event: GroupMessageEvent):
        if not self.auto_emoji_enabled:
            return
        if event.user_id in self._liked_users:
            return
        try:
            emoji_id = random.choice(self.emoji_ids)
            await nonebot.get_bot().set_msg_emoji_like(message_id=event.message_id, emoji_id=emoji_id)
        except Exception as exc:
            print(f"自动表情回复失败: {exc}")

    async def _auto_like_user(self, event: GroupMessageEvent):
        if not self.auto_like_enabled:
            return
        if event.user_id in self._liked_users:
            return
        self._liked_users.append(event.user_id)
        try:
            friend_list = await nonebot.get_bot().get_friend_list()
            friend_ids = [friend["user_id"] for friend in friend_list]
            if event.user_id in friend_ids:
                await nonebot.get_bot().send_like(user_id=event.user_id, times=1)
                await nonebot.get_bot().send_like(user_id=event.user_id, times=9)
        except Exception as exc:
            print(f"自动点赞失败: {exc}")

    @service_action(cmd="重置点赞列表", desc="重置今日已点赞用户列表")
    async def reset_liked_users(self):
        self._liked_users.clear()
        await self.group.send_msg("点赞列表已重置")

    @service_action(
        cmd="自动表情回复",
        aliases={"自动表情", "自动贴表情"},
        desc="切换是否自动给群消息点表情",
        require_admin=True,
        allow_when_disabled=True,
    )
    async def toggle_auto_emoji(self, desired: bool | None = None):
        current = bool(self.auto_emoji_enabled)
        target = desired if isinstance(desired, bool) else not current
        if current == target:
            await self.group.send_msg(
                f"自动表情回复已经是{'开启' if target else '关闭'}状态。"
            )
            return
        self.auto_emoji_enabled = target
        await self.group.send_msg(
            f"自动表情回复已{'开启' if target else '关闭'}。"
        )

    @service_action(
        cmd="自动点赞",
        aliases={"自动点赞开关"},
        desc="切换是否自动给好友点赞",
        require_admin=True,
        allow_when_disabled=True,
    )
    async def toggle_auto_like(self, desired: bool | None = None):
        current = bool(self.auto_like_enabled)
        target = desired if isinstance(desired, bool) else not current
        if current == target:
            await self.group.send_msg(
                f"自动点赞已经是{'开启' if target else '关闭'}状态。"
            )
            return
        self.auto_like_enabled = target
        await self.group.send_msg(
            f"自动点赞已{'开启' if target else '关闭'}。"
        )

    @service_action(cmd="聊天互动服务")
    async def chat_service_menu(self):
        if not self.enabled:
            await self.group.send_msg("❌ 聊天互动服务未开启！")
            return
        routes = {
            "1": self.reset_liked_users,
        }
        flow = {
            "title": "欢迎使用聊天互动服务",
            "subtitle": "这个服务主要处理互动行为与轻量管理。",
            "text": (
                "请选择以下操作：\n"
                "1. 重置点赞列表\n\n"
                "输入【序号】或【指令】"
            ),
            "template": "service_menu",
            "badges": [
                {"text": "回复序号或命令", "tone": "accent"},
                {"text": "互动管理", "tone": "success"},
            ],
            "sections": [
                {
                    "title": "可用操作",
                    "description": "当前服务没有复杂菜单，常用管理操作会直接执行。",
                    "columns": 1,
                    "items": [
                        {
                            "index": "1",
                            "title": "重置点赞列表",
                            "description": "清空今日已点赞用户记录。",
                            "meta": "回复 1 执行",
                            "status": "直达",
                            "status_tone": "accent",
                        }
                    ],
                }
            ],
            "hint": "输入【序号】或【指令】",
            "routes": routes,
        }
        await run_flow(self.group, flow)
