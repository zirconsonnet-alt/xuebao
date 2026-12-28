"""分层工具目录：模型先判断类别，再按需加载该类别的真实工具。

程序只负责把当前可用的工具按业务类别编目；不再用正则或关键词替模型决定
哪些业务工具“允许出现”。模型每轮只看到目录导航工具，打开类别或搜索后，
下一轮请求才带上对应业务的完整参数 schema。
"""

from dataclasses import dataclass
import re
from typing import Any, Dict, Iterable, List, Tuple

from src.support.core import ToolDefinition, tool_registry


@dataclass(frozen=True)
class ToolCategory:
    key: str
    title: str
    description: str
    tools: Tuple[str, ...]


TOOL_CATEGORIES: Tuple[ToolCategory, ...] = (
    ToolCategory(
        "context",
        "上下文与记忆",
        "检索聊天记录和消息、按消息ID查看历史图片或视频内容、搜索/记住/修改/忘记长期记忆。"
        "用户问之前说过什么、谁发过什么图、上面那张图/视频是什么时用这一类。",
        (
            "find_messages",
            "search_chat_history",
            "inspect_message_media",
            "search_long_term_memory",
            "remember_long_term_memory",
            "forget_long_term_memory",
            "update_long_term_memory",
        ),
    ),
    ToolCategory(
        "music",
        "音乐与音频",
        "点歌、搜索歌曲、发送音乐卡片、下载歌曲到群文件、把音频扒谱转成 MIDI、"
        "AI 写歌写歌词（Suno）、查询音乐生成进度、查看音乐生成额度。",
        (
            "multincm_search_song",
            "multincm_get_song_url",
            "multincm_upload_song",
            "audio2midi_transcribe",
            "suno_generate_lyrics",
            "suno_generate_music",
            "suno_get_generation_progress",
            "suno_get_limit",
        ),
    ),
    ToolCategory(
        "image",
        "图片与视频",
        "画图、生成或重画图片、查看画图进度、识别群聊图片内容、查看用户头像、理解视频内容。",
        (
            "generate_image",
            "get_image_generation_progress",
            "describe_image",
            "describe_user_avatar",
            "describe_video",
        ),
    ),
    ToolCategory(
        "memes",
        "表情包",
        "搜索、发送、收藏群表情包，生成表情包，查看表情包列表，合成 emoji 表情。",
        (
            "generate_meme",
            "list_memes",
            "save_meme",
            "search_memes",
            "send_meme",
            "emojimix",
        ),
    ),
    ToolCategory(
        "farm",
        "雪豹农场",
        "查询农场状态、作物熟没熟、还要多久成熟、仓库、商店、种子；"
        "或规划经营方案（买种子、播种、收获、出售、开垦、升级、清理枯株等）。",
        ("query_farm", "plan_farm"),
    ),
    ToolCategory(
        "games",
        "游戏与娱乐",
        "雪豹杀/狼人杀、海龟汤、24点、谁是卧底、逻辑Bingo、汉字/英语Wordle、塔罗牌、"
        "今日运势、吃什么/喝什么、游戏规则与战绩结算。",
        (
            "search_game_knowledge",
            "get_game_settlement_record",
            "start_werewolf_game",
            "show_werewolf_help",
            "ask_turtle_soup_host",
            "play_turtle_soup",
            "show_turtle_soup_help",
            "start_turtle_soup",
            "show_math24_help",
            "start_math24_game",
            "start_who_is_spy",
            "start_logic_bingo",
            "show_chinese_wordle_help",
            "start_chinese_wordle",
            "show_english_wordle_help",
            "start_english_wordle",
            "draw_tarot_card",
            "tarot_fortune",
            "tarot_reading",
            "recommend_drink",
            "recommend_food",
        ),
    ),
    ToolCategory(
        "schedule",
        "提醒与定时",
        "创建、查看、修改、取消提醒和定时工具任务；学习任务提醒（Reminder）相关技能。",
        (
            "create_reminder",
            "list_reminders",
            "manage_reminder",
            "schedule_tool_call",
            "cancel_scheduled_tool_job",
            "reminder_collect_task",
            "reminder_edit_reminder_tasks",
            "reminder_save_goal",
            "reminder_set_target_user",
            "reminder_show_reminder_status",
            "reminder_solve_problem",
            "reminder_view_task",
        ),
    ),
    ToolCategory(
        "group",
        "群聊信息与管理",
        "群信息、成员列表、群荣誉、用户资料、群规条文、B话榜、群聊词云、B站搜索与下载、"
        "动态订阅、群文件整理、议题投票与群治理、好友验证密码。",
        (
            "get_group_honor",
            "get_group_info",
            "get_group_member_list",
            "get_user_info",
            "query_law_docs",
            "get_friend_verification_password",
            "dialectlist_kkb",
            "dialectlist_rank",
            "dialectlist_rank_history",
            "dialectlist_rank_last_month",
            "dialectlist_rank_last_week",
            "dialectlist_rank_this_month",
            "dialectlist_rank_this_week",
            "dialectlist_rank_today",
            "dialectlist_rank_year",
            "dialectlist_rank_yesterday",
            "wordcloud_wordcloud_history",
            "wordcloud_wordcloud_last_month",
            "wordcloud_wordcloud_last_week",
            "wordcloud_wordcloud_this_month",
            "wordcloud_wordcloud_this_week",
            "wordcloud_wordcloud_today",
            "wordcloud_wordcloud_year",
            "wordcloud_wordcloud_yesterday",
            "resolver_search_bilibili_videos",
            "resolver_download_bilibili_search_result",
            "bison_list_subscriptions",
            "bison_subscribe",
            "bison_unsubscribe",
            "file_arrange_files",
            "file_organize_files",
            "vote_community_admin_kick",
            "vote_community_admin_mute",
            "vote_show_community_governance",
            "vote_show_reputation",
            "vote_start_topic_vote",
        ),
    ),
    ToolCategory(
        "help",
        "功能菜单与帮助",
        "询问雪豹有哪些功能、怎么使用、示例入口；打开真实功能菜单、查看功能帮助、"
        "通用命令办理（积分、签到、群服务等）、清空对话历史。",
        (
            "show_feature_menu",
            "show_feature_help",
            "discover_operations",
            "perform_operation",
            "ai_reset_conversation",
        ),
    ),
)

