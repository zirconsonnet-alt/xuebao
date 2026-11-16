"""支持文字与图片的群服务分类导航。"""

import asyncio
from pathlib import Path

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

from src.support.core import Services
from src.support.group import render_card_message
from src.support.interaction_cleanup import InteractionCleanup


PAGE_SIZE = 7
_sessions = {}
_MODE_STATE = (Services.AI.value, "menu_navigation", "output_mode")
_TEXT_ICONS = {
    "群服务": "🐾", "群设置": "⚙️", "音乐创作": "🎵", "聊天图像": "💬",
    "游戏娱乐": "🎲", "群聊记录": "📊", "实用订阅": "🧰", "群管理与活动": "🛠️",
    "服务总开关": "🔌", "子功能开关": "🧩", "配置项": "⚙️", "菜单显示": "🖼️",
    "文字": "📝", "图片": "🖼️",
    '功能菜单': '🐾', '机器人设置': '⚙️', '参与方式': '💬', '功能管理': '🧩',
    '更多设置': '⚙️', '更多功能': '🧰', '人格': '🐆', '语音': '🎙️', '限频': '⏱️',
    '安静': '🤫', '自然': '🍃', '其他配置': '🔧', '点歌': '🎵', '表情合成': '🧩', '塔罗牌': '🔮',
    '海龟汤': '🐢', '雪豹杀': '🐺', '24点': '🧮',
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
        if (card.get("subtitle") or card.get('show_descriptions')) and item.get("description"):
            line += "：" + " ".join(str(item["description"]).split())
        lines.append(line)
    if card.get("footer"):
        footer = str(card["footer"])
        for before, after in (("0 返回", "↩️ 0 返回"), ("0 退出", "🚪 0 退出"), ("8 上一页", "◀️ 8 上一页"), ("9 下一页", "▶️ 9 下一页"), ("退出 结束", "🚪 退出 结束")):
            footer = footer.replace(before, after)
        lines.extend(["", footer])
    return "\n".join(lines)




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
    missing_background = card.get('require_background') and not Path(card.get('image') or '').is_file()
    if get_menu_output_mode(group) == "text" or missing_background:
        receipt = await group.send_msg(format_menu_text(card))
        if cleanup is not None:
            cleanup.track(receipt)
            ready = getattr(cleanup, 'ready', None)
            if ready is not None and not ready.done():
                ready.set_result(True)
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
        ready = getattr(cleanup, 'ready', None)
        if ready is not None and not ready.done():
            ready.set_result(True)
    return True


async def _navigate(manager, group, event, matcher, initial_service=None, cleanup=None):
    from .feature_navigation import navigate

    return await navigate(manager, group, event, matcher, initial_service, cleanup)


async def open_service_navigation(manager, event, matcher, initial_service=None, *, settings=False, detach=False, _ready=None):
    if detach:
        ready = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(open_service_navigation(manager, event, matcher, initial_service, settings=settings, _ready=ready))
        def finished(task):
            if not task.cancelled() and task.exception() is not None:
                print(f'[服务导航] 会话结束异常: {task.exception()}')
        task.add_done_callback(finished)
        return await ready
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
        cleanup.ready = _ready
        await cleanup.consume(event)
        if settings:
            from .settings_navigation import navigate_settings

            await navigate_settings(manager, group, event, initial_service, cleanup=cleanup)
        else:
            await _navigate(manager, group, event, matcher, initial_service, cleanup=cleanup)
    except Exception as exc:
        from nonebot.exception import FinishedException
        if not isinstance(exc, FinishedException):
            raise
    finally:
        if _ready is not None and not _ready.done():
            _ready.set_result(False)
        try:
            if cleanup is not None:
                await cleanup.finish()
        finally:
            if _sessions.get(key) is task:
                _sessions.pop(key, None)
