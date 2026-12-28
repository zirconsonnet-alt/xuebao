"""统一功能帮助目录与聊天记录交付。"""

import asyncio
import re
from types import SimpleNamespace

from nonebot.adapters.onebot.v11 import Message

from src.support.core import ToolDefinition, tool_registry
from src.support.group import format_card_fallback_text, render_card_message
from src.support.interaction_cleanup import InteractionCleanup

from .feature_catalog import CATEGORIES, FEATURES, feature_status
from .feature_visuals import category_accent, category_icon, feature_icon


HELP_PAGE_SIZE = 8
_TOPIC_ALIASES = {
    "狼人杀": "werewolf",
    "雪豹杀": "werewolf",
    "卧底": "who_is_spy",
    "谁是卧底": "who_is_spy",
    "24": "math_game",
    "bingo": "logic_bingo",
    "汉字wordle": "wordle_handle",
    "猜成语": "wordle_handle",
    "英语wordle": "wordle_en",
    "猜单词": "wordle_en",
    "点歌": "music",
    "抽牌": "tarot",
    "塔罗": "tarot",
    "农场": "farm",
    "签到": "sign_in",
}
_INTERNAL_ACTIONS = {
    "enable_service",
    "disable_service",
    "service_entry",
}
_HELP_QUESTION_SUFFIXES = ("使用说明", "怎么用", "使用方法", "用法", "帮助")


def _normalize_topic(value):
    text = str(value or "").strip().lower()
    text = re.sub(r"^[/／]+", "", text)
    text = re.sub(r"(帮助|怎么用|使用方法|用法|使用说明)$", "", text)
    return re.sub(r"[\s，,。.!！?？:：;；_\-]+", "", text)


def _help_choice(value):
    matched = re.fullmatch(
        r"(\d+)\s*help",
        str(value or "").strip(),
        flags=re.IGNORECASE,
    )
    return int(matched.group(1)) if matched else None


def resolve_feature(topic):
    normalized = _normalize_topic(topic)
    if not normalized:
        return None
    alias_key = _TOPIC_ALIASES.get(normalized)
    for feature in FEATURES:
        candidates = {
            _normalize_topic(feature.key),
            _normalize_topic(feature.title),
            _normalize_topic(feature.service.chinese_name),
        }
        if normalized in candidates or feature.key == alias_key:
            return feature
    return None


def explicit_help_topic(value):
    text = str(value or "").strip()
    if not text or text.startswith(("/", "／")):
        return ""
    for suffix in _HELP_QUESTION_SUFFIXES:
        if not text.endswith(suffix):
            continue
        topic = text[:-len(suffix)].strip()
        if resolve_feature(topic) is not None:
            return topic
    return ""


def feature_commands(manager, feature):
    from .feature_navigation import SETTINGS_ACTIONS

    commands = list(manager.get_service_commands(feature.service))
    siblings = [item for item in FEATURES if item.service == feature.service]
    sibling_actions = {
        action
        for item in siblings
        for action in item.actions
    }
    if len(siblings) == 1:
        selected = commands
    elif feature.actions:
        selected = [item for item in commands if item.handler_name in feature.actions]
    else:
        selected = [
            item
            for item in commands
            if item.handler_name not in sibling_actions
        ]
    return [
        item
        for item in selected
        if item.handler_name not in SETTINGS_ACTIONS
        and item.handler_name not in _INTERNAL_ACTIONS
    ]


_feature_commands = feature_commands


def resolve_command(manager, topic, *, feature=None):
    normalized = _normalize_topic(topic)
    if not normalized:
        return None
    features = [feature] if feature is not None else list(FEATURES)
    matches = []
    for item in features:
        for command in feature_commands(manager, item):
            candidates = {
                _normalize_topic(command.cmd),
                _normalize_topic(command.handler_name),
            }
            if normalized in candidates:
                matches.append((item, command))
    return matches[0] if len(matches) == 1 else None


def build_category_help_record(manager, group, category, *, self_id):
    from .feature_hierarchy import (
        category_description,
        feature_description,
    )

    features = [item for item in FEATURES if item.category == category]
    purpose, positioning = category_description(category)
    lines = [
        f"【{category}】",
        f"用途：{purpose}",
        f"定位：{positioning}",
        "包含模块：",
    ]
    for item in features:
        status = feature_status(group, item, manager)["label"]
        summary, item_positioning = feature_description(item)
        lines.append(
            f"· {item.title}（{status}）\n"
            f"  {summary} {item_positioning}"
        )
    lines.append("发送“序号help”可查看对应模块或功能的详细用法。")
    return [
        {
            "type": "node",
            "data": {
                "name": f"雪豹 · {category}",
                "uin": str(self_id),
                "content": "\n".join(lines),
            },
        }
    ]


