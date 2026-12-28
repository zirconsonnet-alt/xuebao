"""统一的分类、模块、模块内功能三级菜单。"""

import inspect
import re

import nonebot
from nonebot.adapters.onebot.v11 import Message
from nonebot.permission import Permission
from nonebot.rule import Rule

from .feature_catalog import (
    CATEGORIES,
    FEATURES,
    feature_status,
)


SETTINGS_ACTIONS = {
    'ai_service_menu', 'switch_character', 'reset_conversation', 'toggle_voice', 'toggle_bgm',
    'toggle_group_mode', 'toggle_tools', 'toggle_thinking', 'toggle_rate_limit', 'set_rate_limit',
    'add_character', 'remove_character', 'delete_character', 'add_blacklist', 'remove_blacklist', 'print_message_log',
}
MENU_TIMEOUT_SECONDS = 60


def _help_choice(text):
    matched = re.fullmatch(
        r"(\d+)\s*(help|帮助|开启|关闭)",
        text,
        flags=re.IGNORECASE,
    )
    if not matched:
        return None
    action = matched.group(2).lower()
    if action in {"help", "帮助"}:
        action = "help"
    elif action == "开启":
        action = "enable"
    else:
        action = "disable"
    return int(matched.group(1)), action


async def _send_choice_help(
    manager,
    group,
    event,
    *,
    level,
    category,
    feature,
    command,
):
    from .help_navigation import (
        send_category_help_record,
        send_feature_help_record,
    )

    if level == "categories":
        await send_category_help_record(manager, group, event, category)
    elif level == "features":
        await send_feature_help_record(manager, group, event, feature)
    else:
        await send_feature_help_record(
            manager,
            group,
            event,
            feature,
            command=command,
        )


async def _execute_command(
    manager,
    group,
    event,
    matcher,
    cleanup,
    feature,
    command,
):
    from . import menu_navigation as ui
    from .base import _ServiceMenuMatcher
    from .registry import run_service

    status = feature_status(group, feature, manager)
    if not status["dependency_ready"]:
        await group.send_msg("这个功能的依赖未就绪。")
        return
    if not status["enabled"]:
        await group.send_msg("本群尚未开启这个功能，请联系管理员在机器人设置中开启。")
        return

    try:
        runtime_bot = nonebot.get_bot(str(event.self_id))
    except KeyError:
        runtime_bot = None
    if command.permission:
        permission = (
            command.permission
            if isinstance(command.permission, Permission)
            else Permission(command.permission)
        )
        if runtime_bot is None or not await permission(runtime_bot, event):
            await group.send_msg("你没有此操作的权限。")
            return
    if getattr(command, "rule", None):
        rule = (
            command.rule
            if isinstance(command.rule, Rule)
            else Rule(command.rule)
        )
        if runtime_bot is None or not await rule(runtime_bot, event, {}):
            await group.send_msg("当前不满足此操作的使用条件。")
            return

    service = await manager.get_service(
        event.group_id,
        feature.service,
        self_id=event.self_id,
    )
    kwargs = {
        'event': event,
        'matcher': matcher or _ServiceMenuMatcher(service),
    }
    if 'arg' in inspect.signature(
        getattr(service, command.handler_name)
    ).parameters:
        from .command_arguments import allows_empty, followup_argument, inspect_argument, needs_arguments, resolve_member_argument
        argument = Message()
        should_prompt = needs_arguments(service, command) and not allows_empty(command.cmd, event, argument)
        if should_prompt:
            prompt = {
                'template': 'service_tree',
                'title': command.cmd,
                'subtitle': f'功能菜单 / {feature.category} / {feature.title}',
                'text': command.desc or '请输入操作参数。',
                'footer': '发送参数继续 · 退出 结束',
                'card_width': 720,
                'card_min_height': 0,
            }
            if not await ui._send_page(group, prompt, cleanup):
                return
            argument_event = await ui.wait_menu_event(
                event,
                arguments=True,
                command=command.cmd,
            )
            if cleanup is not None and argument_event is not None:
                await cleanup.consume(argument_event, purpose="argument")
            if (
                argument_event is None
                or argument_event.get_message().extract_plain_text().strip()
                in {'退出', '取消'}
            ):
                return
            kwargs['event'] = argument_event
            argument = followup_argument(command.cmd, argument_event)
            if argument is None:
                return
        try:
            argument = resolve_member_argument(command.cmd, argument, kwargs["event"])
        except ValueError as error:
            await group.send_msg(str(error))
            return

        argument_text = argument.extract_plain_text().strip()
        argument_status = inspect_argument(command, argument_text)
        if argument_status == "invalid" or (
            should_prompt and argument_status == "missing" and not allows_empty(command.cmd, kwargs["event"], argument)
        ):
            from .help_navigation import send_feature_help_record

            await send_feature_help_record(
                manager,
                group,
                event,
                feature,
                command=command,
            )
            return
        kwargs['arg'] = argument
    if runtime_bot is not None:
        kwargs['bot'] = runtime_bot
    await run_service(
        group_id=event.group_id,
        service_enum=feature.service,
        action=command.handler_name,
        **kwargs,
    )


