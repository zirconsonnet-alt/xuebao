"""支持文字与图片的群服务分类导航。"""

import asyncio
from contextvars import ContextVar
from pathlib import Path
import re

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

from src.support.core import Services
from src.support.group import render_card_message
from src.support.interaction_cleanup import InteractionCleanup
from src.support.waiter_session import remember_prompt


PAGE_SIZE = 7
_sessions = {}
_FORCE_IMAGE_MENU = ContextVar("force_image_menu", default=False)
_DEFAULT_MENU_MODE = ContextVar("default_menu_mode", default="image")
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


def cancel_active_menu(*, self_id, group_id, user_id):
    key = (self_id, group_id, user_id)
    task = _sessions.get(key)
    current = asyncio.current_task()
    if task is None or task is current or task.done():
        return False
    _sessions.pop(key, None)
    task.cancel()
    return True


def claim_menu_session(*, self_id, group_id, user_id):
    cancel_active_menu(
        self_id=self_id,
        group_id=group_id,
        user_id=user_id,
    )
    task = asyncio.current_task()
    if task is not None:
        _sessions[(self_id, group_id, user_id)] = task
    return task


def release_menu_session(*, self_id, group_id, user_id, task):
    key = (self_id, group_id, user_id)
    if task is not None and _sessions.get(key) is task:
        _sessions.pop(key, None)


def summon_menu_window(group, event):
    from src.services._ai.conversation_state import get_conversation_state

    if getattr(group, "group_id", None) is None:
        return None
    state = get_conversation_state(group, event.self_id)
    state.summon(
        event.user_id,
        int(getattr(event, "message_id", 0) or 0),
        direct=False,
    )
    return state


def get_menu_output_mode(group):
    if _FORCE_IMAGE_MENU.get():
        return "image"
    mode = group.db.get_service_state_entry(*_MODE_STATE)
    return mode if mode in ("text", "image") else _DEFAULT_MENU_MODE.get()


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
        item_icon = item.get("icon") or _TEXT_ICONS.get(item["title"], "")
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
    if path:
        controls.append("退出 结束")
    return {
        "template": "service_tree", "title": title,
        "subtitle": " / ".join([root_title, *path]) if path else "",
        "items": items, "text": notice,
        "footer": "输入序号选择 · " + " · ".join(controls),
        "stats": [{"label": "页码", "value": f"{page + 1}/{pages}"}] if pages > 1 else [],
        "card_width": 720, "card_min_height": 0,
    }, page


def menu_choice(text, titles=(), *, arguments=False):
    value = str(text or "").strip()
    if not value or value.startswith(("/", "／")):
        return ""
    if arguments:
        if re.match(r"^(?:我在路上|我先去|哈哈|你们|等一下|稍等|帮我查|看看|雪豹|刚才|今天真)", value):
            return ""
        return value
    value = re.sub(r"^(?:雪豹[，, ]*)?(?:能不能|请|我想|我要|给我|帮我|想|再)*(?:看看|看下|看一下|看|选|打开|进入|进|来个)?", "", value)
    value = re.sub(r"(?:吧|呀|啊|呢|了|一下|可以吗|[？?！!。])+$", "", value)
    aliases = {"推出": "退出", "还有吗": "下一页", "还有么": "下一页", "下一批": "下一页", "翻页": "下一页",
               "回刚才那页": "返回", "回上一级": "返回", "回到最开始": "首页", "回首页": "首页",
               "不看": "退出", "不看了": "退出", "算": "退出", "取消": "退出"}
    value = aliases.get(value, value)
    if value in {"首页", "返回", "退出", "下一页", "上一页"}:
        return value
    if value == "扣1":
        return ""  # 交给积分继承入口
    help_text = re.search(r"(?:是干什么的|干什么的|怎么玩|有什么用|怎么用|的说明|帮助|help)$", value, re.I)
    if help_text:
        value = value[:help_text.start()].strip()
    suffix = "help" if help_text else ""
    if re.fullmatch(r"\d+(开启|关闭)", value):
        return value
    match = re.fullmatch(r"(倒数|最后)?(?:扣|第)?([一二两三四五六七八九十零\d]+)?(?:个|项|条|首|张)?", value)
    if match and (match[1] or match[2]):
        number = match[2] or "一"
        if number.isascii() and number.isdigit() and len(number) <= 5:
            index = int(number)
        elif len(number) == 1 and number in "零一二三四五六七八九十两":
            index = "零一二三四五六七八九十".index(number.replace("两", "二"))
        else:
            return ""
        if match[1]:
            if not titles or not 1 <= index <= len(titles):
                return ""
            index = len(titles) + 1 - index
        return str(index) + suffix
    label = value.removesuffix("菜单")
    matches = [i for i, title in enumerate(titles, 1) if label and (title == label or title.startswith(label))]
    if len(matches) == 1:
        return str(matches[0]) + suffix
    return ""