async def send_category_help_record(manager, group, event, category):
    nodes = build_category_help_record(
        manager,
        group,
        category,
        self_id=getattr(event, "self_id", getattr(group, "self_id", 0)),
    )
    await _send_help_nodes(group, nodes)
    return True


def _command_usage_lines(manager, feature):
    from .command_arguments import example_for_command

    lines = []
    for item in feature_commands(manager, feature):
        template = f"/{item.cmd}"
        if getattr(item, "need_arg", False):
            template += " <参数>"
        description = f"：{item.desc}" if item.desc else ""
        example = example_for_command(item, feature)
        lines.append(
            f"· {template}{description}\n"
            f"  例：{example}"
        )
    return lines


def build_help_record(manager, group, feature, *, self_id, command=None):
    from .feature_hierarchy import feature_description
    from .command_arguments import example_for_command

    status = feature_status(group, feature, manager)
    purpose, positioning = feature_description(feature)
    command_lines = _command_usage_lines(manager, feature)
    if command is not None:
        usage = f"/{command.cmd}"
        if command.need_arg:
            usage += " <参数>"
        example = example_for_command(command, feature)
        title = f"{feature.title} / {command.cmd}"
        nodes = [
            {
                "type": "node",
                "data": {
                    "name": f"雪豹 · {command.cmd}",
                    "uin": str(self_id),
                    "content": (
                        f"【{title}】\n"
                        f"分类：{feature.category}\n"
                        f"状态：{status['label']}\n"
                        f"定位：{positioning}\n"
                        f"操作说明：{command.desc or '按下方模板发送即可。'}"
                    ),
                },
            },
            {
                "type": "node",
                "data": {
                    "name": f"雪豹 · {command.cmd}",
                    "uin": str(self_id),
                    "content": (
                        f"使用模板\n发送：{usage}\n\n"
                        f"使用示例\n{example}"
                    ),
                },
            },
            {
                "type": "node",
                "data": {
                    "name": f"雪豹 · {feature.title}",
                    "uin": str(self_id),
                    "content": (
                        f"{feature.title}全部指令\n"
                        + "\n".join(command_lines)
                    ),
                },
            },
        ]
        return nodes

    nodes = [
        {
            "type": "node",
            "data": {
                "name": f"雪豹 · {feature.title}",
                "uin": str(self_id),
                "content": (
                    f"【{feature.title}】\n"
                    f"分类：{feature.category}\n"
                    f"状态：{status['label']}\n"
                    f"用途：{purpose}\n"
                    f"定位：{positioning}\n"
                    f"模块示例：{feature.example}"
                ),
            },
        }
    ]
    commands = _feature_commands(manager, feature)
    if commands:
        lines = ["全部指令"] + command_lines
        nodes.append(
            {
                "type": "node",
                "data": {
                    "name": f"雪豹 · {feature.title}",
                    "uin": str(self_id),
                    "content": "\n".join(lines),
                },
            }
        )
    return nodes


async def send_feature_help_record(
    manager,
    group,
    event,
    feature,
    *,
    command=None,
):
    nodes = build_help_record(
        manager,
        group,
        feature,
        self_id=getattr(event, "self_id", getattr(group, "self_id", 0)),
        command=command,
    )
    await _send_help_nodes(group, nodes)
    return True


async def _send_help_nodes(group, nodes):
    try:
        await group.send_forward_msg(nodes)
    except Exception:
        await group.send_msg(
            "\n\n".join(str(node["data"]["content"]) for node in nodes)
        )


