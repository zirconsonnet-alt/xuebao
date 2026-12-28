"""雪豹 bot 全局成就定义、持久化与通用解锁。"""

from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
import sqlite3
import threading


ACHIEVEMENT_DB_PATH = Path("data") / "achievements" / "achievements.db"


@dataclass(frozen=True, slots=True)
class AchievementRarity:
    key: str
    name: str
    points: int
    order: int


COMMON = AchievementRarity("common", "普通", 5, 1)
RARE = AchievementRarity("rare", "稀有", 10, 2)
EPIC = AchievementRarity("epic", "史诗", 20, 3)
LEGENDARY = AchievementRarity("legendary", "传说", 40, 4)
ACHIEVEMENT_RARITIES = {
    rarity.key: rarity
    for rarity in (COMMON, RARE, EPIC, LEGENDARY)
}


@dataclass(frozen=True, slots=True)
class Achievement:
    achievement_id: str
    name: str
    description: str
    category: str
    hidden: bool = False
    counter_key: str = ''
    threshold: int = 0

    @property
    def title(self) -> str:
        return self.name

    @property
    def rarity(self) -> AchievementRarity:
        return ACHIEVEMENT_RARITY_BY_ID.get(
            self.achievement_id,
            COMMON,
        )

    @property
    def reward_points(self) -> int:
        return self.rarity.points


@dataclass(frozen=True, slots=True)
class AchievementUnlock:
    user_id: int
    achievement: Achievement
    game_id: str = ''
    reward_points: int = 0


ACHIEVEMENTS = (
    Achievement('snow_leopard_friend', '雪豹之友', '首次和雪豹正常交流。', '互动', counter_key='chat_count', threshold=1),
    Achievement('frequent_chat_10', '常来常往', '与雪豹正常交流 10 次。', '互动', counter_key='chat_count', threshold=10),
    Achievement('frequent_chat_100', '老朋友', '与雪豹正常交流 100 次。', '互动', counter_key='chat_count', threshold=100),
    Achievement('first_game', '初入豹群', '完成第一局雪豹 bot 游戏。', '里程碑', counter_key='games_total', threshold=1),
    Achievement('game_veteran_10', '身经十战', '累计完成 10 局雪豹 bot 游戏。', '里程碑', counter_key='games_total', threshold=10),
    Achievement('game_veteran_50', '身经百战', '累计完成 50 局雪豹 bot 游戏。', '里程碑', counter_key='games_total', threshold=50),
    Achievement('first_win', '首胜', '取得第一局雪豹 bot 游戏胜利。', '里程碑', counter_key='games_won', threshold=1),
    Achievement('winner_10', '十胜', '累计取得 10 局雪豹 bot 游戏胜利。', '里程碑', counter_key='games_won', threshold=10),
    Achievement('all_games_once', '四艺俱全', '狼人杀、24 点、海龟汤和谁是卧底各完成一局。', '里程碑'),
    Achievement('math24_first_win', '灵光一现', '首次完成一道 24 点。', '24点', counter_key='game_math24_wins', threshold=1),
    Achievement('math24_winner_10', '算无遗策', '累计完成 10 道 24 点。', '24点', counter_key='game_math24_wins', threshold=10),
    Achievement('math24_marathon', '24点之王', '完成一次 24 点十连战。', '24点'),
    Achievement('turtle_soup_first_win', '破雾者', '首次猜中海龟汤。', '海龟汤', counter_key='game_turtle_soup_wins', threshold=1),
    Achievement('turtle_soup_winner_5', '真相猎手', '累计猜中 5 次海龟汤。', '海龟汤', counter_key='game_turtle_soup_wins', threshold=5),
    Achievement('turtle_soup_host', '设汤人', '首次主持一局真人海龟汤。', '海龟汤'),
    Achievement('spy_first_win', '初露锋芒', '首次在谁是卧底中获胜。', '谁是卧底', counter_key='game_who_is_spy_wins', threshold=1),
    Achievement('spy_winner_5', '洞察者', '累计在谁是卧底中获胜 5 次。', '谁是卧底', counter_key='game_who_is_spy_wins', threshold=5),
    Achievement('spy_win_as_spy', '潜伏成功', '以卧底身份取得胜利。', '谁是卧底'),
    Achievement('spy_win_as_civilian', '火眼金睛', '以平民身份取得胜利。', '谁是卧底'),
    Achievement('wolf_night_hunter', '暗夜猎手', '单局以狼人身份成功击杀两名神职。', '狼人杀'),
    Achievement('wolf_perfect_hidden', '完美潜伏', '以狼人身份获胜且整局未被放逐。', '狼人杀'),
    Achievement('wolf_last_wolf', '最后一狼', '成为唯一存活狼人并取得胜利。', '狼人杀'),
    Achievement('wolf_precise_silence', '精准封口', '夜间成功击杀预言家、女巫、猎人、骑士或守卫。', '狼人杀'),
    Achievement('white_wolf_king_bomb', '王炸', '白狼王自爆带走敌对神职并取得胜利。', '狼人杀'),
    Achievement('seer_double_wolf', '洞穿黑暗', '单局查验到两名狼人。', '狼人杀'),
    Achievement('seer_lock_wolf', '首验锁狼', '查验出的狼人被白天放逐且好人获胜。', '狼人杀'),
    Achievement('witch_double_hit', '双药皆中', '单局救到好人并毒中狼人。', '狼人杀'),
    Achievement('witch_self_save', '首夜自救', '首夜被狼刀后使用解药救下自己。', '狼人杀'),
    Achievement('hunter_shot_wolf', '枪响狼倒', '出局后使用肘击淘汰狼人。', '狼人杀'),
    Achievement('rider_duel_wolf', '一剑封喉', '使用骑士决斗成功淘汰狼人。', '狼人杀'),
    Achievement('guard_twice', '铜墙铁壁', '单局成功阻止两次狼刀。', '狼人杀'),
    Achievement('werewolf_key_vote', '关键一票', '参与放逐狼人并取得胜利。', '狼人杀'),
    Achievement('nerd_reveal_win', '绝境翻牌', '白痴翻牌留场后所属阵营获胜。', '狼人杀'),
    Achievement('explorer_self_save_win', '死里逃生', '寻宝士成功自救后所属阵营获胜。', '狼人杀'),
    Achievement('friendly_fire', '痛击队友', '使用猎人技能肘击同阵营玩家。', '节目效果', hidden=True),
    Achievement('milk_poison', '毒奶现场', '使用女巫毒药毒中同阵营玩家。', '节目效果', hidden=True),
    Achievement('save_enemy', '一药两命', '使用女巫解药救下敌对阵营玩家。', '节目效果', hidden=True),
    Achievement('friendly_exile', '友军之围', '参与放逐同阵营玩家。', '节目效果', hidden=True),
)

