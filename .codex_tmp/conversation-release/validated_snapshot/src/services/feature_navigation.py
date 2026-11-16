"""统一目录驱动的功能使用导航。"""

import inspect

import nonebot
from nonebot.adapters.onebot.v11 import Message

from .feature_catalog import FEATURES, CATEGORIES, COMMON_FEATURES, feature_enabled, feature_status, feature_for_action


SETTINGS_ACTIONS = {
    'ai_service_menu', 'switch_character', 'reset_conversation', 'toggle_voice', 'toggle_bgm',
    'toggle_group_mode', 'toggle_tools', 'toggle_thinking', 'toggle_rate_limit', 'set_rate_limit',
    'add_character', 'remove_character', 'delete_character', 'add_blacklist', 'remove_blacklist', 'print_message_log',
}


async def navigate(manager, group, event, matcher, initial_service=None, cleanup=None):
    from . import menu_navigation as ui
    from .registry import run_service

    category, feature, more, page, notice = None, None, False, 0, ''
    if initial_service is not None:
        matches = [item for item in FEATURES if item.service == initial_service]
        if len(matches) == 1:
            feature = matches[0]
        elif matches:
            category, more = matches[0].category, True
    while True:
        commands, service = [], None
        if feature is not None:
            path = [feature.category, feature.title]
            status = feature_status(group, feature, manager)
            if not status['dependency_ready'] or not status['enabled']:
                notice = '这个功能的依赖未就绪。' if not status['dependency_ready'] else '本群尚未开启这个功能。'
                entries = []
            else:
                service = await manager.get_service(event.group_id, feature.service, self_id=event.self_id)
                commands = [item for item in service._get_visible_service_menu_commands(event=event)
                            if feature_for_action(feature.service, item.handler_name) == feature and item.handler_name not in SETTINGS_ACTIONS]
                filtered = []
                for command in commands:
                    meta = getattr(getattr(service, command.handler_name), '__service_action__', {})
                    role = getattr(getattr(event, 'sender', None), 'role', 'member')
                    if meta.get('require_owner') and role != 'owner' or meta.get('require_admin') and role not in {'admin', 'owner'}:
                        continue
                    filtered.append(command)
                commands = filtered
                if len(commands) == 1 and '打开' in commands[0].desc and '菜单' in commands[0].desc and not commands[0].permission and not getattr(commands[0], 'rule', None):
                    from .base import _ServiceMenuMatcher
                    await run_service(group_id=event.group_id, service_enum=feature.service, action=commands[0].handler_name,
                                      event=event, matcher=matcher or _ServiceMenuMatcher(service), arg=Message())
                    return
                entries = [{'title': item.cmd, 'description': item.desc} for item in commands]
                if not commands:
                    if feature.key == 'music':
                        prompt = dict(template='service_tree', title='点歌', subtitle='功能菜单 / 点歌', text='请输入歌曲名、歌手或歌曲链接。', footer='发送内容搜索 · 退出 结束', card_width=720, card_min_height=0)
                        if not await ui._send_page(group, prompt, cleanup): return
                        requested = await ui.wait_menu_event(event, arguments=True)
                        if requested is None: return
                        if cleanup is not None: await cleanup.consume(requested)
                        keyword = requested.get_message().extract_plain_text().strip()
                        if not keyword or keyword == '退出': return
                        await service._ensure_runtime()
                        from src.vendors.nonebot_plugin_multincm.data_source.song import SongSearcher
                        from src.vendors.nonebot_plugin_multincm.interaction.commands.search import handle_song_or_list
                        await handle_song_or_list(SongSearcher(keyword), matcher=matcher)
                        return
                    await group.send_msg(f'🐾 {feature.title}\n试着说：“{feature.example}”')
                    return
            title = feature.title
        elif category is not None:
            title, path = category, [category]
            choices = [item for item in FEATURES if item.category == category and feature_enabled(group, item, manager)]
            entries = [{'title': item.title, 'description': f'“{item.example}”', 'status': feature_status(group, item, manager)['label']} for item in choices]
            if not entries:
                notice = '这个分类当前没有开启的功能。'
        elif more:
            title, path = '更多功能', ['更多功能']
            choices = [category for category in CATEGORIES if any(item.category == category and feature_enabled(group, item, manager) for item in FEATURES)]
            entries = [{'title': title} for title in choices]
        else:
            title, path = '功能菜单', []
            choices = [next(item for item in FEATURES if item.key == key) for key in COMMON_FEATURES]
            choices = [item for item in choices if feature_enabled(group, item, manager)]
            entries = [{'title': item.title, 'description': f'“{item.example}”', 'status': feature_status(group, item, manager)['label']} for item in choices]
            entries.append({'title': '更多功能'})
        card, page = ui.build_page(title, path, entries, page, notice, root_title='功能菜单')
        card['show_descriptions'] = True
        if not await ui._send_page(group, card, cleanup):
            return
        notice = ''
        selected = await ui.wait_menu_event(event)
        if selected is None:
            return
        if cleanup is not None:
            await cleanup.consume(selected)
        choice = selected.get_message().extract_plain_text().strip()
        if choice == '退出' or choice == '0' and feature is None and category is None and not more:
            return
        if choice in {'0', '返回'}:
            if feature is not None: feature = None
            elif category is not None: category = None
            else: more = False
            page = 0
            continue
        if choice in {'8', '上一页'} and page:
            page -= 1
            continue
        if choice in {'9', '下一页'} and (page + 1) * ui.PAGE_SIZE < len(entries):
            page += 1
            continue
        index = page * ui.PAGE_SIZE + int(choice) - 1 if choice.isascii() and choice.isdigit() and 1 <= int(choice) <= ui.PAGE_SIZE else -1
        if not 0 <= index < len(entries):
            notice = '请输入菜单中的有效序号。'
            continue
        if feature is None:
            if category is not None: feature = choices[index]
            elif more: category = choices[index]
            elif index == len(choices): more = True
            else: feature = choices[index]
            page = 0
            continue
        command = commands[index]
        try:
            runtime_bot = nonebot.get_bot(str(event.self_id))
        except KeyError:
            runtime_bot = None
        if command.permission:
            from nonebot.permission import Permission
            permission = command.permission if isinstance(command.permission, Permission) else Permission(command.permission)
            if runtime_bot is None or not await permission(runtime_bot, selected):
                notice = '你没有此操作的权限。'
                continue
        if getattr(command, 'rule', None):
            from nonebot.rule import Rule
            rule = command.rule if isinstance(command.rule, Rule) else Rule(command.rule)
            if runtime_bot is None or not await rule(runtime_bot, selected, {}):
                notice = '当前不满足此操作的使用条件。'
                continue
        from .base import _ServiceMenuMatcher
        kwargs = {'event': selected, 'matcher': matcher or _ServiceMenuMatcher(service)}
        if 'arg' in inspect.signature(getattr(service, command.handler_name)).parameters:
            argument = Message()
            if service._should_prompt_for_arg(command):
                prompt = dict(template='service_tree', title=command.cmd, subtitle=' / '.join(['功能菜单', *path]), text=command.desc or '请输入操作参数。', footer='发送参数继续 · 退出 结束', card_width=720, card_min_height=0)
                if not await ui._send_page(group, prompt, cleanup): return
                argument_event = await ui.wait_menu_event(event, arguments=True)
                if cleanup is not None and argument_event is not None:
                    await cleanup.consume(argument_event)
                if argument_event is None or argument_event.get_message().extract_plain_text().strip() == '退出': return
                kwargs['event'] = argument_event
                argument = argument_event.get_message()
            kwargs['arg'] = argument
        if runtime_bot is not None: kwargs['bot'] = runtime_bot
        await run_service(group_id=event.group_id, service_enum=feature.service, action=command.handler_name, **kwargs)
        return
