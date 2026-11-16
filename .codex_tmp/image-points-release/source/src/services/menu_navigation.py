"""支持文字与图片的群服务分类导航。"""

import asyncio
import inspect

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

from src.support.core import Services
from src.support.group import render_card_message
from src.support.interaction_cleanup import InteractionCleanup


SERVICE_CATEGORIES = (
    ("音乐创作", (Services.Multincm, Services.Composition, Services.Audio2Midi, Services.Suno)),
    ("聊天图像", (Services.AI, Services.Vision, Services.Emojimix, Services.Meme)),
    ("游戏娱乐", (Services.Chat, Services.Tarot, Services.Werewolf, Services.MathGame, Services.TurtleSoup, Services.Whateat)),
    ("群聊记录", (Services.Info, Services.SignIn, Services.Wordcloud, Services.Dialectlist)),
    ("实用订阅", (Services.Schedule, Services.Reminder, Services.Bison, Services.Resolver)),
    ("群管理与活动", (Services.File, Services.Request, Services.Vote, Services.Title, Services.Activity)),
)
PAGE_SIZE = 7
_sessions = {}
_MODE_STATE = (Services.AI.value, "menu_navigation", "output_mode")
_TEXT_ICONS = {
    "群服务": "🐾", "群设置": "⚙️", "音乐创作": "🎵", "聊天图像": "💬",
    "游戏娱乐": "🎲", "群聊记录": "📊", "实用订阅": "🧰", "群管理与活动": "🛠️",
    "服务总开关": "🔌", "子功能开关": "🧩", "配置项": "⚙️", "菜单显示": "🖼️",
    "文字": "📝", "图片": "🖼️",
}
_TEXT_STATUSES = {
    "开启": "✅ 开启", "已开启": "✅ 已开启", "关闭": "⏸️ 关闭", "未开启": "⏸️ 未开启",
    "依赖未就绪": "⚠️ 依赖未就绪", "管理": "🔒 管理", "当前": "✔️ 当前",
}


def get_menu_output_mode(group):
    mode = group.db.get_service_state_entry(*_MODE_STATE)
    return mode if mode in ("text", "image") else "text"


def _is_menu_admin(event):
    return getattr(getattr(event, "sender", None), "role", None) in {"admin", "owner"}


def get_output_mode_entries(group):
    mode = get_menu_output_mode(group)
    return [
        {"title": "文字", "status": "当前" if mode == "text" else ""},
        {"title": "图片", "status": "当前" if mode == "image" else ""},
    ]


def set_output_mode(group, event, index):
    if not _is_menu_admin(event):
        return "仅群主或管理员可修改菜单显示。"
    mode = ("text", "image")[index]
    group.db.upsert_service_state_entry(*_MODE_STATE, mode)
    return "已切换为" + ("文字。" if mode == "text" else "图片。")


def format_menu_text(card):
    heading = card.get("subtitle") or card.get("title") or "群服务"
    pages = [str(item["value"]) for item in card.get("stats", []) if item.get("label") == "页码"]
    if pages:
        heading += f"（{pages[0]}）"
    icon = "📍" if card.get("subtitle") else _TEXT_ICONS.get(card.get("title"), "📋")
    lines = [f"{icon} {heading}"]
    if card.get("text"):
        lines.append(str(card["text"]))
    for item in card.get("items", []):
        item_icon = _TEXT_ICONS.get(item["title"], "")
        label = f"{item_icon} {item['title']}" if item_icon else item["title"]
        line = f"{item['index']}. {label}"
        if item.get("status"):
            line += " [" + _TEXT_STATUSES.get(item["status"], item["status"]) + "]"
        # 首页仅列分类；进入具体服务后再显示操作说明。
        if card.get("subtitle") and item.get("description"):
            line += "：" + " ".join(str(item["description"]).split())
        lines.append(line)
    if card.get("footer"):
        footer = str(card["footer"])
        for before, after in (("0 返回", "↩️ 0 返回"), ("0 退出", "🚪 0 退出"), ("8 上一页", "◀️ 8 上一页"), ("9 下一页", "▶️ 9 下一页"), ("退出 结束", "🚪 退出 结束")):
            footer = footer.replace(before, after)
        lines.extend(["", footer])
    return "\n".join(lines)