ACHIEVEMENT_RARITY_BY_ID = {
    'snow_leopard_friend': COMMON,
    'frequent_chat_10': COMMON,
    'frequent_chat_100': EPIC,
    'first_game': COMMON,
    'game_veteran_10': RARE,
    'game_veteran_50': EPIC,
    'first_win': COMMON,
    'winner_10': RARE,
    'all_games_once': LEGENDARY,
    'math24_first_win': COMMON,
    'math24_winner_10': RARE,
    'math24_marathon': LEGENDARY,
    'turtle_soup_first_win': COMMON,
    'turtle_soup_winner_5': RARE,
    'turtle_soup_host': RARE,
    'spy_first_win': COMMON,
    'spy_winner_5': RARE,
    'spy_win_as_spy': RARE,
    'spy_win_as_civilian': RARE,
    'wolf_night_hunter': RARE,
    'wolf_perfect_hidden': LEGENDARY,
    'wolf_last_wolf': EPIC,
    'wolf_precise_silence': RARE,
    'white_wolf_king_bomb': LEGENDARY,
    'seer_double_wolf': EPIC,
    'seer_lock_wolf': RARE,
    'witch_double_hit': EPIC,
    'witch_self_save': RARE,
    'hunter_shot_wolf': RARE,
    'rider_duel_wolf': RARE,
    'guard_twice': EPIC,
    'werewolf_key_vote': COMMON,
    'nerd_reveal_win': RARE,
    'explorer_self_save_win': RARE,
    'friendly_fire': RARE,
    'milk_poison': RARE,
    'save_enemy': RARE,
    'friendly_exile': COMMON,
}

ACHIEVEMENTS_BY_ID = {
    achievement.achievement_id: achievement
    for achievement in ACHIEVEMENTS
}
ACHIEVEMENTS_BY_TITLE = {
    achievement.title: achievement
    for achievement in ACHIEVEMENTS
}


