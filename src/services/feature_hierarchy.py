"""分类、模块、功能三级目录及级联开关。"""

from dataclasses import dataclass
import re

from .feature_catalog import (
    CATEGORIES,
    FEATURES,
    PROTECTED_FEATURE_KEYS,
    feature_enabled,
    feature_status,
    set_feature_enabled,
)


CATEGORY_INFO = {
    "音乐创作": (
        "搜索、下载、发布和生成音乐内容。",
        "高频轻量入口与创作工具并存，偏内容生产。",
    ),
    "聊天图像": (
        "文字聊天、语音、识图、画图和表情内容。",
        "日常互动最频繁的一类，兼具陪伴和创作。",
    ),
    "游戏娱乐": (
        "棋牌推理、塔罗、农场和休闲游戏。",
        "高互动、强规则的长短局混合娱乐区。",
    ),
    "群聊记录": (
        "群成员信息、积分签到、词云和发言统计。",
        "偏查询和数据沉淀，适合群内长期使用。",
    ),
    "实用订阅": (
        "定时任务、提醒、动态订阅和链接解析。",
        "偏自动化和信息获取，强调一次设置后持续生效。",
    ),
    "群管理与活动": (
        "群文件、入群申请、投票群规、头衔和活动。",
        "偏管理与组织协作，主要服务管理员和活动发起者。",
    ),
}

FEATURE_INFO = {
    "music": ("按歌名、歌手或链接搜索音乐。", "最常用的轻量音乐入口。"),
    "song_file": ("上传和下载歌曲文件。", "用于补全点歌无法直接覆盖的文件需求。"),
    "composition": ("发布和维护自己的音乐作品。", "偏作品归档与分享。"),
    "audio2midi": ("把音频转换为 MIDI。", "偏工具型能力，适合扒谱。"),
    "suno": ("使用 AI 生成歌词或音乐。", "偏创作增强，耗时和积分成本更高。"),
    "chat_ai": ("与雪豹进行自然语言对话。", "核心陪伴入口，支持按需调用工具。"),
    "voice": ("把文字转换为语音。", "聊天图像的语音表现层。"),
    "image_analysis": ("识别图片、头像和视频内容。", "偏理解当前对话中的媒体。"),
    "image_generation": ("根据提示生成图片并查询进度。", "偏创作和视觉输出。"),
    "emojimix": ("把两个表情合成为新表情。", "轻量娱乐型图像工具。"),
    "meme": (
        "管理、搜索、发送群表情库，也可按关键词制作模板表情。",
        "群聊表达辅助，表情库按群隔离。",
    ),
    "chat": ("群内轻量互动和群聊功能。", "偏互动氛围，不承担复杂业务流程。"),
    "tarot": ("抽牌、运势、解读和牌阵占卜。", "轻量娱乐与自我解读工具。"),
    "werewolf": ("组织雪豹杀/狼人杀对局。", "长局社交推理核心玩法。"),
    "math_game": ("进行普通或连战 24 点。", "短局数字益智游戏。"),
    "turtle_soup": ("主持或陪玩海龟汤推理。", "多人问答推理玩法。"),
    "farm": ("经营独立农场、种植和收获。", "长期养成型玩法。"),
    "who_is_spy": ("组织谁是卧底房间和对局。", "短局语言推理游戏。"),
    "logic_bingo": ("进行本地逻辑 Bingo 限时题。", "单人逻辑推理玩法。"),
    "wordle_handle": ("猜四字成语，按汉字和拼音反馈线索。", "单群短局文字推理。"),
    "wordle_en": ("猜英文单词，按字母位置反馈线索。", "单群短局英语猜词。"),
    "whateat": ("随机推荐食物或饮品。", "低门槛日常决策工具。"),
    "info": ("查询群资料、成员和荣誉信息。", "只读信息查询。"),
    "sign_in": ("每日签到并打开个人中心。", "积分和个人数据入口。"),
    "wordcloud": ("生成群聊词云和定时词云。", "群聊内容可视化。"),
    "dialectlist": ("查看发言排行和关键词统计。", "群活跃度数据展示。"),
    "schedule": ("创建定时任务和定时消息。", "自动化执行工具。"),
    "reminder": ("创建、查看和取消提醒。", "个人时间管理工具。"),
    "bison": ("订阅动态和外部内容源。", "持续信息推送。"),
    "resolver": (
        "模糊搜索 B 站视频并解析分享链接。",
        "用户主动搜索或群内分享链接时触发。",
    ),
    "file": ("查看、上传、移动和删除群文件。", "群文件管理能力。"),
    "request": ("处理入群申请和入群答案。", "管理员专用流程。"),
    "vote": (
        "管理员换届、争议表决、群议题、声望和受控群操作。",
        "治理功能始终开启，危险操作会进入争议期。",
    ),
    "title": ("设置和佩戴群头衔或成就头衔。", "身份展示和荣誉系统。"),
    "activity": ("创建、报名和审批群活动。", "群组织与活动协作。"),
}

