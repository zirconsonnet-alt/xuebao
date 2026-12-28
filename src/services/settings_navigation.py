"""复用群服务分类与显示模式的管理员设置导航。"""

from .menu_navigation import (
    _is_menu_admin, _send_page, wait_menu_event,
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
    from src.support.authorization import confirm
    from .operations import admin
    if not await confirm(group, selected, "修改群设置", f"{option.title} → {value}") or not await admin(group, selected):
        return "未修改。"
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
    from .settings_feature_navigation import navigate

    return await navigate(manager, group, origin, initial_service, cleanup)