class AchievementStore:
    def __init__(self, db_path=None):
        self.path = Path(db_path or ACHIEVEMENT_DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path, timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute('PRAGMA journal_mode = WAL')
        self.conn.execute('PRAGMA busy_timeout = 10000')
        self.lock = threading.RLock()
        with self.conn:
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS achievement_progress (
                    user_id INTEGER NOT NULL,
                    counter_key TEXT NOT NULL,
                    value INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (user_id, counter_key)
                )
                """
            )
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS achievement_unlocks (
                    user_id INTEGER NOT NULL,
                    achievement_id TEXT NOT NULL,
                    unlocked_at TEXT NOT NULL,
                    game_id TEXT NOT NULL DEFAULT '',
                    reward_group_id INTEGER,
                    reward_points INTEGER NOT NULL DEFAULT 0,
                    reward_status TEXT NOT NULL DEFAULT 'legacy',
                    PRIMARY KEY (user_id, achievement_id)
                )
                """
            )
            columns = {
                str(row[1])
                for row in self.conn.execute(
                    "PRAGMA table_info(achievement_unlocks)"
                ).fetchall()
            }
            if "reward_group_id" not in columns:
                self.conn.execute(
                    "ALTER TABLE achievement_unlocks "
                    "ADD COLUMN reward_group_id INTEGER"
                )
            if "reward_points" not in columns:
                self.conn.execute(
                    "ALTER TABLE achievement_unlocks "
                    "ADD COLUMN reward_points INTEGER NOT NULL DEFAULT 0"
                )
            if "reward_status" not in columns:
                self.conn.execute(
                    "ALTER TABLE achievement_unlocks "
                    "ADD COLUMN reward_status TEXT NOT NULL DEFAULT 'legacy'"
                )

    def get_progress(self, user_id: int, counter_key: str) -> int:
        row = self.conn.execute(
            """
            SELECT value FROM achievement_progress
            WHERE user_id=? AND counter_key=?
            """,
            (int(user_id), str(counter_key)),
        ).fetchone()
        return int(row['value']) if row else 0

    def increment_progress(self, user_id: int, counter_key: str, amount=1) -> int:
        with self.lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO achievement_progress (
                    user_id, counter_key, value
                ) VALUES (?, ?, ?)
                ON CONFLICT(user_id, counter_key) DO UPDATE SET
                    value=value+excluded.value
                """,
                (int(user_id), str(counter_key), int(amount)),
            )
        return self.get_progress(user_id, counter_key)

    def has_unlock(self, user_id: int, achievement_id: str) -> bool:
        row = self.conn.execute(
            """
            SELECT 1 FROM achievement_unlocks
            WHERE user_id=? AND achievement_id=?
            """,
            (int(user_id), str(achievement_id)),
        ).fetchone()
        return row is not None

    def unlock(
        self,
        user_id: int,
        achievement_id: str,
        *,
        game_id='',
        unlocked_at=None,
        reward_group_id=None,
    ) -> bool:
        timestamp = unlocked_at or datetime.now().astimezone().isoformat()
        achievement = ACHIEVEMENTS_BY_ID.get(str(achievement_id))
        reward_points = (
            achievement.reward_points
            if achievement is not None and reward_group_id
            else 0
        )
        reward_status = (
            'pending'
            if reward_points
            else ('no_group' if achievement is not None else 'unknown')
        )
        with self.lock, self.conn:
            cursor = self.conn.execute(
                """
                INSERT OR IGNORE INTO achievement_unlocks (
                    user_id, achievement_id, unlocked_at, game_id,
                    reward_group_id, reward_points, reward_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(user_id),
                    str(achievement_id),
                    str(timestamp),
                    str(game_id),
                    int(reward_group_id) if reward_group_id else None,
                    reward_points,
                    reward_status,
                ),
            )
        return cursor.rowcount > 0

    def mark_reward_paid(self, user_id: int, achievement_id: str) -> None:
        with self.lock, self.conn:
            self.conn.execute(
                """
                UPDATE achievement_unlocks
                SET reward_status='paid'
                WHERE user_id=? AND achievement_id=?
                """,
                (int(user_id), str(achievement_id)),
            )

    def list_unlocked_ids(self, user_id: int) -> list[str]:
        rows = self.conn.execute(
            """
            SELECT achievement_id FROM achievement_unlocks
            WHERE user_id=?
            ORDER BY unlocked_at, achievement_id
            """,
            (int(user_id),),
        ).fetchall()
        return [str(row['achievement_id']) for row in rows]

    def close(self):
        self.conn.close()