def is_menu_response(text, *, arguments=False):
    return bool(menu_choice(text, arguments=arguments) or re.fullmatch(
        r"(?:给我|我想|想)?看看.{1,10}菜单", str(text or "").strip()))


async def wait_menu_event(origin, *, arguments=False, timeout=60, titles=(), pages=None, command=None):
    from nonebot_plugin_waiter import waiter

    @waiter(waits=["message"], keep_session=True, block=True)
    async def receive(event: GroupMessageEvent):
        if (event.self_id, event.group_id, event.user_id) != (origin.self_id, origin.group_id, origin.user_id):
            return None
        if arguments and command:
            from .command_arguments import followup_argument
            return event if followup_argument(command, event) is not None else None
        text = event.get_message().extract_plain_text().strip()
        choice = menu_choice(text, titles, arguments=arguments)
        if not choice:
            return None
        if titles and pages and (idx := re.match(r"^(\d+)", choice)):
            number = int(idx[1])
            if number > len(titles) and not (number == 8 and pages[0] or number == 9 and pages[0]+1 < pages[1]):
                return None
        return event

    return await receive.wait(timeout=timeout, default=None)


async def _send_page(group, card, cleanup=None):
    missing_background = card.get('require_background') and not Path(card.get('image') or '').is_file()
    if get_menu_output_mode(group) == "text" or missing_background:
        receipt = await group.send_msg(format_menu_text(card))
        if cleanup is not None:
            cleanup.track(receipt)
            remember_prompt(cleanup.origin, receipt)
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
        remember_prompt(cleanup.origin, receipt)
        ready = getattr(cleanup, 'ready', None)
        if ready is not None and not ready.done():
            ready.set_result(True)
    return True


async def _navigate(manager, group, event, matcher, initial_service=None, cleanup=None):
    from .feature_navigation import navigate

    return await navigate(manager, group, event, matcher, initial_service, cleanup)


async def open_service_navigation(
    manager,
    event,
    matcher,
    initial_service=None,
    *,
    settings=False,
    detach=False,
    force_image=False,
    _ready=None,
):
    if detach:
        ready = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(open_service_navigation(
            manager,
            event,
            matcher,
            initial_service,
            settings=settings,
            force_image=force_image,
            _ready=ready,
        ))
        def finished(task):
            if not task.cancelled() and task.exception() is not None:
                print(f'[服务导航] 会话结束异常: {task.exception()}')
        task.add_done_callback(finished)
        return await ready
    task = claim_menu_session(
        self_id=event.self_id,
        group_id=event.group_id,
        user_id=event.user_id,
    )
    cleanup = None
    force_token = None
    default_mode_token = _DEFAULT_MENU_MODE.set("text" if settings else "image")
    if force_image:
        force_token = _FORCE_IMAGE_MENU.set(True)
    try:
        group = manager.get_group(event.group_id, self_id=event.self_id)
        summon_menu_window(group, event)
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
            if force_token is not None:
                _FORCE_IMAGE_MENU.reset(force_token)
            _DEFAULT_MENU_MODE.reset(default_mode_token)
            release_menu_session(
                self_id=event.self_id,
                group_id=event.group_id,
                user_id=event.user_id,
                task=task,
            )
