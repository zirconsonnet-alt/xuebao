"""复用群服务分类与显示模式的管理员设置导航。"""

from . import SERVICE_CLASS_IMPORTS
from .menu_navigation import (
    PAGE_SIZE, _is_menu_admin, _send_page, build_page, get_categories,
    get_output_mode_entries, set_output_mode, wait_menu_event,
)


async def _edit_option(group, origin, service, option, path, cleanup=None):
    lines = [f"当前值：{service.format_config_option_value(option)}"]
    if option.description:
        lines.append(option.description)
    if option.type == "int":
        limits = []
        if option.min_value is not None:
            limits.append(f"最小 {option.min_value}")
        if option.max_value is not None:
            limits.append(f"最大 {option.max_value}")
        lines.append("请输入整数" + (f"（{'，'.join(limits)}）" if limits else ""))
    elif option.type == "time":
        lines.append("请输入 HH:MM，例如 22:00")
    elif option.type == "select":
        for index, choice in enumerate(option.choices or [], 1):
            lines.append(f"{index}. {choice.get('label') or choice.get('value')}")
        lines.append("请输入序号、标签或实际值")
    else:
        lines.append(option.placeholder or "请输入新的配置值")
    card = {
        "template": "service_tree", "title": option.title,
        "subtitle": " / ".join(["群设置", *path, option.title]),
        "text": "\n".join(lines), "footer": "发送新值保存 · 返回 取消编辑 · 退出 结束",
        "card_width": 720, "card_min_height": 0,
    }
    if not await _send_page(group, card, cleanup):
        return None
    selected = await wait_menu_event(origin, arguments=True)
    if selected is None:
        return None
    if cleanup is not None:
        await cleanup.consume(selected)
    raw = selected.get_message().extract_plain_text().strip()
    if raw == "退出":
        return None
    if not _is_menu_admin(selected):
        return "仅群主或管理员可修改设置。"
    if raw == "返回":
        return ""
    valid, value, error = service.parse_config_option_input(option, raw)
    if not valid:
        return error
    try:
        service.apply_config_option_value(option.key, value)
    except Exception as exc:
        print(f"[服务设置] 配置项更新失败: {exc}")
        return "配置项更新失败，请稍后重试。"
    notice = f"{option.title}已更新为：{service.format_config_option_value(option)}"
    if cleanup is not None:
        cleanup.save_result((service.service_type, option.key), f"{service.service_type.chinese_name} · {notice}")
    return notice


