import asyncio

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment
from nonebot.params import CommandArg

from src.support.core import Services
from src.support.achievements import (
    achievement_by_title,
    has_achievement,
)
from src.support.reputation import (
    adapt_group_title,
    strip_reputation_badge,
)

from .base import (
    BaseService,
    check_enabled,
    config_property,
    service_action,
    service_message,
)
from .personal_center import render_achievement_center

class TitleService(BaseService):
    service_type = Services.Title
    enable_requires_bot_admin = True
    default_config = {
        "enabled": False,
        "auto_title_enabled": True,
        "auto_title_level": 20,
        "default_title": "默认头衔",
    }
    enabled = config_property("enabled")
    auto_title_enabled = config_property("auto_title_enabled")
    auto_title_level = config_property("auto_title_level")
    default_title = config_property("default_title")

    async def _bot_is_owner(self) -> bool:
        member_info = await self.group.get_group_member_info(self.group.self_id)
        return member_info.get("role") == "owner"

    def _reputation_for_user(self, user_id: int) -> int:
        try:
            return int(
                self.group.db.get_balance(
                    user_id=int(user_id),
                    currency="honor",
                )
            )
        except Exception:
            return 0

    @check_enabled
    @service_action(cmd="设置头衔", need_arg=True)
    async def set_title(self, event: GroupMessageEvent, arg: Message = CommandArg()):
        member_info = await self.group.get_group_member_info(self.group.self_id)
        if member_info["role"] != "owner":
            await self.group.send_msg("❌ 头衔功能仅能在雪豹为群主的群使用。")
            return
        title = strip_reputation_badge(arg.extract_plain_text())
        if not title:
            await self.group.send_msg("❌ 头衔不能为空")
            return
        achievement = achievement_by_title(title)
        if achievement is not None:
            if member_info.get("role") != "owner":
                await self.group.send_msg("❌ 雪豹成就头衔仅能在雪豹为群主的群佩戴。")
                return
            if not has_achievement(event.user_id, achievement.achievement_id):
                await self.group.send_msg(
                    f"❌ 尚未获得成就「{achievement.name}」，不能通过自定义头衔佩戴。"
                )
                return
        reputation = self._reputation_for_user(event.user_id)
        adapted_title, truncated = adapt_group_title(title, reputation)
        user_id = event.user_id
        await self.group.set_special_title(user_id, adapted_title)
        suffix = "\n头衔过长，已按群头衔长度限制截断。" if truncated else ""
        await self.group.send_msg(
            MessageSegment.at(user_id)
            + f" ✅ 头衔已设置为「{adapted_title}」{suffix}"
        )

    @service_action(
        cmd="雪豹成就",
        aliases={"狼人杀成就", "雪豹杀成就", "成就中心"},
        desc="查看雪豹 bot 全局成就",
        allow_when_disabled=True,
    )
    async def show_achievements(self, event: GroupMessageEvent):
        sender = getattr(event, "sender", None)
        display_name = str(
            getattr(sender, "card", "")
            or getattr(sender, "nickname", "")
            or ""
        )
        choices = []
        image = await asyncio.to_thread(
            render_achievement_center, choices=choices,
            user_id=event.user_id,
            display_name=display_name or str(event.user_id),
        )
        receipt = await self.group.send_msg(MessageSegment.image(image))
        from .local_interactions import remember_achievements
        remember_achievements(event, choices, receipt)

    @check_enabled
    @service_action(cmd="佩戴成就", need_arg=True, desc="佩戴已解锁的雪豹成就头衔")
    async def equip_achievement(
        self,
        event: GroupMessageEvent,
        arg: Message = CommandArg(),
    ):
        if not await self._bot_is_owner():
            await self.group.send_msg("❌ 雪豹成就头衔仅能在雪豹为群主的群佩戴。")
            return
        title = strip_reputation_badge(arg.extract_plain_text())
        achievement = achievement_by_title(title)
        if achievement is None:
            await self.group.send_msg("❌ 没有这个雪豹成就。")
            return
        if not has_achievement(event.user_id, achievement.achievement_id):
            await self.group.send_msg(f"❌ 尚未获得成就「{achievement.name}」。")
            return
        reputation = self._reputation_for_user(event.user_id)
        adapted_title, _truncated = adapt_group_title(
            achievement.title,
            reputation,
        )
        await self.group.set_special_title(event.user_id, adapted_title)
        await self.group.send_msg(
            MessageSegment.at(event.user_id)
            + f" 🏆 已佩戴成就头衔「{adapted_title}」"
        )

    @check_enabled
    @service_action(cmd="卸下成就", desc="卸下当前佩戴的雪豹成就头衔")
    async def unequip_achievement(self, event: GroupMessageEvent):
        if not await self._bot_is_owner():
            await self.group.send_msg("❌ 雪豹成就头衔仅能在雪豹为群主的群管理。")
            return
        member_info = await self.group.get_group_member_info(event.user_id)
        current_title = str(member_info.get("title") or "").strip()
        if achievement_by_title(strip_reputation_badge(current_title)) is None:
            await self.group.send_msg("❌ 当前头衔不是雪豹成就。")
            return
        await self.group.set_special_title(event.user_id, "")
        await self.group.send_msg(
            MessageSegment.at(event.user_id) + " ✅ 已卸下成就头衔"
        )

    @check_enabled
    @service_action(cmd="设置头衔等级门槛", need_arg=True)
    async def set_auto_title_level(self, arg: Message = CommandArg()):
        if not await self._bot_is_owner():
            await self.group.send_msg("❌ 头衔功能仅能在雪豹为群主的群使用。")
            return
        try:
            level = int(arg.extract_plain_text().strip())
            self.auto_title_level = level
            await self.group.send_msg(f"✅ 自动授予头衔等级门槛已设置为 {level} 级")
        except ValueError:
            await self.group.send_msg("❌ 等级必须是整数！")

    @service_message(desc="自动等级检测授予头衔", priority=5, block=False)
    async def check_title(self, event: GroupMessageEvent):
        if not await self._bot_is_owner():
            return
        if not self.enabled or not self.auto_title_enabled:
            member_info = await self.group.get_group_member_info(event.user_id)
            current_title = str(member_info.get("title") or "").strip()
            if current_title:
                reputation = self._reputation_for_user(event.user_id)
                adapted, _ = adapt_group_title(current_title, reputation)
                if adapted != current_title:
                    await self.group.set_special_title(
                        event.user_id,
                        adapted,
                    )
            return
        await self._auto_grant_title(event)

    async def _auto_grant_title(self, event: GroupMessageEvent):
        member_info = await self.group.get_group_member_info(event.user_id)
        current_title = str(member_info.get("title") or "").strip()
        reputation = self._reputation_for_user(event.user_id)
        if current_title:
            adapted, _ = adapt_group_title(current_title, reputation)
            if adapted != current_title:
                await self.group.set_special_title(
                    event.user_id,
                    adapted,
                )
            return
        if int(member_info.get("level", 0)) < self.auto_title_level:
            return
        adapted_title, _ = adapt_group_title(
            self.default_title,
            reputation,
        )
        await self.group.set_special_title(event.user_id, adapted_title)
        await self.group.send_msg(
            MessageSegment.at(event.user_id)
            + f" 🎉 等级达到 {self.auto_title_level} 级，已授予专属头衔！\n使用“/设置头衔 新头衔”可修改"
        )

__all__ = ["TitleService"]
