"""本地 Pillow 个人中心与成就中心图片。"""

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import sqlite3

from PIL import Image, ImageDraw, ImageFont

from src.support.achievements import ACHIEVEMENTS, ACHIEVEMENTS_BY_ID, AchievementStore
from src.support.affinity import affinity_level
from src.support.economy_rewards import get_game_reward_usage
from src.support.reputation import REPUTATION_MAX, reputation_title
from src.support.timezone import BOT_TIMEZONE
from src.services.game_records import build_recent_game_context
from src.vendors.nonebot_plugin_farm._vendor.farm_core import Identity
from src.vendors.nonebot_plugin_farm._vendor.farm_core.domain import level_for


FONT_PATH = Path("src/vendors/nonebot_plugin_wordcloud/SourceHanSans.otf")
FARM_DB_PATH = Path("data/farm/farm.sqlite3")
WIDTH = 960
HEIGHT = 1160
HEADER_INSET = 64

HEADER = "#173F3B"
INK = "#20312D"
MUTED = "#66766F"
GREEN = "#2E6B57"
AMBER = "#C78A28"
ROSE = "#B95D67"
PAPER = "#F4F7F5"


@dataclass(frozen=True)
class PersonalCenterData:
    user_id: int
    display_name: str
    points: int
    affinity_score: int
    affinity_name: str
    achievement_unlocked: int
    achievement_total: int
    games_total: int
    games_won: int
    chat_count: int
    signed_today: bool
    reputation: int = 0
    reputation_title: str = "◇ 普通群友"
    sign_in_awarded: int = 0
    sign_in_base: int = 0
    sign_in_percent: int = 100
    game_reward_used: int = 0
    game_reward_limit: int = 15
    farm: dict = field(default_factory=dict)
    recent_achievements: tuple = ()
    recent_game: dict = field(default_factory=dict)

    @property
    def greeting_period(self):
        hour = datetime.now(BOT_TIMEZONE).hour
        if 5 <= hour < 11:
            return "早上好"
        if 11 <= hour < 14:
            return "中午好"
        if 14 <= hour < 18:
            return "下午好"
        return "晚上好"


@lru_cache(maxsize=32)
def _font(size):
    return ImageFont.truetype(str(FONT_PATH), size=size)


def _text(draw, xy, value, size, fill, anchor=None):
    draw.text(xy, str(value), font=_font(size), fill=fill, anchor=anchor)


def _line(draw, xy, fill="#D9E1DC", width=2):
    draw.line(xy, fill=fill, width=width)


def _achievement_data(user_id):
    store = AchievementStore()
    try:
        unlocked_ids = store.list_unlocked_ids(user_id)
        counters = {
            key: store.get_progress(user_id, key)
            for key in (
                "chat_count",
                "games_total",
                "games_won",
            )
        }
    finally:
        store.close()
    unlocked_set = set(unlocked_ids)
    recent = tuple(
        ACHIEVEMENTS_BY_ID[item]
        for item in unlocked_ids[-4:]
        if item in ACHIEVEMENTS_BY_ID
    )
    category_counts = {}
    for achievement in ACHIEVEMENTS:
        category = achievement.category
        total, unlocked = category_counts.get(category, (0, 0))
        category_counts[category] = (
            total + 1,
            unlocked + int(achievement.achievement_id in unlocked_set),
        )
    return {
        "unlocked_ids": unlocked_set,
        "unlocked_count": len(unlocked_set),
        "recent": recent,
        "counters": counters,
        "categories": category_counts,
    }


def _read_farm(*, self_id, group_id, user_id, now):
    if not FARM_DB_PATH.is_file():
        return {}
    identity = Identity(
        "xuebao",
        f"{self_id}:{group_id}",
        "qq",
        str(user_id),
    ).key
    try:
        connection = sqlite3.connect(
            FARM_DB_PATH.resolve().as_uri() + "?mode=ro",
            uri=True,
            timeout=2,
        )
        connection.row_factory = sqlite3.Row
        try:
            account = connection.execute(
                "SELECT point, experience FROM accounts WHERE identity=?",
                (identity,),
            ).fetchone()
            if account is None:
                return {}
            plots = connection.execute(
                "SELECT plant, mature_at, harvest_count FROM plots WHERE identity=?",
                (identity,),
            ).fetchall()
        finally:
            connection.close()
    except Exception:
        return {}
    planted = sum(1 for row in plots if row["plant"])
    mature = sum(
        1
        for row in plots
        if row["plant"]
        and row["mature_at"] is not None
        and int(row["mature_at"]) <= int(now)
    )
    return {
        "registered": True,
        "level": level_for(int(account["experience"] or 0)),
        "coins": int(account["point"] or 0),
        "plots": len(plots),
        "planted": planted,
        "mature": mature,
        "growing": max(0, planted - mature),
    }


