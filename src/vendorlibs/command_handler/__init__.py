from abc import abstractmethod
from typing import Callable, Tuple, List, Union
from nonebot.internal.matcher import Matcher
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message


MENU_EXIT_COMMANDS = {'0', '退出', '结束', '取消', '关闭', '推出'}


class CommandHandler:
    def __init__(self, matcher: Matcher, event: GroupMessageEvent, arg: Union[Message, str]):
        self.matcher = matcher
        self.event = event
        self.msg = arg.extract_plain_text().strip() if isinstance(arg, Message) else arg
        self.commands: List[Tuple[str, Callable]] = self.get_commands()
        self.command_map = {}
        self._init_command_map()

    @property
    @abstractmethod
    def name(self) -> str:
        pass

    @property
    @abstractmethod
    def background(self) -> str:
        pass

    @abstractmethod
    def get_commands(self) -> List[Tuple[str, Callable]]:
        pass

    def _init_command_map(self):
        for idx, (cmd, handler) in enumerate(self.commands, start=1):
            self.command_map[str(idx)] = handler
            self.command_map[cmd] = handler

    async def execute(self):
        if not self.msg:
            from src.services.registry import service_manager
            from src.services.menu_navigation import wait_menu_event, menu_choice
            from src.support.interaction_cleanup import InteractionCleanup
            group = service_manager.get_group(self.event.group_id, self_id=self.event.self_id)
            self._menu_cleanup = InteractionCleanup(group, self.event)
            try:
                await self._menu_cleanup.consume(self.event)
                if not await self._show_welcome_card():
                    return
                titles = [cmd for cmd, _ in self.commands]
                selected = await wait_menu_event(self.event, titles=titles)
                if selected is None: return
                self.msg = menu_choice(selected.get_message().extract_plain_text(), titles)
                if self.msg in self.command_map or self.msg in MENU_EXIT_COMMANDS:
                    await self._menu_cleanup.consume(selected, purpose="choice")
                if self.msg in MENU_EXIT_COMMANDS: return
            finally:
                await self._menu_cleanup.finish()
        if self.msg in self.command_map:
            await self.command_map[self.msg]()
        else:
            await self.matcher.finish("无效操作，请回复菜单序号或操作名称；回复0退出菜单")

    async def _show_welcome_card(self):
        from src.services.registry import service_manager
        from src.services.menu_navigation import build_page, _send_page
        group = service_manager.get_group(self.event.group_id, self_id=self.event.self_id)
        card, _ = build_page(self.name, [self.name], [{'title': cmd} for cmd, _ in self.commands], root_title='功能菜单')
        from src.vendorlibs.cardmaker.resources import resolve_card_resource
        card['image'] = resolve_card_resource(self.background)
        card['require_background'] = True
        card['footer'] = '输入序号或操作名称 · 0 / 退出 结束'
        return await _send_page(group, card, getattr(self, '_menu_cleanup', None))


__all__ = ["CommandHandler", "MENU_EXIT_COMMANDS"]