async def navigate_settings(manager, group, origin, initial_service=None, *, cleanup=None):
    if not _is_menu_admin(origin):
        await group.send_msg("仅群主或管理员可使用设置。")
        return
    categories = get_categories(list(SERVICE_CLASS_IMPORTS))
    category = next((i for i, (_, types) in enumerate(categories) if initial_service in types), None)
    service_type = initial_service
    section = None
    config_group = None
    display_settings = False
    page, notice = 0, ""
    while True:
        service, commands, options, groups = None, [], [], []
        if display_settings:
            title, path, entries = "菜单显示", ["菜单显示"], get_output_mode_entries(group)
        elif service_type is None and category is None:
            title, path = "群设置", []
            entries = [{"title": title} for title, _ in categories]
            entries.append({"title": "菜单显示"})
        elif service_type is None:
            title, types = categories[category]
            path, entries = [title], []
            for stype in types:
                cls = manager._service_classes.get(stype)
                data = group.db.get_service_config(stype.value) or {}
                enabled = data.get("enabled", getattr(cls, "default_config", {}).get("enabled", False))
                entries.append({"title": stype.chinese_name.removesuffix("服务"), "status": "依赖未就绪" if cls is None else ("开启" if enabled else "关闭")})
        else:
            title = service_type.chinese_name.removesuffix("服务")
            path = [categories[category][0], title]
            entries = []
            if service_type not in manager._service_classes:
                notice = "服务依赖未就绪，暂不能调整设置。"
            else:
                service = await manager.get_service(origin.group_id, service_type, self_id=origin.self_id)
                commands = [item for item in manager.get_service_commands(service_type) if item.handler_name not in {"enable_service", "disable_service"}]
                options = service.get_config_options()
                if section == "features":
                    path.append("子功能开关")
                    entries = [{"title": item.cmd, "description": item.desc, "status": "开启" if service.is_feature_enabled(item.handler_name, default=True) else "关闭"} for item in commands]
                elif section == "config":
                    groups = list(dict.fromkeys(option.group or "基础设置" for option in options))
                    path.append("配置项")
                    if config_group is None:
                        entries = [{"title": name} for name in groups]
                    else:
                        path.append(config_group)
                        options = [option for option in options if (option.group or "基础设置") == config_group]
                        entries = [{"title": option.title, "description": option.description, "status": service.format_config_option_value(option)} for option in options]
                else:
                    entries = [
                        {"title": "服务总开关", "status": "开启" if service.enabled else "关闭"},
                        {"title": "子功能开关", "status": f"{len(commands)} 项"},
                        {"title": "配置项", "status": f"{len(options)} 项"},
                    ]
                if section and not service.enabled:
                    notice = (notice + "\n" if notice else "") + "总开关关闭中，子功能与配置保留，开启服务后生效。"
                if section and not entries:
                    notice = (notice + "\n" if notice else "") + "当前没有可配置项。"
        card, page = build_page(title, path, entries, page, notice, root_title="群设置")
        if not await _send_page(group, card, cleanup):
            return
        notice = ""
        selected = await wait_menu_event(origin)
        if selected is None:
            return
        if cleanup is not None:
            await cleanup.consume(selected)
        choice = selected.get_message().extract_plain_text().strip()
        if not _is_menu_admin(selected):
            return
        if choice == "退出" or (choice == "0" and category is None and service_type is None and not display_settings):
            return
        if choice in {"0", "返回"}:
            if display_settings:
                display_settings = False
            elif config_group is not None:
                config_group = None
            elif section is not None:
                section = None
            elif service_type is not None:
                service_type = None
            else:
                category = None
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
        if display_settings:
            notice = set_output_mode(group, selected, index)
            if cleanup is not None:
                cleanup.save_result("menu_display", "菜单显示：" + ("文字" if index == 0 else "图片"))
        elif service_type is None:
            if category is None:
                if index == len(categories):
                    display_settings = True
                else:
                    category = index
            else:
                service_type = categories[category][1][index]
            page = 0
        elif section == "features":
            command = commands[index]
            enabled = not service.is_feature_enabled(command.handler_name, default=True)
            service.set_feature_enabled(command.handler_name, enabled)
            notice = f"{command.cmd}已{'开启' if enabled else '关闭'}。"
            if cleanup is not None:
                cleanup.save_result((service_type, command.handler_name), f"{service_type.chinese_name} · {notice}")
        elif section == "config":
            if config_group is None:
                config_group = groups[index]
                page = 0
            else:
                option = options[index]
                if option.type == "bool":
                    try:
                        service.apply_config_option_value(option.key, not bool(service.get_config_option_value(option)))
                        notice = f"{option.title}已更新为：{service.format_config_option_value(option)}"
                        if cleanup is not None:
                            cleanup.save_result((service_type, option.key), f"{service_type.chinese_name} · {notice}")
                    except Exception as exc:
                        print(f"[服务设置] 配置项更新失败: {exc}")
                        notice = "配置项更新失败，请稍后重试。"
                else:
                    notice = await _edit_option(group, origin, service, option, path, cleanup)
                    if notice is None:
                        return
        elif index == 0:
            enabled = not bool(service.enabled)
            requires_admin = service.enable_requires_bot_admin if enabled else service.disable_requires_bot_admin
            try:
                changed = await service.toggle_service(enabled, check_admin=requires_admin, notify=False)
                notice = f"服务已{'开启' if enabled else '关闭'}。" if changed else "未能切换，请确认机器人拥有所需权限。"
                if changed and cleanup is not None:
                    cleanup.save_result((service_type, "enabled"), f"{service_type.chinese_name} · {notice}")
            except Exception as exc:
                print(f"[服务设置] 总开关更新失败: {exc}")
                notice = "服务开关更新失败，请稍后重试。"
        else:
            section = "features" if index == 1 else "config"
            page = 0