NAV_TOOL_NAMES: Tuple[str, ...] = ("open_tool_category", "search_tools")
CATEGORY_BY_KEY: Dict[str, ToolCategory] = {item.key: item for item in TOOL_CATEGORIES}
TOOL_CATEGORY_MAP: Dict[str, str] = {
    name: item.key for item in TOOL_CATEGORIES for name in item.tools
}
OPEN_TOOL_CATEGORY_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {
            "type": "string",
            "description": "工具类别 key，例如 context、music、image、memes、farm、games、schedule、group、help。",
        },
        "categories": {
            "type": "array",
            "items": {"type": "string"},
            "description": "可选：一次打开多个类别时填写类别 key 列表。",
        },
    },
    "required": [],
}
SEARCH_TOOLS_SCHEMA = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "用自然语言描述要办的事或要找的能力，例如“把音频转成 MIDI”“查作物多久成熟”。",
        },
        "limit": {
            "type": "integer",
            "description": "最多返回并加载的工具数量，默认 6，最大 12。",
        },
    },
    "required": ["query"],
}


def category_key_for(tool_name: str, *, external: bool = False) -> str:
    if tool_name in NAV_TOOL_NAMES:
        return "catalog"
    if external:
        return "external"
    return TOOL_CATEGORY_MAP.get(tool_name, "misc")


def category_meta(key: str) -> ToolCategory:
    if key == "external":
        return ToolCategory("external", "外部扩展（MCP）", "当前配置的外部 MCP 工具。", ())
    if key == "misc":
        return ToolCategory("misc", "其他工具", "尚未归类的其他工具。", ())
    return CATEGORY_BY_KEY[key]


def catalog_state(context: Dict[str, Any]) -> Dict[str, set]:
    state = context.get("_tool_catalog")
    if not isinstance(state, dict):
        state = {"opened": set(), "loaded": set()}
        context["_tool_catalog"] = state
    else:
        if not isinstance(state.get("opened"), set):
            state["opened"] = set(state.get("opened") or ())
        if not isinstance(state.get("loaded"), set):
            state["loaded"] = set(state.get("loaded") or ())
    return state