def collect_personal_center_data(
    *,
    group,
    user_id,
    display_name,
    sign_in_result=None,
    now=None,
):
    current = now or datetime.now(BOT_TIMEZONE)
    affinity_score = group.db.get_affinity_score(user_id=user_id)
    reputation = group.db.get_balance(
        user_id=user_id,
        currency="honor",
    )
    achievements = _achievement_data(user_id)
    usage = get_game_reward_usage(
        bot_id=str(group.self_id),
        user_id=user_id,
    )
    recent_games = build_recent_game_context(
        bot_id=str(group.self_id),
        group_id=group.group_id,
        limit=1,
    )
    signed_today = (
        sign_in_result.signed_in
        if sign_in_result is not None
        else group.db.has_sign_in(
            user_id=user_id,
            sign_date=current.date().isoformat(),
        )
    )
    return PersonalCenterData(
        user_id=int(user_id),
        display_name=str(display_name or user_id),
        points=group.db.get_balance(user_id=user_id, currency="points"),
        affinity_score=affinity_score,
        affinity_name=affinity_level(affinity_score).name,
        reputation=int(reputation),
        reputation_title=reputation_title(reputation),
        achievement_unlocked=achievements["unlocked_count"],
        achievement_total=len(ACHIEVEMENTS),
        games_total=achievements["counters"]["games_total"],
        games_won=achievements["counters"]["games_won"],
        chat_count=achievements["counters"]["chat_count"],
        signed_today=signed_today,
        sign_in_awarded=int(getattr(sign_in_result, "awarded_points", 0) or 0),
        sign_in_base=int(getattr(sign_in_result, "base_points", 0) or 0),
        sign_in_percent=int(getattr(sign_in_result, "sign_in_percent", 100) or 100),
        game_reward_used=int(usage["five_game_total"]),
        game_reward_limit=15,
        farm=_read_farm(
            self_id=group.self_id,
            group_id=group.group_id,
            user_id=user_id,
            now=current.timestamp(),
        ),
        recent_achievements=achievements["recent"],
        recent_game=recent_games[0] if recent_games else {},
    )


