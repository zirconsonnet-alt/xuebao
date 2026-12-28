"""仅撤回显式登记的会话中间消息，不收集业务结果。"""

import re

from nonebot.adapters.onebot.v11 import GroupMessageEvent


class InteractionCleanup:
    def __init__(self, group, origin, *, bot=None):
        self.group = group
        self.origin = origin
        self.bot = bot
        self.pending = []
        self.results = {}

    def track(self, receipt):
        if receipt is None:
            return
        if hasattr(receipt, "msg_ids"):
            for item in receipt.msg_ids:
                self.track(item)
            return
        raw = receipt.get("message_id") if isinstance(receipt, dict) else getattr(receipt, "message_id", receipt)
        try:
            message_id = int(raw)
        except (TypeError, ValueError):
            return
        if message_id and message_id not in self.pending:
            self.pending.append(message_id)

    def matches(self, event):
        return event is not None and all(
            getattr(event, key, None) == getattr(self.origin, key, None)
            for key in ("self_id", "group_id", "user_id")
        )

    async def _delete(self, message_id):
        try:
            if self.bot is not None:
                await self.bot.delete_msg(message_id=message_id)
            else:
                await self.group.delete_msg(message_id)
        except Exception as exc:
            print(f"[交互清理] 撤回失败，保留消息 {message_id}: {exc}")

    async def clear(self):
        pending, self.pending = self.pending, []
        for message_id in pending:
            await self._delete(message_id)

    def is_control(self, event, purpose):
        if getattr(event, "reply", None):
            return False
        message = getattr(event, "original_message", None) or event.get_message()
        if any(segment.type != "text" for segment in message):
            return False
        text = message.extract_plain_text().strip()
        if purpose == "entry":
            return bool(re.fullmatch(r"[/／]?(?:游戏|菜单|群服务|功能菜单|设置|群设置|机器人设置|帮助|help|24点|雪豹杀|狼人杀|海龟汤|个人中心|我的活动|点歌|农场|群管理|谁是卧底)", text, re.I))
        if purpose == "choice" and re.fullmatch(r"(?:扣)?\d+(?:\s*(?:help|帮助|开启|关闭))?", text, re.I):
            return True
        return purpose in {"choice", "control"} and text in {
            "退出", "返回", "上一页", "下一页", "取消", "确认", "确定", "结束", "跳过",
        }

    async def consume(self, event, *, purpose="entry"):
        if not self.matches(event):
            return
        if not self.is_control(event, purpose):
            await self.clear()
            return
        # 只在拿到本人角色后才尝试撤回群友消息；权限变化或平台限制只记日志。
        try:
            if self.bot is not None:
                member = await self.bot.get_group_member_info(group_id=self.origin.group_id, user_id=self.origin.self_id, no_cache=True)
            else:
                member = await self.group.get_group_member_info(self.origin.self_id)
            if member.get("role") in {"owner", "admin"}:
                self.track(getattr(event, "message_id", None))
        except Exception as exc:
            print(f"[交互清理] 无法确认机器人管理权限，仅清理自己的消息: {exc}")
        await self.clear()

    async def wait_event(self, *, timeout=120, accept=None):
        from nonebot_plugin_waiter import waiter

        @waiter(waits=["message"], keep_session=True, block=True)
        async def receive(event: GroupMessageEvent):
            if self.matches(event) and (accept is None or accept(event)):
                return event

        event = await receive.wait(timeout=timeout, default=None)
        return event

    def save_result(self, key, message):
        self.results[key] = message

    async def finish(self):
        try:
            if self.results:
                await self.group.send_msg("⚙️ 设置已保存\n" + "\n".join(self.results.values()))
        finally:
            await self.clear()