async def _run_natural_feature(
    manager,
    group,
    event,
    matcher,
    feature,
    cleanup=None,
):
    if feature.key != 'music':
        await group.send_msg(
            f"🐾 {feature.title}\n试着说：“{feature.example}”"
        )
        return

    from . import menu_navigation as ui

    prompt = {
        'template': 'service_tree',
        'title': '点歌',
        'subtitle': f'功能菜单 / {feature.category} / {feature.title}',
        'text': '请输入歌曲名、歌手或歌曲链接。',
        'footer': '发送内容搜索 · 退出 结束',
        'card_width': 720,
        'card_min_height': 0,
    }
    if not await ui._send_page(group, prompt, cleanup):
        return
    requested = await ui.wait_menu_event(event, arguments=True)
    if requested is None:
        return
    if cleanup is not None:
        await cleanup.consume(requested)
    keyword = requested.get_message().extract_plain_text().strip()
    if not keyword or keyword == '退出':
        return
    service = await manager.get_service(
        event.group_id,
        feature.service,
        self_id=event.self_id,
    )
    await service._ensure_runtime()
    from src.vendors.nonebot_plugin_multincm.data_source.song import SongSearcher
    from src.vendors.nonebot_plugin_multincm.interaction.commands.search import (
        handle_song_or_list,
    )

    await handle_song_or_list(SongSearcher(keyword), matcher=matcher)


async def navigate(
    manager,
    group,
    event,
    matcher,
    initial_service=None,
    cleanup=None,
):
    from . import menu_navigation as ui
    from .help_navigation import (
        HELP_PAGE_SIZE,
        build_help_card,
        feature_commands,
        send_category_help_record,
        send_feature_help_record,
    )

    level = "categories"
    category = None
    feature = None
    page = 0
    notice = ""

    if initial_service in CATEGORIES:
        level, category = "features", initial_service
    elif initial_service is not None:
        matches = [
            item for item in FEATURES
            if item.service == initial_service
        ]
        if len(matches) == 1:
            feature = matches[0]
            category = feature.category
            level = "actions"
        elif matches:
            category = matches[0].category
            level = "features"

    while True:
        if level == "actions" and feature is not None:
            commands = feature_commands(manager, feature)
            if not commands:
                await _run_natural_feature(
                    manager,
                    group,
                    event,
                    matcher,
                    feature,
                    cleanup,
                )
                return
        else:
            commands = []

        card, page, pages, choices = build_help_card(
            manager,
            group,
            page,
            level=level,
            category=category,
            feature=feature,
            root_title="功能菜单",
            notice=notice,
        )
        notice = ""
        if not await ui._send_page(group, card, cleanup):
            return
        titles = [item["title"] for item in card["items"]]
        selected = await ui.wait_menu_event(
            event, titles=titles, pages=(page, pages),
            timeout=MENU_TIMEOUT_SECONDS,
        )
        if selected is None:
            return
        if cleanup is not None:
            await cleanup.consume(selected, purpose="choice")
        choice = ui.menu_choice(selected.get_message().extract_plain_text(), titles)
        if choice == "首页":
            level, category, feature, page = "categories", None, None, 0
            continue

        if choice == '退出':
            return
        if choice in {'0', '返回'}:
            if level == "actions":
                level = "features"
                feature = None
            elif level == "features":
                level = "categories"
                category = None
            else:
                return
            page = 0
            continue
        if choice in {'8', '上一页'} and page:
            page -= 1
            continue
        if (
            choice in {'9', '下一页'}
            and (page + 1) * HELP_PAGE_SIZE < len(choices)
        ):
            page += 1
            continue

        entry_action = _help_choice(choice)
        numeric = (
            int(choice)
            if choice.isascii() and choice.isdigit()
            else entry_action[0] if entry_action is not None else None
        )
        if numeric is None:
            # 非数字消息由 waiter 留给聊天或其他指令处理。
            continue
        index = page * HELP_PAGE_SIZE + numeric - 1
        if numeric < 1 or not 0 <= index < len(choices):
            return
        target = choices[index]

        if entry_action is not None:
            from .feature_hierarchy import (
                HierarchyEntry,
                set_entry_enabled,
            )

            entry = (
                HierarchyEntry(
                    "category",
                    target,
                    target,
                    target,
                )
                if level == "categories"
                else HierarchyEntry(
                    "module",
                    target.key,
                    target.title,
                    target.category,
                    feature=target,
                )
                if level == "features"
                else HierarchyEntry(
                    "function",
                    f"{feature.key}:{target.handler_name}",
                    target.cmd,
                    feature.category,
                    feature=feature,
                    command=target,
                )
            )
            action = entry_action[1]
            if action == "help":
                await _send_choice_help(
                    manager,
                    group,
                    selected,
                    level=level,
                    category=target if level == "categories" else category,
                    feature=target if level == "features" else feature,
                    command=target if level == "actions" else None,
                )
                return
            role = str(
                getattr(getattr(selected, "sender", None), "role", "member")
                or "member"
            )
            from src.services.community_governance import (
                is_effective_community_admin,
            )

            if (
                role not in {"admin", "owner"}
                and not is_effective_community_admin(
                    group,
                    getattr(selected, "user_id", 0),
                )
            ):
                notice = "开启和关闭仅群主或管理员可用。"
                continue
            ok, message = await set_entry_enabled(
                manager,
                group,
                selected,
                entry,
                action == "enable",
            )
            notice = message
            if not ok:
                continue
            continue

        if level == "categories":
            category = target
            level = "features"
            page = 0
            continue
        if level == "features":
            feature = target
            level = "actions"
            page = 0
            continue
        await _execute_command(
            manager,
            group,
            selected,
            matcher,
            cleanup,
            feature,
            target,
        )
        return


__all__ = [
    "MENU_TIMEOUT_SECONDS",
    "SETTINGS_ACTIONS",
    "navigate",
]