def achievement_by_title(title: str) -> Achievement | None:
    return ACHIEVEMENTS_BY_TITLE.get(str(title or '').strip())


def has_achievement(user_id: int, achievement_id: str) -> bool:
    store = None
    try:
        store = AchievementStore()
        return store.has_unlock(user_id, achievement_id)
    except Exception:
        return False
    finally:
        if store is not None:
            store.close()


def has_achievement_title(user_id: int, title: str) -> bool:
    achievement = achievement_by_title(title)
    return (
        achievement is not None
        and has_achievement(user_id, achievement.achievement_id)
    )


def _award_unlock_rewards(store, unlocks, group_id):
    if not group_id or not unlocks:
        return unlocks
    try:
        from src.services.registry import service_manager

        group = service_manager.get_group(int(group_id))
        db = group.db
    except Exception:
        return unlocks
    awarded = []
    for unlock in unlocks:
        points = unlock.achievement.reward_points
        if points <= 0:
            awarded.append(unlock)
            continue
        idempotency_key = (
            f"achievement_reward:{int(group_id)}:"
            f"{int(unlock.user_id)}:{unlock.achievement.achievement_id}"
        )
        try:
            inserted = db.insert_ledger(
                user_id=int(unlock.user_id),
                currency='points',
                delta=points,
                reason='achievement_reward',
                ref_type='achievement',
                ref_id=unlock.achievement.achievement_id,
                idempotency_key=idempotency_key,
            )
            existing = None if inserted else db.get_ledger_entry(
                idempotency_key=idempotency_key
            )
            if inserted or existing is not None:
                store.mark_reward_paid(
                    unlock.user_id,
                    unlock.achievement.achievement_id,
                )
                awarded.append(replace(
                    unlock,
                    reward_points=points,
                ))
            else:
                awarded.append(unlock)
        except Exception:
            awarded.append(unlock)
    return awarded


def _unlock_counter_achievements(
    store: AchievementStore,
    user_id: int,
    counter_key: str,
    *,
    game_id='',
    group_id=None,
):
    progress = store.get_progress(user_id, counter_key)
    unlocks = []
    for achievement in ACHIEVEMENTS:
        if achievement.counter_key != counter_key:
            continue
        if progress < achievement.threshold:
            continue
        if store.unlock(
            user_id,
            achievement.achievement_id,
            game_id=game_id,
            reward_group_id=group_id,
        ):
            unlocks.append(AchievementUnlock(user_id, achievement, game_id))
    return unlocks


def record_counter(
    user_id: int,
    counter_key: str,
    amount=1,
    *,
    game_id='',
    group_id=None,
):
    store = None
    try:
        store = AchievementStore()
        store.increment_progress(user_id, counter_key, amount)
        unlocks = _unlock_counter_achievements(
            store,
            user_id,
            counter_key,
            game_id=game_id,
            group_id=group_id,
        )
        return _award_unlock_rewards(store, unlocks, group_id)
    except Exception:
        return []
    finally:
        if store is not None:
            store.close()


def record_specific_achievement(
    user_id: int,
    achievement_id: str,
    *,
    game_id='',
    group_id=None,
):
    achievement = ACHIEVEMENTS_BY_ID.get(achievement_id)
    if achievement is None:
        return None
    store = None
    try:
        store = AchievementStore()
        if store.unlock(
            user_id,
            achievement_id,
            game_id=game_id,
            reward_group_id=group_id,
        ):
            unlock = AchievementUnlock(user_id, achievement, game_id)
            return _award_unlock_rewards(
                store,
                [unlock],
                group_id,
            )[0]
        return None
    except Exception:
        return None
    finally:
        if store is not None:
            store.close()


def record_chat_interaction(user_id: int, *, group_id=None):
    return record_counter(
        user_id,
        'chat_count',
        group_id=group_id,
    )