def build_help_card(
    manager,
    group,
    page=0,
    notice="",
    *,
    level="categories",
    category=None,
    feature=None,
    root_title="功能帮助",
):
    if level == "categories":
        from .feature_hierarchy import HierarchyEntry, entry_status

        choices = list(CATEGORIES)
        entries = [
            {
                "title": item,
                "description": f"{sum(1 for feature_item in FEATURES if feature_item.category == item)} 个功能",
                "icon": category_icon(item),
                "accent": category_accent(item),
                "status": entry_status(
                    group,
                    manager,
                    HierarchyEntry(
                        "category",
                        item,
                        item,
                        item,
                    ),
                ),
            }
            for item in choices
        ]
        title = root_title
        subtitle = "雪豹功能目录 / 选择分类"
        back_label = "0 退出"
    elif level == "features":
        choices = [item for item in FEATURES if item.category == category]
        entries = [
            {
                "title": item.title,
                "description": f"例如：{item.example}",
                "status": feature_status(group, item, manager)["label"],
                "icon": feature_icon(item.key),
                "accent": category_accent(item.category),
            }
            for item in choices
        ]
        title = str(category)
        subtitle = f"功能帮助 / {category}"
        back_label = "0 返回"
    elif level == "actions" and feature is not None:
        from .feature_hierarchy import HierarchyEntry, entry_status

        choices = _feature_commands(manager, feature)
        entries = [
            {
                "title": item.cmd,
                "description": item.desc or f"发送 /{item.cmd}",
                "status": (
                    "需参数"
                    if getattr(item, "need_arg", False)
                    else (
                        "受限"
                        if getattr(item, "permission", None)
                        else "可直接使用"
                    )
                ),
                "icon": feature_icon(feature.key),
                "accent": category_accent(feature.category),
            }
            for item in choices
        ]
        for entry, command in zip(entries, choices):
            entry["status"] = entry_status(
                group,
                manager,
                HierarchyEntry(
                    "function",
                    f"{feature.key}:{command.handler_name}",
                    command.cmd,
                    feature.category,
                    feature=feature,
                    command=command,
                ),
            )
        title = feature.title
        subtitle = f"功能帮助 / {feature.category} / {feature.title}"
        back_label = "0 返回"
    else:
        raise ValueError(f"无效帮助层级: {level}")

    pages = max(1, (len(entries) + HELP_PAGE_SIZE - 1) // HELP_PAGE_SIZE)
    page = max(0, min(int(page), pages - 1))
    page_entries = entries[
        page * HELP_PAGE_SIZE:(page + 1) * HELP_PAGE_SIZE
    ]
    items = [
        dict(item, index=str(index))
        for index, item in enumerate(page_entries, 1)
    ]
    footer = (
        f"输入序号选择 · 序号help查看用法 · "
        f"序号开启/关闭仅管理员 · {back_label}"
    )
    if page:
        footer += " · 8 上一页"
    if page + 1 < pages:
        footer += " · 9 下一页"
    return {
        "template": "service_tree",
        "title": title,
        "subtitle": subtitle,
        "text": notice,
        "items": items,
        "footer": footer,
        "stats": [{"label": "页码", "value": f"{page + 1}/{pages}"}],
        "show_descriptions": True,
        "card_width": 860,
        "card_min_height": 0,
    }, page, pages, choices


async def _send_help_card(group, card, cleanup):
    try:
        message = await render_card_message(card)
    except Exception:
        receipt = await group.send_msg(format_card_fallback_text(card))
    else:
        receipt = await group.send_msg(message)
    if cleanup is not None:
        cleanup.track(receipt)
    ready = getattr(cleanup, "ready", None)
    if ready is not None and not ready.done():
        ready.set_result(True)


async def open_feature_help(
    manager,
    event,
    matcher,
    topic="",
    *,
    detach=False,
    _ready=None,
):
    if detach:
        ready = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(
            open_feature_help(
                manager,
                event,
                matcher,
                topic,
                _ready=ready,
            )
        )

        def finished(result):
            if not result.cancelled() and result.exception() is not None:
                print(f"[功能帮助] 会话结束异常: {result.exception()}")

        task.add_done_callback(finished)
        return await ready

    from . import menu_navigation as ui

    task = ui.claim_menu_session(
        self_id=event.self_id,
        group_id=event.group_id,
        user_id=event.user_id,
    )
    group = manager.get_group(event.group_id, self_id=event.self_id)
    ui.summon_menu_window(group, event)
    cleanup = InteractionCleanup(group, event)
    cleanup.ready = _ready
    notice = ""
    try:
        await cleanup.consume(event)
        level = "categories"
        category = None
        feature = resolve_feature(topic)
        if feature is None and str(topic or "").strip():
            command_target = resolve_command(manager, topic)
            if command_target is not None:
                target_feature, command = command_target
                await send_feature_help_record(
                    manager,
                    group,
                    event,
                    target_feature,
                    command=command,
                )
                if _ready is not None and not _ready.done():
                    _ready.set_result(True)
                return True
        if feature is not None:
            category = feature.category
            level = "actions"
        if str(topic or "").strip():
            if feature is None:
                notice = "没有找到对应功能，请从分类重新选择。"

        page = 0
        while True:
            if level == "actions" and feature is not None:
                commands = _feature_commands(manager, feature)
                if not commands:
                    await send_feature_help_record(
                        manager,
                        group,
                        event,
                        feature,
                    )
                    return True
            card, page, pages, choices = build_help_card(
                manager,
                group,
                page,
                notice,
                level=level,
                category=category,
                feature=feature,
            )
            await _send_help_card(group, card, cleanup)
            notice = ""
            titles = [item["title"] for item in card["items"]]
            selected = await ui.wait_menu_event(event, titles=titles, pages=(page, pages))
            if selected is None:
                return False
            await cleanup.consume(selected, purpose="choice")
            choice = ui.menu_choice(selected.get_message().extract_plain_text(), titles)
            if choice == "首页":
                level, category, feature, page = "categories", None, None, 0
                continue
            if choice == "退出":
                return False
            if choice in {"0", "返回"}:
                if level == "actions":
                    level = "features"
                    feature = None
                elif level == "features":
                    level = "categories"
                    category = None
                else:
                    return False
                page = 0
                continue
            if choice in {"8", "上一页"} and page:
                page -= 1
                continue
            if choice in {"9", "下一页"} and page + 1 < pages:
                page += 1
                continue
            help_index = _help_choice(choice)
            numeric = (
                int(choice)
                if choice.isascii() and choice.isdigit()
                else help_index
            )
            if numeric is None:
                continue
            local_index = numeric - 1
            if numeric < 1 or not 0 <= local_index < HELP_PAGE_SIZE:
                return False
            global_index = page * HELP_PAGE_SIZE + local_index
            if global_index >= len(choices):
                return False
            selected_item = choices[global_index]
            if help_index is not None:
                if level == "categories":
                    await send_category_help_record(
                        manager,
                        group,
                        selected,
                        selected_item,
                    )
                elif level == "features":
                    await send_feature_help_record(
                        manager,
                        group,
                        selected,
                        selected_item,
                    )
                else:
                    await send_feature_help_record(
                        manager,
                        group,
                        selected,
                        feature,
                        command=selected_item,
                    )
                return True
            if level == "categories":
                category = selected_item
                level = "features"
                page = 0
                continue
            if level == "features":
                feature = selected_item
                level = "actions"
                page = 0
                continue
            await send_feature_help_record(
                manager,
                group,
                selected,
                feature,
                command=selected_item,
            )
            return True
    finally:
        if _ready is not None and not _ready.done():
            _ready.set_result(False)
        try:
            await cleanup.finish()
        finally:
            ui.release_menu_session(
                self_id=event.self_id,
                group_id=event.group_id,
                user_id=event.user_id,
                task=task,
            )


_registered = False


def register_feature_help_tool():
    global _registered
    if _registered:
        return

    async def execute(arguments, context):
        from .registry import service_manager

        manager = context.get("service_manager") or service_manager
        origin = context.get("event")
        if origin is None:
            origin = SimpleNamespace(
                self_id=context.get("self_id", 0),
                group_id=context.get("group_id", 0),
                user_id=context.get("user_id", 0),
                message_id=context.get("message_id", 0),
                sender=SimpleNamespace(
                    role=context.get("member_role", "member"),
                ),
                get_message=lambda: Message(context.get("message", "")),
            )
        if not getattr(origin, "group_id", 0):
            return {
                "success": False,
                "message": "请在群里打开功能帮助。",
            }
        values = dict(arguments or {})
        topic = str(values.get("feature") or "").strip()
        operation = str(values.get("operation") or "").strip()
        from .feature_hierarchy import resolve_entry, send_entry_help

        entry = resolve_entry(operation or topic, manager)
        if entry is not None:
            group = manager.get_group(
                origin.group_id,
                self_id=origin.self_id,
            )
            from .menu_navigation import summon_menu_window

            summon_menu_window(group, origin)
            sent = await send_entry_help(
                manager,
                group,
                origin,
                entry,
            )
            return {
                "success": bool(sent),
                "message": f"{entry.title}使用帮助已发送。" if sent else f"{entry.title}使用帮助暂时没能发送。",
                "delivered": bool(sent),
                "terminal": bool(sent),
            }
        from .menu_navigation import open_service_navigation

        sent = await open_service_navigation(
            manager,
            origin,
            context.get("matcher"),
            detach=True,
        )
        return {
            "success": bool(sent),
            "message": "功能菜单已发送。" if sent else "功能菜单暂时无法打开。",
            "delivered": bool(sent),
            "terminal": bool(sent),
        }

    tool_registry.register(
        ToolDefinition(
            name="show_feature_help",
            description=(
                "用户询问任意功能怎么使用、有哪些示例或入口时调用。"
                "指定分类、模块或具体指令名时直接发送对应帮助；"
                "未指定时打开与管理、使用相同的三级功能菜单。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "feature": {
                        "type": "string",
                        "description": "功能名，例如塔罗牌、雪豹杀、谁是卧底、农场；不确定时留空。",
                    },
                    "operation": {
                        "type": "string",
                        "description": "具体指令名或操作名，例如塔罗占卜、播种、我的农场；未知时留空。",
                    },
                },
                "required": [],
            },
            handler=execute,
            category="help",
            triggers=["功能帮助", "怎么用", "使用示例"],
        )
    )
    _registered = True


__all__ = [
    "HELP_PAGE_SIZE",
    "build_category_help_record",
    "build_help_card",
    "build_help_record",
    "explicit_help_topic",
    "feature_commands",
    "open_feature_help",
    "register_feature_help_tool",
    "resolve_command",
    "resolve_feature",
    "send_category_help_record",
    "send_feature_help_record",
]
