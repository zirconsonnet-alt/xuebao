from dataclasses import dataclass
from datetime import datetime
import asyncio
import random
import re
from typing import Callable

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment

from src.services.base import BaseService, config_property, service_action
from src.support.affinity import (
    AffinityLevel,
    affinity_level,
    apply_affinity_multiplier,
    format_affinity_value,
    normalize_affinity,
)
from src.support.core import Services
from src.support.group import wait_for_scoped
from src.support.timezone import BOT_TIMEZONE

from .personal_center import (
    collect_personal_center_data,
    render_achievement_center,
    render_personal_center,
)


@dataclass(frozen=True)
class SignInResult:
    sign_date: str
    signed_in: bool
    awarded_points: int
    points_balance: int
    base_points: int = 0
    affinity_score: int = 50
    sign_in_percent: int = 100


def sample_sign_in_points() -> int:
    sampled_value = random.gauss(10, 4)
    return max(1, min(50, int(round(sampled_value))))


class SignInUseCase:
    def __init__(self, *, points_sampler: Callable[[], int] | None = None):
        self._points_sampler = points_sampler or sample_sign_in_points

    def execute(
        self,
        *,
        db,
        group_id: int,
        user_id: int,
        now: datetime | None = None,
    ) -> SignInResult:
        local_now = now or datetime.now()
        sign_date = local_now.date().isoformat()
        awarded_points = 0

        reserved = db.reserve_sign_in(user_id=user_id, sign_date=sign_date)
        base_points = 0
        affinity_score = normalize_affinity(
            getattr(db, "get_affinity_score", lambda **kwargs: 50)(
                user_id=user_id,
            )
        )
        level = affinity_level(affinity_score)
        if reserved:
            base_points = max(0, int(self._points_sampler() or 0))
            awarded_points = apply_affinity_multiplier(base_points, affinity_score)
            idem_key = f"sign_in:{group_id}:{user_id}:{sign_date}"
            db.insert_ledger(
                user_id=user_id,
                currency="points",
                delta=awarded_points,
                reason="sign_in",
                ref_type="sign_in",
                ref_id=sign_date,
                idempotency_key=idem_key,
            )

        points_balance = db.get_balance(user_id=user_id, currency="points")
        return SignInResult(
            sign_date=sign_date,
            signed_in=reserved,
            awarded_points=awarded_points,
            points_balance=points_balance,
            base_points=base_points,
            affinity_score=affinity_score,
            sign_in_percent=level.sign_in_percent,
        )