def record_game_result(
    user_id: int,
    game: str,
    *,
    won=False,
    game_id='',
    specific_achievement_ids=(),
    group_id=None,
):
    store = None
    unlocks = []
    try:
        store = AchievementStore()
        counters = [
            ('games_total', 1),
            (f'game_{game}_plays', 1),
        ]
        if won:
            counters.extend([
                ('games_won', 1),
                (f'game_{game}_wins', 1),
            ])
        for counter_key, amount in counters:
            store.increment_progress(user_id, counter_key, amount)
            unlocks.extend(_unlock_counter_achievements(
                store,
                user_id,
                counter_key,
                game_id=game_id,
                group_id=group_id,
            ))

        required_games = ('werewolf', 'math24', 'turtle_soup', 'who_is_spy')
        if all(store.get_progress(user_id, f'game_{name}_plays') > 0 for name in required_games):
            if store.unlock(
                user_id,
                'all_games_once',
                game_id=game_id,
                reward_group_id=group_id,
            ):
                unlocks.append(AchievementUnlock(
                    user_id,
                    ACHIEVEMENTS_BY_ID['all_games_once'],
                    game_id,
                ))

        for achievement_id in specific_achievement_ids:
            achievement = ACHIEVEMENTS_BY_ID.get(achievement_id)
            if achievement is None:
                continue
            if store.unlock(
                user_id,
                achievement_id,
                game_id=game_id,
                reward_group_id=group_id,
            ):
                unlocks.append(AchievementUnlock(
                    user_id,
                    achievement,
                    game_id,
                ))
        unlocks = _award_unlock_rewards(store, unlocks, group_id)
    except Exception:
        return []
    finally:
        if store is not None:
            store.close()
    return unlocks


def _normalize_unlocks(unlocks):
    normalized = []
    for item in unlocks or []:
        if isinstance(item, AchievementUnlock):
            normalized.append(item)
        elif isinstance(item, tuple) and len(item) == 2:
            player, achievement = item
            normalized.append(AchievementUnlock(
                int(getattr(player, 'id', 0) or 0),
                achievement,
            ))
    return normalized


def format_new_achievements(unlocks, display_names=None) -> str:
    unlocks = _normalize_unlocks(unlocks)
    if not unlocks:
        return ''
    display_names = display_names or {}
    grouped = {}
    for unlock in unlocks:
        name = display_names.get(unlock.user_id) or str(unlock.user_id)
        rarity = unlock.achievement.rarity.name
        label = f'{unlock.achievement.name}（{rarity}'
        if unlock.reward_points:
            label += f'，+{unlock.reward_points}积分'
        label += '）'
        grouped.setdefault(name, []).append(label)
    return (
        '🏆 新成就\n'
        + '\n'.join(
            f'{name}：' + '、'.join(names)
            for name, names in grouped.items()
        )
    )


def format_achievement_profile(user_id: int, display_name='') -> str:
    store = AchievementStore()
    try:
        unlocked_ids = set(store.list_unlocked_ids(user_id))
        counter_values = {
            key: store.get_progress(user_id, key)
            for key in (
                'chat_count', 'games_total', 'games_won',
                'game_math24_wins',
                'game_turtle_soup_wins',
                'game_who_is_spy_wins',
            )
        }
    finally:
        store.close()

    unlocked = [
        achievement for achievement in ACHIEVEMENTS
        if achievement.achievement_id in unlocked_ids
    ]
    header = '🏆 雪豹成就' + (f' · {display_name}' if display_name else '')
    lines = [
        header,
        f'已解锁：{len(unlocked)}/{len(ACHIEVEMENTS)}',
        f'交流：{counter_values["chat_count"]} 次；游戏：{counter_values["games_total"]} 局；胜场：{counter_values["games_won"]}',
        (
            f'24点：{counter_values["game_math24_wins"]}；'
            f'海龟汤：{counter_values["game_turtle_soup_wins"]}；'
            f'谁是卧底：{counter_values["game_who_is_spy_wins"]}'
        ),
    ]
    if unlocked:
        lines.append(
            '已获得：'
            + '、'.join(
                f'{item.name}（{item.rarity.name}）'
                for item in unlocked
            )
        )
    else:
        lines.append('已获得：暂无')
    lines.append('佩戴：/佩戴成就 成就名；卸下：/卸下成就')
    return '\n'.join(lines)


__all__ = [
    'ACHIEVEMENTS',
    'ACHIEVEMENTS_BY_ID',
    'ACHIEVEMENT_RARITIES',
    'ACHIEVEMENT_RARITY_BY_ID',
    'ACHIEVEMENT_DB_PATH',
    'Achievement',
    'AchievementRarity',
    'AchievementStore',
    'AchievementUnlock',
    'achievement_by_title',
    'format_achievement_profile',
    'format_new_achievements',
    'has_achievement',
    'has_achievement_title',
    'record_chat_interaction',
    'record_counter',
    'record_game_result',
    'record_specific_achievement',
]