def render_personal_center(data):
    image = Image.new("RGB", (WIDTH, HEIGHT), PAPER)
    draw = ImageDraw.Draw(image)
    now = datetime.now(BOT_TIMEZONE)

    draw.rectangle((0, 0, WIDTH, 250), fill=HEADER)
    draw.ellipse((64, 56, 184, 176), fill="#E8D7AF")
    draw.ellipse((76, 68, 172, 164), outline="#C7A865", width=3)
    _text(draw, (124, 116), "豹", 54, HEADER, anchor="mm")
    _text(draw, (214, 58), f"{data.greeting_period}，{data.display_name}", 40, "#FFFDF8")
    _text(draw, (214, 116), "本群个人中心", 24, "#C8DDD5")
    draw.rounded_rectangle((214, 160, 382, 202), radius=7, fill="#25534D")
    draw.ellipse((230, 175, 240, 185), fill="#F1C66D")
    _text(
        draw,
        (250, 168),
        f"{data.affinity_name} · {data.affinity_score}",
        21,
        "#F6E8C4",
    )
    draw.rounded_rectangle((400, 160, 656, 202), radius=7, fill="#4C4032")
    _text(
        draw,
        (424, 168),
        f"{data.reputation_title} · {data.reputation}",
        21,
        "#F4DFAE",
    )
    right_edge = WIDTH - HEADER_INSET
    _text(draw, (right_edge, 58), now.strftime("%H:%M"), 28, "#DDEBE5", anchor="ra")
    _text(
        draw,
        (right_edge, 98),
        now.strftime("%m月%d日"),
        20,
        "#AFCBC1",
        anchor="ra",
    )
    _text(draw, (right_edge, 176), "个人中心", 25, "#E8D7AF", anchor="ra")

    summary_top = 286
    summary_bottom = 420
    _line(draw, (32, summary_bottom, 928, summary_bottom))
    for x in (270, 500, 730):
        _line(draw, (x, summary_top, x, summary_bottom - 22), "#DCE4DF", 2)
    for x, value, label, color in (
        (54, str(data.points), "雪豹积分", GREEN),
        (298, f"{data.reputation} / {REPUTATION_MAX}", "群声望", AMBER),
        (528, str(data.affinity_score), "本群好感度", ROSE),
        (760, f"{data.achievement_unlocked} / {data.achievement_total}", "已解锁成就", INK),
    ):
        _text(draw, (x, 302), value, 38, color)
        _text(draw, (x, 354), label, 21, MUTED)

    _text(draw, (40, 458), "今日概览", 30, INK)
    _text(draw, (918, 466), "北京时间", 18, MUTED, anchor="ra")
    _line(draw, (40, 505, 918, 505), "#DCE4DF", 2)
    if data.sign_in_awarded:
        sign_value = f"+{data.sign_in_awarded}"
        sign_detail = f"基础 {data.sign_in_base} × {data.sign_in_percent}%"
    elif data.signed_today:
        sign_value = "已完成"
        sign_detail = "今日签到已入账"
    else:
        sign_value = "可签到"
        sign_detail = "输入序号 1 领取"
    for x, label, value, detail, color in (
        (40, "签到", sign_value, sign_detail, GREEN),
        (330, "游戏奖励", f"{data.game_reward_used} / {data.game_reward_limit}", "每日共享额度", AMBER),
        (620, "群内交流", str(data.chat_count), "累计有效交流", ROSE),
    ):
        _text(draw, (x, 530), label, 21, MUTED)
        _text(draw, (x, 566), value, 34, color)
        _text(draw, (x, 612), detail, 18, MUTED)
        if x < 620:
            _line(draw, (x + 260, 535, x + 260, 640), "#E1E7E3", 2)

    _text(draw, (40, 690), "农场", 30, INK)
    farm = data.farm
    _text(
        draw,
        (918, 697),
        f"第 {farm.get('level')} 级" if farm else "未开通",
        20,
        GREEN if farm else MUTED,
        anchor="ra",
    )
    _line(draw, (40, 737, 918, 737), "#DCE4DF", 2)
    farm_values = (
        (
            (40, farm.get("plots", 0), "已开垦地块", INK),
            (220, farm.get("coins", 0), "农场币", AMBER),
            (380, farm.get("mature", 0), "成熟作物", GREEN),
            (500, farm.get("growing", 0), "生长中", ROSE),
        )
        if farm
        else (
            (40, "尚未", "开通农场", MUTED),
            (220, "-", "农场币", MUTED),
            (380, "-", "成熟作物", MUTED),
            (500, "-", "生长中", MUTED),
        )
    )
    for x, value, label, color in farm_values:
        _text(draw, (x, 764), str(value), 34, color)
        _text(draw, (x, 810), label, 19, MUTED)
    plot_colors = []
    if farm:
        plot_colors = ["#D7BE72"] * min(3, farm.get("mature", 0))
        plot_colors += ["#B7D3B1"] * min(3, farm.get("growing", 0))
    plot_colors = (plot_colors + ["#DCE5D7"] * 6)[:6]
    for index, color in enumerate(plot_colors):
        x = 650 + (index % 3) * 82
        y = 758 + (index // 3) * 62
        draw.rounded_rectangle((x, y, x + 68, y + 48), radius=5, fill=color)
    _text(draw, (650, 885), "黄：成熟 · 绿：生长 · 灰：空闲", 17, MUTED)

    _line(draw, (40, 934, 918, 934), "#DCE4DF", 2)
    _text(draw, (40, 964), "最近成就", 23, MUTED)
    if data.recent_achievements:
        x = 40
        for achievement in data.recent_achievements[:3]:
            _text(draw, (x, 1002), achievement.name, 25, INK)
            x += max(118, len(achievement.name) * 27)
    else:
        _text(draw, (40, 1002), "暂无", 25, MUTED)
    _line(draw, (470, 956, 470, 1068), "#DCE4DF", 2)
    _text(draw, (505, 964), "最近对局", 23, MUTED)
    recent_game = data.recent_game
    if recent_game:
        _text(
            draw,
            (505, 1002),
            f"{recent_game.get('game', '游戏')} · {recent_game.get('mode') or '未知模式'} · "
            f"{recent_game.get('player_count') or '-'} 人",
            24,
            INK,
        )
        winner = (recent_game.get("result") or {}).get("winner") or "已结束"
        _text(draw, (505, 1040), f"{winner} · 本群已完成对局", 19, MUTED)
    else:
        _text(draw, (505, 1002), "最近 24 小时暂无记录", 22, MUTED)

    footer_y = 1090
    draw.rectangle((32, footer_y, 928, 1128), fill="#E7EEE9")
    entries = [(54, "1", "签到"), (210, "2", "我的农场"), (390, "3", "成就中心")]
    for x, index, label in entries:
        _text(draw, (x, 1096), index, 21, GREEN)
        _text(draw, (x + 24, 1096), label, 21, GREEN)
        if label == "签到" and data.signed_today:
            width = draw.textlength(label, font=_font(21))
            draw.line((x + 24, 1118, x + 24 + width, 1118), fill=GREEN, width=2)
    _text(draw, (918, 1096), "输入序号选择", 18, MUTED, anchor="ra")

    output = BytesIO()
    image.save(output, "JPEG", quality=86, optimize=True)
    return output.getvalue()


def render_achievement_center(*, user_id, display_name, choices=None):
    data = _achievement_data(user_id)
    width, height = 920, 1220
    image = Image.new("RGB", (width, height), "#F7F5EE")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, width, 230), fill="#42362A")
    _text(draw, (52, 54), "成就中心", 46, "#FFF8E8")
    _text(draw, (54, 120), f"{display_name} · 本群个人荣誉", 24, "#D8CBB7")
    percent = round(data["unlocked_count"] * 100 / max(1, len(ACHIEVEMENTS)))
    _text(draw, (858, 54), f"{percent}%", 54, "#F0C76E", anchor="ra")
    _text(
        draw,
        (858, 126),
        f"已解锁 {data['unlocked_count']} / {len(ACHIEVEMENTS)}",
        23,
        "#D8CBB7",
        anchor="ra",
    )

    y = 276
    _text(draw, (48, y), "分类进度", 30, INK)
    _line(draw, (48, y + 44, 872, y + 44), "#DDD8CB", 2)
    y += 70
    for category, (total, unlocked) in data["categories"].items():
        _text(draw, (48, y), category, 23, INK)
        _text(draw, (872, y), f"{unlocked}/{total}", 22, MUTED, anchor="ra")
        bar_y = y + 36
        draw.rounded_rectangle((48, bar_y, 872, bar_y + 12), radius=4, fill="#E3E1D7")
        progress = round(824 * unlocked / max(1, total))
        if progress:
            draw.rounded_rectangle(
                (48, bar_y, 48 + progress, bar_y + 12),
                radius=4,
                fill=AMBER if unlocked < total else GREEN,
            )
        y += 76

    y += 8
    _text(draw, (48, y), "最近获得", 30, INK)
    _line(draw, (48, y + 44, 872, y + 44), "#DDD8CB", 2)
    y += 70
    if data["recent"]:
        for achievement in reversed(data["recent"]):
            if choices is not None:
                choices.append(achievement.title)
            draw.ellipse((50, y + 8, 66, y + 24), fill=AMBER)
            _text(draw, (82, y), achievement.name, 25, INK)
            _text(
                draw,
                (872, y + 2),
                f"{achievement.rarity.name} · +{achievement.reward_points}积分",
                20,
                MUTED,
                anchor="ra",
            )
            y += 48
    else:
        _text(draw, (48, y), "暂无已解锁成就", 24, MUTED)

    draw.rectangle((32, height - 74, width - 32, height - 28), fill="#ECE8DD")
    _text(draw, (52, height - 64), "可以说“戴上第二个”或指定成就名", 19, MUTED)
    _text(draw, (width - 52, height - 64), "佩戴前需确认", 19, MUTED, anchor="ra")
    output = BytesIO()
    image.save(output, "JPEG", quality=86, optimize=True)
    return output.getvalue()


__all__ = [
    "PersonalCenterData",
    "collect_personal_center_data",
    "render_achievement_center",
    "render_personal_center",
]