class SignInService(BaseService):
    service_type = Services.SignIn
    default_config = {
        "enabled": True,
    }

    enabled = config_property("enabled")

    @staticmethod
    def _display_name(event):
        sender = getattr(event, "sender", None)
        return str(
            getattr(sender, "card", "")
            or getattr(sender, "nickname", "")
            or event.user_id
        )

    async def _send_personal_center(self, event, *, sign_in_result=None):
        data = await asyncio.to_thread(
            collect_personal_center_data,
            group=self.group,
            user_id=event.user_id,
            display_name=self._display_name(event),
            sign_in_result=sign_in_result,
        )
        image = await asyncio.to_thread(render_personal_center, data)
        await self.group.send_msg(MessageSegment.image(image))
        return data

    async def _send_achievement_center(self, event):
        choices = []
        image = await asyncio.to_thread(
            render_achievement_center, choices=choices,
            user_id=event.user_id,
            display_name=self._display_name(event),
        )
        receipt = await self.group.send_msg(MessageSegment.image(image))
        from .local_interactions import remember_achievements
        remember_achievements(event, choices, receipt)

    async def _personal_center_flow(self, event, *, sign_in=False):
        sign_in_result = None
        while True:
            if sign_in:
                if self.group.db.has_sign_in(
                    user_id=event.user_id,
                    sign_date=datetime.now(BOT_TIMEZONE).date().isoformat(),
                ):
                    sign_in_result = None
                else:
                    sign_in_result = SignInUseCase().execute(
                        db=self.group.db,
                        group_id=self.group.group_id,
                        user_id=event.user_id,
                        now=datetime.now(BOT_TIMEZONE),
                    )
                sign_in = False
            data = await self._send_personal_center(
                event,
                sign_in_result=sign_in_result,
            )
            choice = await wait_for_scoped(
                30,
                self_id=event.self_id,
                group_id=event.group_id,
                user_id=event.user_id,
                choices={"1", "2", "3", "0", "退出", "签到", "帮我签到", "查看农场", "看农场库存", "看成就", "我的成就", "不看了"},
            )
            choice = {"签到": "1", "帮我签到": "1", "查看农场": "2", "看农场库存": "2",
                      "看成就": "3", "我的成就": "3", "不看了": "退出"}.get(choice, choice)
            if not choice or choice in {"0", "退出"}:
                return
            if choice == "1":
                if not data.signed_today:
                    sign_in = True
                continue
            if choice == "2":
                from .registry import service_manager

                farm_service = await service_manager.get_service(
                    event.group_id,
                    Services.Farm,
                    self_id=event.self_id,
                )
                if not farm_service.enabled:
                    await self.group.send_msg("本群农场未开启，管理员可发送「/开启农场」。")
                    return
                await farm_service.my_farm(event)
                return
            if choice == "3":
                await self._send_achievement_center(event)
                return

    @service_action(cmd="签到", desc="打开本群个人中心并完成每日签到")
    async def sign_in(self, event: GroupMessageEvent):
        if not self.enabled:
            await self.group.send_msg("🚫 本群签到服务未开启。可发送“开启签到服务”开启。")
            return
        await self._personal_center_flow(event, sign_in=True)

    @service_action(
        cmd="个人中心",
        aliases={"我的雪豹", "个人资料"},
        desc="打开本群个人中心图片",
        allow_when_disabled=True,
    )
    async def show_personal_center(self, event: GroupMessageEvent):
        await self._personal_center_flow(event)

    @service_action(
        cmd="好感度",
        aliases={"查询好感度"},
        desc="查询本群好感度与签到倍率",
    )
    async def show_affinity(self, event: GroupMessageEvent):
        score = self.group.db.get_affinity_score(user_id=event.user_id)
        await self.group.send_msg(
            f"💗 本群好感度：{format_affinity_value(score)}\n"
            f"当前签到倍率 {affinity_level(score).sign_in_percent}%。每日首次正常交流可增加 1 点。"
        )

    @service_action(
        cmd="设置好感度",
        need_arg=True,
        require_admin=True,
        desc="管理员校准本群成员好感度",
    )
    async def set_affinity(self, event: GroupMessageEvent, arg: Message):
        target_user_id = None
        for segment in arg or []:
            if getattr(segment, "type", "") != "at":
                continue
            try:
                target_user_id = int((getattr(segment, "data", {}) or {}).get("qq"))
            except (TypeError, ValueError):
                target_user_id = None
            if target_user_id is not None:
                break
        numbers = re.findall(r"-?\d+", arg.extract_plain_text())
        if target_user_id is None or len(numbers) != 1 or sum(s.type == "at" for s in arg) != 1:
            await self.group.send_msg(
                "格式：设置好感度 @玩家 0～100"
            )
            return
        score = int(numbers[-1])
        if score < 0 or score > 100:
            await self.group.send_msg("好感度必须在 0～100 之间。")
            return
        normalized = self.group.db.set_affinity_score(
            user_id=target_user_id,
            score=score,
        )
        level: AffinityLevel = affinity_level(normalized)
        await self.group.send_msg(
            f"✅ 已设置 {target_user_id} 的本群好感度为 "
            f"{normalized}/100（{level.name}，签到 {level.sign_in_percent}%）。"
        )

__all__ = ["SignInResult", "SignInUseCase", "SignInService", "sample_sign_in_points"]