CATEGORY_ALIASES = {
    "娱乐": "游戏娱乐",
    "游戏": "游戏娱乐",
    "聊天": "聊天图像",
    "图像": "聊天图像",
    "记录": "群聊记录",
    "订阅": "实用订阅",
    "管理": "群管理与活动",
    "活动": "群管理与活动",
    "音乐": "音乐创作",
}

FEATURE_ALIASES = {
    "狼人杀": "werewolf",
    "卧底": "who_is_spy",
    "24": "math_game",
    "bingo": "logic_bingo",
    "汉字wordle": "wordle_handle",
    "猜成语": "wordle_handle",
    "英语wordle": "wordle_en",
    "猜单词": "wordle_en",
    "抽牌": "tarot",
}

COMMAND_STATE_SCOPE = "command_features"
CATEGORY_STATE_SCOPE = "categories"
HIERARCHY_SERVICE = "hierarchy"
ACTION_SUFFIXES = (
    ("help", "help"),
    ("帮助", "help"),
    ("开启", "enable"),
    ("关闭", "disable"),
)


@dataclass(frozen=True)
class HierarchyEntry:
    level: str
    key: str
    title: str
    category: str
    feature: object = None
    command: object = None


def _normalize(value):
    return re.sub(
        r"[\s，,。.!！?？:：;；_\-]+",
        "",
        str(value or "").strip(),
    ).lower()


def parse_hierarchy_action(value):
    text = str(value or "").strip()
    text = re.sub(r"^[/／]+", "", text)
    for suffix, action in ACTION_SUFFIXES:
        if text.lower().endswith(suffix):
            target = text[:-len(suffix)].strip()
            if target:
                return target, action
    return None


def category_description(category):
    return CATEGORY_INFO.get(
        str(category),
        ("用于组织相关群功能。", "按类别统一管理。"),
    )


def feature_description(feature):
    return FEATURE_INFO.get(
        feature.key,
        (f"提供{feature.title}相关能力。", "普通群功能模块。"),
    )


def resolve_entry(text, manager, *, include_commands=True):
    normalized = _normalize(text)
    if not normalized:
        return None
    for category in CATEGORIES:
        if normalized in {
            _normalize(category),
            *(
                _normalize(alias)
                for alias, target in CATEGORY_ALIASES.items()
                if target == category
            ),
        }:
            return HierarchyEntry("category", category, category, category)

    alias_key = FEATURE_ALIASES.get(normalized)
    for feature in FEATURES:
        if normalized in {
            _normalize(feature.title),
            _normalize(feature.key),
        } or feature.key == alias_key:
            return HierarchyEntry(
                "module",
                feature.key,
                feature.title,
                feature.category,
                feature=feature,
            )

    if not include_commands:
        return None
    from .help_navigation import feature_commands

    matches = []
    for feature in FEATURES:
        for command in feature_commands(manager, feature):
            if normalized in {
                _normalize(command.cmd),
                _normalize(command.handler_name),
            }:
                matches.append(
                    HierarchyEntry(
                        "function",
                        f"{feature.key}:{command.handler_name}",
                        command.cmd,
                        feature.category,
                        feature=feature,
                        command=command,
                    )
                )
    return matches[0] if len(matches) == 1 else None


def category_enabled(group, category):
    db = getattr(group, "db", None)
    getter = getattr(db, "get_service_state_entry", None)
    if not callable(getter):
        return True
    value = getter(
        HIERARCHY_SERVICE,
        CATEGORY_STATE_SCOPE,
        category,
    )
    return value is not False


def command_enabled(group, feature, command):
    handler_name = getattr(command, "handler_name", command)
    db = getattr(group, "db", None)
    getter = getattr(db, "get_service_state_entry", None)
    if not callable(getter):
        return True
    value = getter(
        HIERARCHY_SERVICE,
        COMMAND_STATE_SCOPE,
        f"{feature.key}:{handler_name}",
    )
    return value is not False


def entry_enabled(group, manager, entry):
    if entry.level == "category":
        return category_enabled(group, entry.category)
    if not category_enabled(group, entry.category):
        return False
    if not feature_enabled(group, entry.feature, manager):
        return False
    if entry.level == "function":
        return command_enabled(group, entry.feature, entry.command)
    return True