def available_names(context: Dict[str, Any]) -> List[str]:
    names = context.get("_tool_catalog_available")
    if isinstance(names, (list, tuple, set)):
        return [str(name) for name in names]
    return [
        name for name in tool_registry.tools
        if name not in NAV_TOOL_NAMES and name not in {"get_current_time"}
    ]


def available_catalog(names: Iterable[str]) -> List[Tuple[ToolCategory, List[str]]]:
    available = [str(name) for name in names if str(name) not in NAV_TOOL_NAMES]
    available_set = set(available)
    result: List[Tuple[ToolCategory, List[str]]] = []
    mapped = set()
    for item in TOOL_CATEGORIES:
        matched = [name for name in item.tools if name in available_set]
        if matched:
            result.append((item, matched))
            mapped.update(matched)
    misc = [name for name in available if name not in mapped and name not in TOOL_CATEGORY_MAP]
    external = [name for name in misc if tool_registry.get_tool(name) is None]
    other = [name for name in misc if name not in set(external)]
    if external:
        result.append((category_meta("external"), external))
    if other:
        result.append((category_meta("misc"), other))
    return result


def _tool_description(name: str, context: Dict[str, Any]) -> str:
    descriptions = context.get("_tool_catalog_descriptions")
    if isinstance(descriptions, dict) and descriptions.get(name):
        return str(descriptions[name])
    tool = tool_registry.get_tool(name)
    return str(getattr(tool, "description", "") or "")


def _tool_triggers(name: str) -> str:
    tool = tool_registry.get_tool(name)
    triggers = getattr(tool, "triggers", None) or ()
    return " ".join(str(item) for item in triggers if item)


def _catalog_list_text(catalog: List[Tuple[ToolCategory, List[str]]]) -> str:
    return "；".join(f"{item.key}（{item.title}）" for item, _ in catalog)


async def open_tool_category_handler(args: Dict[str, Any], context: Dict[str, Any]) -> Dict[str, Any]:
    requested: List[str] = []
    raw_values: List[Any] = [args.get("category")]
    if isinstance(args.get("categories"), (list, tuple)):
        raw_values.extend(args.get("categories") or ())
    elif isinstance(args.get("categories"), str):
        raw_values.append(args.get("categories"))
    for value in raw_values:
        if isinstance(value, str):
            requested.extend(part.strip() for part in re.split(r"[,，\s]+", value) if part.strip())
    state = catalog_state(context)
    names = available_names(context)
    catalog = available_catalog(names)
    by_key = {item.key: (item, tools) for item, tools in catalog}
    opened: List[Tuple[ToolCategory, List[str]]] = []
    unknown: List[str] = []
    for key in dict.fromkeys(requested):
        if key in by_key:
            item, tools = by_key[key]
            state["opened"].add(key)
            state["loaded"].update(tools)
            opened.append((item, tools))
        else:
            unknown.append(key)
    if not opened:
        return {
            "success": True,
            "message": (
                f"没有这个工具类别：{'、'.join(unknown) or '未提供'}。"
                f"当前可用类别：{_catalog_list_text(catalog)}。请从这些类别 key 里重新选择。"
            ),
            "data": {
                "catalog": True,
                "opened": [],
                "available_categories": [
                    {"key": item.key, "title": item.title, "count": len(tools)}
                    for item, tools in catalog
                ],
            },
        }
    opened_keys = [item.key for item, _ in opened]
    tool_rows = []
    for _, tools in opened:
        for name in tools:
            tool_rows.append({
                "name": name,
                "category": category_key_for(name, external=tool_registry.get_tool(name) is None),
                "description": _tool_description(name, context)[:120],
            })
    loaded_names = [row["name"] for row in tool_rows]
    message = (
        f"已打开工具类别 {'、'.join(opened_keys)}，共 {len(loaded_names)} 个工具："
        f"{'、'.join(loaded_names)}。这些工具的完整参数下一轮可用，请直接调用合适的工具。"
    )
    if unknown:
        message += f" 以下类别不存在：{'、'.join(unknown)}。"
    return {
        "success": True,
        "message": message,
        "data": {
            "catalog": True,
            "opened": opened_keys,
            "tools": tool_rows,
        },
    }