def get_categories(service_types):
    available = set(service_types)
    categories = [(title, tuple(stype for stype in types if stype in available)) for title, types in SERVICE_CATEGORIES]
    categorized = {stype for _, types in categories for stype in types}
    extra = tuple(stype for stype in service_types if stype not in categorized)
    if extra:
        categories.append(("其他功能", extra))
    return [(title, types) for title, types in categories if types]


def build_page(title, path, entries, page=0, notice="", *, root_title="群服务"):
    pages = max(1, (len(entries) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    items = [dict(item, index=str(index)) for index, item in enumerate(entries[page * PAGE_SIZE:(page + 1) * PAGE_SIZE], 1)]
    controls = ["0 返回" if path else "0 退出"]
    if page:
        controls.append("8 上一页")
    if page + 1 < pages:
        controls.append("9 下一页")
    controls.append("退出 结束")
    return {
        "template": "service_tree", "title": title,
        "subtitle": " / ".join([root_title, *path]) if path else "",
        "items": items, "text": notice,
        "footer": "输入序号选择 · " + " · ".join(controls),
        "stats": [{"label": "页码", "value": f"{page + 1}/{pages}"}] if pages > 1 else [],
        "card_width": 720, "card_min_height": 0,
    }, page


async def wait_menu_event(origin, *, arguments=False):
    from nonebot_plugin_waiter import waiter

    @waiter(waits=["message"], keep_session=True, block=True)
    async def receive(event: GroupMessageEvent):
        if (event.self_id, event.group_id, event.user_id) != (origin.self_id, origin.group_id, origin.user_id):
            return None
        text = event.get_message().extract_plain_text().strip()
        if text.startswith(("/", "／")):
            return None
        if arguments or text.isdigit() or text in {"退出", "返回", "上一页", "下一页"}:
            return event
        return None

    return await receive.wait(timeout=120, default=None)


async def _send_page(group, card, cleanup=None):
    if get_menu_output_mode(group) == "text":
        receipt = await group.send_msg(format_menu_text(card))
        if cleanup is not None:
            cleanup.track(receipt)
        return True
    try:
        image = await render_card_message(card)
    except Exception as exc:
        print(f"[服务导航] 图片渲染失败: {exc}")
        await group.send_msg("菜单图片生成失败，请稍后重试。")
        return False
    receipt = await group.send_msg(image)
    if cleanup is not None:
        cleanup.track(receipt)
    return True


async def _navigate(manager, group, event, matcher, initial_service=None, cleanup=None):
    from src.services import SERVICE_CLASS_IMPORTS
    from src.services.registry import run_service

    categories = get_categories(list(SERVICE_CLASS_IMPORTS))
    category_index = None
    service_type = initial_service
    if service_type:
        category_index = next((i for i, (_, types) in enumerate(categories) if service_type in types), None)
    page = 0
    notice = ""
    while True:
        service = None
        commands = []
        if service_type is not None:
            title = service_type.chinese_name.removesuffix("服务")
            category_title = categories[category_index][0] if category_index is not None else "其他功能"
            path = [category_title, title]
            if service_type not in manager._service_classes:
                entries = []
                notice = "服务依赖未就绪，暂时无法使用。"
            else:
                service = await manager.get_service(event.group_id, service_type, self_id=event.self_id)
                if not service.enabled:
                    entries = []
                    notice = "本群尚未开启此服务，请联系管理员。"
                else:
                    commands = service._get_visible_service_menu_commands(event=event)
                    entries = []
                    for command in commands:
                        method = getattr(service, command.handler_name)
                        meta = getattr(method, "__service_action__", {})
                        admin = meta.get("require_admin") or meta.get("require_owner") or command.permission
                        role = getattr(getattr(event, "sender", None), "role", "member")
                        restricted = (meta.get("require_owner") and role != "owner") or (meta.get("require_admin") and role not in {"owner", "admin"})
                        if restricted:
                            continue
                        entries.append({"title": command.cmd, "description": command.desc, "status": "管理" if admin else "", "command": command})
                    commands = [item["command"] for item in entries]
                    if not entries:
                        notice = "当前没有可用操作。"
        elif category_index is not None:
            title, types = categories[category_index]
            path = [title]
            entries = []
            for stype in types:
                data = group.db.get_service_config(stype.value) or {}
                cls = manager._service_classes.get(stype)
                enabled = data.get("enabled", getattr(cls, "default_config", {}).get("enabled", False))
                status = "依赖未就绪" if cls is None else ("已开启" if enabled else "未开启")
                entries.append({"title": stype.chinese_name.removesuffix("服务"), "status": status})
        else:
            title, path = "群服务", []
            entries = [{"title": name, "description": "、".join(stype.chinese_name.removesuffix("服务") for stype in types)} for name, types in categories]

        card, page = build_page(title, path, entries, page, notice)
        if not await _send_page(group, card, cleanup):
            return
        notice = ""
        selected_event = await wait_menu_event(event)
        if selected_event is None:
            return
        if cleanup is not None:
            await cleanup.consume(selected_event)
        choice = selected_event.get_message().extract_plain_text().strip()
        if choice == "退出" or (choice == "0" and category_index is None and service_type is None):
            return
        if choice in {"0", "返回"}:
            if service_type is not None:
                service_type = None
            else:
                category_index = None
            page = 0
            continue
        if choice in {"8", "上一页"} and page:
            page -= 1
            continue
        if choice in {"9", "下一页"} and (page + 1) * PAGE_SIZE < len(entries):
            page += 1
            continue
        index = page * PAGE_SIZE + int(choice) - 1 if choice.isascii() and choice.isdigit() and 1 <= int(choice) <= PAGE_SIZE else -1
        if not 0 <= index < len(entries):
            notice = "请输入菜单中的有效序号。"
            continue
        if service_type is None:
            if category_index is None:
                category_index = index
            else:
                service_type = categories[category_index][1][index]
            page = 0
            continue

        command = commands[index]
        import nonebot
        try:
            runtime_bot = nonebot.get_bot(str(event.self_id))
        except KeyError:
            runtime_bot = None
        if command.permission:
            from nonebot.permission import Permission

            permission = command.permission if isinstance(command.permission, Permission) else Permission(command.permission)
            if runtime_bot is None or not await permission(runtime_bot, selected_event):
                notice = "你没有此操作的权限。"
                continue
        if getattr(command, "rule", None):
            from nonebot.rule import Rule

            rule = command.rule if isinstance(command.rule, Rule) else Rule(command.rule)
            if runtime_bot is None or not await rule(runtime_bot, selected_event, {}):
                notice = "当前不满足此操作的使用条件。"
                continue
        kwargs = {"event": selected_event, "matcher": matcher}
        if "arg" in inspect.signature(getattr(service, command.handler_name)).parameters:
            argument = Message()
            if service._should_prompt_for_arg(command):
                prompt = {"template": "service_tree", "title": command.cmd, "subtitle": " / ".join(["群服务", *path]), "text": command.desc or "请输入操作参数。", "footer": "发送参数继续 · 退出 结束", "card_width": 720, "card_min_height": 0}
                if not await _send_page(group, prompt, cleanup):
                    return
                argument_event = await wait_menu_event(event, arguments=True)
                if cleanup is not None and argument_event is not None:
                    await cleanup.consume(argument_event)
                if argument_event is None or argument_event.get_message().extract_plain_text().strip() == "退出":
                    return
                selected_event = argument_event
                kwargs["event"] = selected_event
                argument = selected_event.get_message()
            kwargs["arg"] = argument
        if runtime_bot is not None:
            kwargs["bot"] = runtime_bot
        await run_service(group_id=event.group_id, service_enum=service_type, action=command.handler_name, **kwargs)
        return


async def open_service_navigation(manager, event, matcher, initial_service=None, *, settings=False):
    key = (event.self_id, event.group_id, event.user_id)
    task = asyncio.current_task()
    previous = _sessions.get(key)
    if previous is not None and previous is not task:
        previous.cancel()
    _sessions[key] = task
    cleanup = None
    try:
        group = manager.get_group(event.group_id, self_id=event.self_id)
        cleanup = InteractionCleanup(group, event)
        await cleanup.consume(event)
        if settings:
            from .settings_navigation import navigate_settings

            await navigate_settings(manager, group, event, initial_service, cleanup=cleanup)
        else:
            await _navigate(manager, group, event, matcher, initial_service, cleanup=cleanup)
    finally:
        try:
            if cleanup is not None:
                await cleanup.finish()
        finally:
            if _sessions.get(key) is task:
                _sessions.pop(key, None)
