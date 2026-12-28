"""管理员只通过参与方式、功能管理、更多设置操作。"""

from src.support.core import Services
from .feature_catalog import FEATURES, CATEGORIES, feature_enabled, feature_status, set_feature_enabled
from ._ai.common import CHARACTER_SWITCHING_ENABLED


def _more_sections():
    sections = [
        ("voice", "语音"),
        ("rate", "限频"),
        ("display", "菜单显示"),
        ("options", "其他配置"),
        ("usage", "用量记录"),
    ]
    if CHARACTER_SWITCHING_ENABLED:
        sections.insert(0, ("characters", "人格"))
    return tuple(sections)


def _apply_character_switch(assistant, name):
    if not CHARACTER_SWITCHING_ENABLED:
        return False
    character = getattr(assistant, "character_dict", {}).get(name)
    if character is None:
        return False
    previous = getattr(getattr(assistant, "character", None), "name", None)
    assistant.set_character(character, previous)
    assistant._config["current_character"] = name
    assistant._save_config()
    return True


async def navigate(manager, group, origin, initial_service=None, cleanup=None):
    from . import menu_navigation as ui, settings_navigation as editor

    if not ui._is_menu_admin(origin):
        await group.send_msg('仅群主或管理员可使用机器人设置。')
        return
    section, category, selected_service = None, None, initial_service
    if initial_service is not None:
        section = 'options'
    page, notice = 0, ''
    while True:
        ai = None
        if section in {'participation', 'characters', 'voice', 'rate'}:
            ai = await manager.get_service(origin.group_id, Services.AI, self_id=origin.self_id)
        if section is None:
            title, path = '机器人设置', []
            entries = [{'title': name} for name in ('参与方式', '功能管理', '更多设置')]
        elif section == 'participation':
            title, path = '参与方式', ['参与方式']
            entries = [{'title': name, 'status': '当前' if ai.participation_mode == mode else ''} for name, mode in (('安静', 'quiet'), ('自然', 'natural'))]
        elif section == 'features':
            title, path = '功能管理', ['功能管理']
            if category is None:
                entries = [{'title': name} for name in CATEGORIES]
            else:
                path.append(category)
                choices = [feature for feature in FEATURES if feature.category == category]
                entries = [{'title': item.title, 'status': feature_status(group, item, manager)['label']} for item in choices]
        elif section == 'more':
            title, path = '更多设置', ['更多设置']
            entries = [{'title': name} for _, name in _more_sections()]
        elif section == 'characters':
            title, path = '人格', ['更多设置', '人格']
            assistant = ai.get_ai_assistant(origin)
            characters = assistant.get_character_names()
            entries = [{'title': name, 'status': '当前' if assistant.character.name == name else ''} for name in characters]
        elif section in {'voice', 'rate'}:
            title = '语音' if section == 'voice' else '限频'
            path = ['更多设置', title]
            keys = {'voice_enable', 'music_enable'} if section == 'voice' else {'rate_limit_enable', 'rate_limit_per_hour'}
            options = [item for item in ai.get_config_options() if item.key in keys]
            entries = [{'title': item.title, 'status': ai.format_config_option_value(item)} for item in options]
        elif section == 'display':
            title, path, entries = '菜单显示', ['更多设置', '菜单显示'], ui.get_output_mode_entries(group)
        else:
            title, path = '其他配置', ['更多设置', '其他配置']
            if selected_service is None:
                choices = []
                for feature in FEATURES:
                    if feature.service not in [item.service for item in choices] and feature.service in manager._service_classes:
                        choices.append(feature)
                entries = [{'title': item.title} for item in choices]
            else:
                feature = next(item for item in FEATURES if item.service == selected_service)
                path.append(feature.title)
                if selected_service not in manager._service_classes:
                    options, entries, notice = [], [], '依赖未就绪，暂时无法调整。'
                else:
                    service = await manager.get_service(origin.group_id, selected_service, self_id=origin.self_id)
                    hidden = {'participation_mode', 'voice_enable', 'music_enable', 'group_mode', 'rate_limit_enable', 'rate_limit_per_hour', 'random_reply_enabled', 'keyword_reply_enabled'} if selected_service == Services.AI else set()
                    options = [item for item in service.get_config_options() if item.key not in hidden]
                    entries = [{'title': item.title, 'status': service.format_config_option_value(item)} for item in options]
                    if not entries: notice = '当前没有其他配置项。'
        card, page = ui.build_page(title, path, entries, page, notice, root_title='机器人设置')
        if not await ui._send_page(group, card, cleanup): return
        notice = ''
        titles = [item["title"] for item in card["items"]]
        selected = await editor.wait_menu_event(origin, titles=titles, pages=(page, (len(entries)+6)//7))
        if selected is None: return
        if cleanup is not None: await cleanup.consume(selected, purpose="choice")
        if not ui._is_menu_admin(selected): return
        text = ui.menu_choice(selected.get_message().extract_plain_text(), titles)
        if text == '首页':
            section, category, selected_service, page = None, None, None, 0
            continue
        if text == '退出' or text == '0' and section is None: return
        if text in {'0', '返回'}:
            if section == 'features' and category is not None: category = None
            elif section == 'options' and selected_service is not None: selected_service = None
            elif section in {'characters', 'voice', 'rate', 'display', 'options'}: section = 'more'
            else: section = None
            page = 0
            continue
        if text in {'8', '上一页'} and page:
            page -= 1; continue
        if text in {'9', '下一页'} and (page + 1) * ui.PAGE_SIZE < len(entries):
            page += 1; continue
        index = page * ui.PAGE_SIZE + int(text) - 1 if text.isascii() and text.isdigit() and 1 <= int(text) <= ui.PAGE_SIZE else -1
        if not 0 <= index < len(entries):
            notice = '请输入菜单中的有效序号。'; continue
        async def authorize(change):
            from src.support.authorization import confirm
            from .operations import admin
            return (await confirm(group, selected, "群设置", change)
                    and await admin(group, selected))
        if section is None:
            section = ('participation', 'features', 'more')[index]
        elif section == 'participation':
            if not await authorize("参与方式 → " + entries[index]["title"]):
                continue
            ai.participation_mode = ('quiet', 'natural')[index]
            notice = '参与方式：' + ('安静' if index == 0 else '自然')
            if cleanup is not None: cleanup.save_result('participation', notice)
        elif section == 'features':
            if category is None:
                category = CATEGORIES[index]
            else:
                feature = choices[index]
                from .feature_hierarchy import set_entry_enabled, HierarchyEntry
                entry = HierarchyEntry("module", feature.key, feature.title, feature.category, feature=feature)
                changed, notice = await set_entry_enabled(manager, group, selected, entry, not feature_enabled(group, feature, manager))
                if changed and cleanup is not None: cleanup.save_result(('feature', feature.key), notice)
        elif section == 'more':
            more_sections = _more_sections()
            selected_section = more_sections[index][0]
            if selected_section == 'usage':
                from ._ai.conversation_state import get_conversation_state
                state = get_conversation_state(group, origin.self_id)
                lines = [f'📊 今日模型用量（{state.day()}）']
                for flow, label in (('normal', '明确召唤'), ('window', '窗口接话'), ('interject', '自由插话')):
                    value = group.db.get_service_state_entry('ai', 'model_usage', f'{origin.self_id}:{state.day()}:{flow}') or {}
                    lines.append(f'{label}：请求 {value.get("requests", 0)} 次，输入 {value.get("prompt_tokens", 0)} / 输出 {value.get("completion_tokens", 0)} token，发送成功 {value.get("sent", 0)} 次')
                    if value.get('missing_usage'): lines.append(f'其中 {value["missing_usage"]} 次请求未返回 token 用量，未计入 token 合计。')
                await group.send_msg('\n'.join(lines))
                return
            section = selected_section
        elif section == 'display':
            if not await authorize("菜单显示 → " + entries[index]["title"]):
                continue
            notice = ui.set_output_mode(group, selected, index)
            if cleanup is not None: cleanup.save_result('menu_display', notice)
        elif section == 'characters':
            if not CHARACTER_SWITCHING_ENABLED:
                notice = '人格切换已锁定。'
                continue
            from ._ai.conversation_state import get_conversation_state
            if not await authorize("人格 → " + characters[index]):
                continue
            state = get_conversation_state(group, origin.self_id)
            async with state.lock:
                name = characters[index]
                switched = _apply_character_switch(assistant, name)
            if not switched:
                notice = '人格切换已锁定。'
                continue
            notice = f'人格已切换为：{name}'
            if cleanup is not None: cleanup.save_result('character', notice)
        elif section == 'options' and selected_service is None:
            selected_service = choices[index].service
        else:
            service = ai if section in {'voice', 'rate'} else service
            option = options[index]
            if option.type == 'bool':
                try:
                    target = not bool(service.get_config_option_value(option))
                    if not await authorize(f"{option.title} → {'开启' if target else '关闭'}"):
                        continue
                    service.apply_config_option_value(option.key, target)
                    notice = f'{option.title}已更新为：{service.format_config_option_value(option)}'
                    if cleanup is not None: cleanup.save_result((service.service_type, option.key), notice)
                except Exception as exc:
                    print(f'[机器人设置] 保存失败: {exc}')
                    notice = '保存失败，请稍后再试。'
            else:
                notice = await editor._edit_option(group, origin, service, option, path, cleanup)
                if notice is None: return
        page = 0