_SEARCH_ALIASES = {
    "今天": "今日",
    "昨天": "昨日",
    "这周": "本周",
    "这星期": "本周",
    "上星期": "上周",
    "这个月": "本月",
    "上个月": "上月",
    "今年": "年度",
    "排行榜": "榜",
    "排行": "榜",
    "查一下": "查看",
    "查查": "查看",
    "看看": "查看",
    "找一下": "搜索",
    "搜一下": "搜索",
}


def _normalize_search_text(text: str) -> str:
    value = str(text or "").lower()
    for source, target in _SEARCH_ALIASES.items():
        value = value.replace(source, target)
    return value


def _search_terms(text: str) -> set:
    tokens = re.findall(
        r"[a-z0-9_]+|[\u4e00-\u9fff]+",
        _normalize_search_text(text),
    )
    terms = set()
    for token in tokens:
        if token.isascii():
            terms.add(token)
            terms.update(part for part in token.split("_") if len(part) >= 2)
        else:
            if len(token) == 1:
                terms.add(token)
            terms.update(token[index:index + 2] for index in range(len(token) - 1))
    return terms


def _request_preference(query: str) -> Tuple[set, set]:
    """用已有统一语义解析为目录搜索提供高置信候选，词面命中仍负责长尾。"""
    specific, generic = set(), set()
    try:
        from src.services.natural_commands import interpret

        request = interpret(query, addressed=True)
    except Exception:
        return specific, generic
    if request is None:
        return specific, generic
    command = str(request.command or "")
    try:
        from src.services.operations import BOUND

        specific.update(name for name, label in BOUND.items() if label == command)
    except Exception:
        pass
    try:
        from src.support.core import service_bridge

        specific.update(
            name
            for name, meta in service_bridge._service_tools.items()
            if str(getattr(meta, "cmd", "") or "") == command
        )
    except Exception:
        pass
    if command in {"购买种子", "播种", "出售作物", "收获", "清理枯株", "开垦农场", "土地升级", "开通农场"}:
        specific.add("plan_farm")
    elif command in {"我的农场", "农场地块", "农场详述", "种子商店", "我的种子", "我的作物", "农场帮助"}:
        specific.add("query_farm")
    generic.update(("discover_operations", "perform_operation"))
    return specific, generic


def search_tool_names(query: str, names: Iterable[str], context: Dict[str, Any], limit: int = 6) -> List[Dict[str, Any]]:
    text = str(query or "").strip()
    if not text:
        return []
    normalized = _normalize_search_text(text)
    words = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]+", normalized)
    terms = _search_terms(text)
    preferred, generic = _request_preference(text)
    available = [str(name) for name in names if str(name) not in NAV_TOOL_NAMES]
    catalog = available_catalog(available)
    meta_by_name: Dict[str, Tuple[ToolCategory, str]] = {}
    for item, tools in catalog:
        for name in tools:
            meta_by_name[name] = (item, _tool_description(name, context))
    scored = []
    for name in available:
        item, description = meta_by_name.get(name, (category_meta("misc"), _tool_description(name, context)))
        haystack = " ".join((
            name, name.replace("_", " "), description, item.title, _tool_triggers(name),
        ))
        haystack = _normalize_search_text(haystack)
        hay_terms = _search_terms(haystack)
        score = len(terms & hay_terms)
        if normalized and normalized in haystack:
            score += 10
        for word in words:
            if word and word in haystack:
                score += 4 if len(word) > 1 else 2
        name_lower = name.lower()
        if any(term in name_lower for term in terms if len(term) >= 2):
            score += 3
        if name in preferred:
            score += 100
        elif name in generic:
            score += 60
        if score > 0:
            scored.append((score, name, item, description))
    scored.sort(key=lambda row: (-row[0], row[1]))
    chosen = []
    for score, name, item, description in scored[: max(1, min(int(limit or 6), 12))]:
        chosen.append({
            "name": name,
            "category": item.key,
            "category_title": item.title,
            "description": description[:120],
            "score": score,
        })
    return chosen