def entry_status(group, manager, entry):
    if entry.level == "category":
        return "已开启" if category_enabled(group, entry.category) else "未开启"
    if not category_enabled(group, entry.category):
        return "上级未开启"
    status = feature_status(group, entry.feature, manager)
    if not status["enabled"]:
        return status["label"]
    if entry.level == "function" and not command_enabled(
        group,
        entry.feature,
        entry.command,
    ):
        return "未开启"
    return "已开启"


def _set_state(group, service, scope, key, enabled):
    group.db.upsert_service_state_entry(
        service,
        scope,
        key,
        bool(enabled),
    )


async def _set_module_tree(manager, group, event, feature, enabled):
    if not enabled and feature.key in PROTECTED_FEATURE_KEYS:
        return False, f"{feature.title}属于治理功能，不能关闭。"
    ok, message = await set_feature_enabled(
        group,
        feature,
        enabled,
        manager,
        self_id=event.self_id,
    )
    if not ok:
        return False, message
    from .help_navigation import feature_commands

    for command in feature_commands(manager, feature):
        _set_state(
            group,
            HIERARCHY_SERVICE,
            COMMAND_STATE_SCOPE,
            f"{feature.key}:{command.handler_name}",
            enabled,
        )
    return True, f"{feature.title}已{'开启' if enabled else '关闭'}。"


async def set_entry_enabled(manager, group, event, entry, enabled):
    from src.support.authorization import confirm
    from .operations import admin
    if not enabled and (entry.category == "群管理与活动" and entry.level == "category"
                        or entry.feature and entry.feature.key in PROTECTED_FEATURE_KEYS):
        return False, "治理功能不能关闭。"
    if enabled and entry.level != "category" and not category_enabled(group, entry.category):
        return False, f"请先开启分类「{entry.category}」。"
    if not await admin(group, event, community=True):
        return False, "仅管理员可修改开关。"
    if entry_enabled(group, manager, entry) == enabled:
        return True, f"{entry.title}已{'开启' if enabled else '关闭'}。"
    if not await confirm(group, event, entry.title, f"群 {event.group_id} · {'开启' if enabled else '关闭'}{entry.title}"):
        return False, "未修改。"
    if not await admin(group, event, community=True) or entry_enabled(group, manager, entry) == enabled:
        return False, "权限或开关状态已变化，未重复操作。"
    if entry.level == "category":
        if not enabled and entry.category == "群管理与活动":
            return False, "群管理与活动包含治理功能，不能整体关闭。"
        _set_state(
            group,
            HIERARCHY_SERVICE,
            CATEGORY_STATE_SCOPE,
            entry.category,
            enabled,
        )
        failures = []
        for feature in FEATURES:
            if feature.category != entry.category:
                continue
            ok, _message = await _set_module_tree(
                manager,
                group,
                event,
                feature,
                enabled,
            )
            if not ok:
                failures.append(feature.title)
        if failures:
            return False, f"{entry.category}未能完整更新：{'、'.join(failures)}"
        return True, f"{entry.category}已{'开启' if enabled else '关闭'}。"

    if not category_enabled(group, entry.category):
        if enabled:
            return False, f"请先开启分类「{entry.category}」。"
        return True, f"{entry.title}已关闭。"

    if entry.level == "module":
        return await _set_module_tree(
            manager,
            group,
            event,
            entry.feature,
            enabled,
        )

    if (
        not enabled
        and entry.feature.key in PROTECTED_FEATURE_KEYS
    ):
        return False, f"{entry.title}属于治理功能，不能关闭。"

    if enabled and not feature_enabled(group, entry.feature, manager):
        return False, f"请先开启模块「{entry.feature.title}」。"
    _set_state(
        group,
        HIERARCHY_SERVICE,
        COMMAND_STATE_SCOPE,
        f"{entry.feature.key}:{entry.command.handler_name}",
        enabled,
    )
    return True, f"{entry.command.cmd}已{'开启' if enabled else '关闭'}。"


async def send_entry_help(manager, group, event, entry):
    from .help_navigation import (
        send_category_help_record,
        send_feature_help_record,
    )

    if entry.level == "category":
        return await send_category_help_record(
            manager,
            group,
            event,
            entry.category,
        )
    return await send_feature_help_record(
        manager,
        group,
        event,
        entry.feature,
        command=entry.command if entry.level == "function" else None,
    )


__all__ = [
    "CATEGORY_INFO",
    "FEATURE_INFO",
    "HierarchyEntry",
    "category_description",
    "category_enabled",
    "command_enabled",
    "entry_enabled",
    "entry_status",
    "parse_hierarchy_action",
    "feature_description",
    "resolve_entry",
    "send_entry_help",
    "set_entry_enabled",
]
