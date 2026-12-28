"""功能目录使用的轻量图标与分类配色。"""


FEATURE_ICONS = {
    "music": "🎵",
    "song_file": "⬇️",
    "composition": "🎼",
    "audio2midi": "🎚️",
    "suno": "✨",
    "chat_ai": "💬",
    "voice": "🔊",
    "image_analysis": "👁️",
    "image_generation": "🎨",
    "emojimix": "🧩",
    "meme": "😺",
    "chat": "🐾",
    "tarot": "🔮",
    "werewolf": "🐺",
    "math_game": "🧮",
    "turtle_soup": "🍲",
    "farm": "🌱",
    "who_is_spy": "🕵️",
    "logic_bingo": "🔢",
    "wordle_handle": "🈶",
    "wordle_en": "🔤",
    "whateat": "🍜",
    "info": "📋",
    "sign_in": "✅",
    "wordcloud": "☁️",
    "dialectlist": "🏆",
    "schedule": "⏰",
    "reminder": "🔔",
    "bison": "📡",
    "resolver": "🔗",
    "file": "📁",
    "request": "🚪",
    "vote": "🗳️",
    "title": "🏷️",
    "activity": "📅",
}

CATEGORY_ICONS = {
    "音乐创作": "🎼",
    "聊天图像": "💬",
    "游戏娱乐": "🎮",
    "群聊记录": "📊",
    "实用订阅": "🧰",
    "群管理与活动": "🛠️",
}

CATEGORY_ACCENTS = {
    "音乐创作": "#F5E7C5",
    "聊天图像": "#DCEAF1",
    "游戏娱乐": "#E9E2F3",
    "群聊记录": "#DDEBDD",
    "实用订阅": "#F2E6D8",
    "群管理与活动": "#E4E7EA",
}


def feature_icon(key: str) -> str:
    return FEATURE_ICONS.get(str(key), "🐾")


def category_icon(category: str) -> str:
    return CATEGORY_ICONS.get(str(category), "🐾")


def category_accent(category: str) -> str:
    return CATEGORY_ACCENTS.get(str(category), "#E7EEE9")


__all__ = [
    "CATEGORY_ACCENTS",
    "CATEGORY_ICONS",
    "FEATURE_ICONS",
    "category_accent",
    "category_icon",
    "feature_icon",
]