async def search_tools_handler(args: Dict[str, Any], context: Dict[str, Any]) -> Dict[str, Any]:
    query = str(args.get("query") or "").strip()
    try:
        limit = int(args.get("limit") or 6)
    except (TypeError, ValueError):
        limit = 6
    limit = max(1, min(limit, 12))
    names = available_names(context)
    matches = search_tool_names(query, names, context, limit)
    if not matches:
        catalog = available_catalog(names)
        return {
            "success": True,
            "message": (
                "没有找到直接匹配的工具。请改用更具体的描述，或先调用 open_tool_category 打开类别："
                f"{_catalog_list_text(catalog)}。"
            ),
            "data": {"catalog": True, "matches": [], "query": query},
        }
    state = catalog_state(context)
    state["loaded"].update(row["name"] for row in matches)
    return {
        "success": True,
        "message": (
            f"找到 {len(matches)} 个相关工具，下一轮会加载它们的完整参数："
            f"{'、'.join(row['name'] for row in matches)}。请直接选择合适的工具调用。"
        ),
        "data": {"catalog": True, "matches": matches, "query": query},
    }


def build_catalog_prompt(context: Dict[str, Any]) -> str:
    names = available_names(context)
    catalog = available_catalog(names)
    if not catalog:
        return ""
    state = catalog_state(context)
    lines = [
        "【工具目录（分层按需加载）】",
        "当前请求只附带工具目录入口，并没有把全部业务工具定义塞进来。先根据用户意图判断属于哪一类，"
        "调用 open_tool_category 打开对应类别（参数填类别 key）；打开后的下一轮请求会带上该类别的完整工具定义，"
        "之后直接调用合适的业务工具。",
        "不确定属于哪一类时调用 search_tools，用一句自然语言描述要办的事，会找到匹配工具并加载它们。"
        "不要因为当前工具列表里看不到某项业务工具就直接对用户说没有这个能力，先打开可能相关的类别或搜索。",
        "open_tool_category 和 search_tools 只用于查找/加载工具，不直接回复用户；查到工具后再执行业务并转述结果。",
    ]
    for item, tools in catalog:
        mark = "（已打开）" if item.key in state["opened"] else ""
        lines.append(f"- {item.key}｜{item.title}{mark}（{len(tools)} 个工具）：{item.description}")
    service_config = context.get("service_config") or {}
    task = service_config.get("_resolved_task") if isinstance(service_config, dict) else None
    if isinstance(task, dict) and (task.get("request") or task.get("query")):
        reference = str(task.get("request") or task.get("query") or "")[:240]
        lines.append(f"当前对话意图解析参考：{reference}")
    return "\n".join(lines)


def register_tool_catalog_tools() -> None:
    for name, description, parameters, handler in (
        (
            "open_tool_category",
            "打开一个工具类别，查看并加载该类别下的业务工具。先根据用户意图判断类别再调用；"
            "参数填工具目录里的类别 key。只加载工具，不向用户回复。",
            OPEN_TOOL_CATEGORY_SCHEMA,
            open_tool_category_handler,
        ),
        (
            "search_tools",
            "按自然语言描述搜索工具（如“把音频转成MIDI”“查农场作物多久成熟”），"
            "返回匹配工具并加载它们的完整参数。不确定类别时调用；只查找工具，不向用户回复。",
            SEARCH_TOOLS_SCHEMA,
            search_tools_handler,
        ),
    ):
        tool_registry.register(ToolDefinition(
            name=name,
            description=description,
            parameters=parameters,
            handler=handler,
            category="catalog",
        ))


def ensure_tool_catalog_tools() -> None:
    for name in NAV_TOOL_NAMES:
        if tool_registry.get_tool(name) is None:
            register_tool_catalog_tools()
            return


__all__ = [
    "CATEGORY_BY_KEY",
    "NAV_TOOL_NAMES",
    "TOOL_CATEGORIES",
    "TOOL_CATEGORY_MAP",
    "available_catalog",
    "available_names",
    "build_catalog_prompt",
    "catalog_state",
    "category_key_for",
    "ensure_tool_catalog_tools",
    "open_tool_category_handler",
    "register_tool_catalog_tools",
    "search_tool_names",
    "search_tools_handler",
]
