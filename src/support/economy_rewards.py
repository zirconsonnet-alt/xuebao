"""跨群游戏胜利奖励的持久额度与幂等结算。"""

import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Optional

from src.support.db import GroupDatabase
from src.support.timezone import BOT_TIMEZONE


GAME_REWARDS = {
    "math24": {"game_limit": 3, "win_amount": 1, "label": "24 点"},
    "turtle_soup": {"game_limit": 6, "win_amount": 3, "label": "海龟汤"},
    "werewolf": {"game_limit": 6, "win_amount": 3, "label": "雪豹杀"},
    "who_is_spy": {"game_limit": 4, "win_amount": 2, "label": "谁是卧底"},
    "logic_bingo": {"game_limit": 12, "win_amount": 6, "label": "逻辑 Bingo"},
}
FIVE_GAME_DAILY_LIMIT = 15


class GameRewardCoordinator:
    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        group_db_factory: Optional[Callable[[int], GroupDatabase]] = None,
        clock: Optional[Callable[[], float]] = None,
    ):
        self.db_path = Path(db_path or Path("data") / "economy" / "game_rewards.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.lock = threading.RLock()
        self.group_db_factory = group_db_factory or GroupDatabase
        self.clock = clock or time.time
        self._create_tables()

    def _create_tables(self):
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS game_reward_settlements (
                    settlement_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bot_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    reward_date TEXT NOT NULL,
                    game TEXT NOT NULL,
                    event_id TEXT NOT NULL,
                    group_id INTEGER NOT NULL,
                    base_amount INTEGER NOT NULL,
                    awarded_amount INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL
                        CHECK (status IN ('reserved', 'delivered', 'no_quota', 'released')),
                    idempotency_key TEXT NOT NULL UNIQUE,
                    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE (bot_id, user_id, game, event_id)
                );
                CREATE INDEX IF NOT EXISTS idx_game_rewards_user_date
                    ON game_reward_settlements (bot_id, user_id, reward_date, status);
                """
            )

    def _reward_date(self) -> str:
        return datetime.fromtimestamp(self.clock(), BOT_TIMEZONE).date().isoformat()

    @staticmethod
    def _idempotency_key(bot_id, user_id, game, event_id):
        return f"game_reward:{bot_id}:{user_id}:{game}:{event_id}"

    def _used_amount(self, *, bot_id, user_id, reward_date, game=None):
        if game is None:
            game_placeholders = ", ".join("?" for _ in GAME_REWARDS)
            row = self.conn.execute(
                f"""SELECT COALESCE(SUM(awarded_amount), 0)
                FROM game_reward_settlements
                WHERE bot_id = ? AND user_id = ? AND reward_date = ?
                  AND game IN ({game_placeholders})
                  AND status IN ('reserved', 'delivered')""",
                (bot_id, user_id, reward_date, *GAME_REWARDS),
            ).fetchone()
        else:
            row = self.conn.execute(
                """SELECT COALESCE(SUM(awarded_amount), 0)
                FROM game_reward_settlements
                WHERE bot_id = ? AND user_id = ? AND reward_date = ? AND game = ?
                  AND status IN ('reserved', 'delivered')""",
                (bot_id, user_id, reward_date, game),
            ).fetchone()
        return int(row[0] or 0)

    def usage(self, *, bot_id, user_id, reward_date=None):
        return {
            "five_game_total": self._used_amount(
                bot_id=str(bot_id or "default"),
                user_id=int(user_id),
                reward_date=reward_date or self._reward_date(),
            ),
            "farm_harvest": self._used_amount(
                bot_id=str(bot_id or "default"),
                user_id=int(user_id),
                reward_date=reward_date or self._reward_date(),
                game="farm_harvest",
            ),
        }

    def _mark(self, settlement_id, status):
        with self.conn:
            self.conn.execute(
                """UPDATE game_reward_settlements
                SET status = ?, updated_at = CURRENT_TIMESTAMP
                WHERE settlement_id = ?""",
                (status, settlement_id),
            )

    def _deliver(self, row):
        amount = int(row["awarded_amount"] or 0)
        if amount <= 0:
            self._mark(row["settlement_id"], "no_quota")
            return 0
        db = None
        try:
            db = self.group_db_factory(int(row["group_id"]))
            existing = db.get_ledger_entry(idempotency_key=row["idempotency_key"])
            if existing is None:
                inserted = db.insert_ledger(
                    user_id=int(row["user_id"]),
                    currency="points",
                    delta=amount,
                    reason=(
                        "farm_harvest_reward"
                        if row["game"] == "farm_harvest"
                        else f"game_win:{row['game']}"
                    ),
                    ref_type="game_reward",
                    ref_id=row["event_id"],
                    idempotency_key=row["idempotency_key"],
                )
                if not inserted:
                    existing = db.get_ledger_entry(idempotency_key=row["idempotency_key"])
                    if existing is None:
                        raise sqlite3.IntegrityError("奖励流水写入失败")
            self._mark(row["settlement_id"], "delivered")
            return amount
        except Exception:
            if row["game"] != "farm_harvest":
                self._mark(row["settlement_id"], "released")
            return 0
        finally:
            if db is not None:
                db.conn.close()

    def award_game_win(
        self,
        *,
        bot_id,
        group_id,
        user_id,
        game,
        event_id,
    ) -> Dict[str, object]:
        if game not in GAME_REWARDS:
            raise ValueError(f"unknown game reward: {game}")
        bot_id = str(bot_id or "default")
        group_id = int(group_id)
        user_id = int(user_id)
        event_id = str(event_id)
        if user_id <= 0 or not event_id:
            return {"awarded": 0, "duplicate": False, "reason": "invalid_identity"}
        idempotency_key = self._idempotency_key(bot_id, user_id, game, event_id)
        reward_date = self._reward_date()
        config = GAME_REWARDS[game]

        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self.conn.execute(
                    """SELECT * FROM game_reward_settlements
                    WHERE bot_id = ? AND user_id = ? AND game = ? AND event_id = ?""",
                    (bot_id, user_id, game, event_id),
                ).fetchone()
                if existing is not None:
                    self.conn.commit()
                    if existing["status"] in {"reserved", "released"}:
                        if existing["status"] == "released":
                            self._mark(existing["settlement_id"], "reserved")
                        awarded = self._deliver(existing)
                        return {
                            "awarded": awarded,
                            "duplicate": True,
                            "reason": "recovered" if awarded else existing["status"],
                        }
                    return {
                        "awarded": int(existing["awarded_amount"] or 0)
                        if existing["status"] == "delivered" else 0,
                        "duplicate": True,
                        "reason": existing["status"],
                    }

                game_used = self._used_amount(
                    bot_id=bot_id,
                    user_id=user_id,
                    reward_date=reward_date,
                    game=game,
                )
                total_used = self._used_amount(
                    bot_id=bot_id,
                    user_id=user_id,
                    reward_date=reward_date,
                )
                amount = min(
                    int(config["win_amount"]),
                    max(0, int(config["game_limit"]) - game_used),
                    max(0, FIVE_GAME_DAILY_LIMIT - total_used),
                )
                status = "reserved" if amount > 0 else "no_quota"
                cursor = self.conn.execute(
                    """INSERT INTO game_reward_settlements (
                        bot_id, user_id, reward_date, game, event_id, group_id,
                        base_amount, awarded_amount, status, idempotency_key
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        bot_id,
                        user_id,
                        reward_date,
                        game,
                        event_id,
                        group_id,
                        int(config["win_amount"]),
                        amount,
                        status,
                        idempotency_key,
                    ),
                )
                settlement_id = int(cursor.lastrowid)
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

            if amount <= 0:
                return {"awarded": 0, "duplicate": False, "reason": "daily_limit"}
            row = self.conn.execute(
                "SELECT * FROM game_reward_settlements WHERE settlement_id = ?",
                (settlement_id,),
            ).fetchone()
            awarded = self._deliver(row)
            return {
                "awarded": awarded,
                "duplicate": False,
                "reason": "delivered" if awarded else "delivery_failed",
            }

    def award_farm_harvest(
        self,
        *,
        bot_id,
        group_id,
        user_id,
        event_id,
    ) -> Dict[str, object]:
        bot_id = str(bot_id or "default")
        group_id = int(group_id)
        user_id = int(user_id)
        event_id = str(event_id)
        if user_id <= 0 or not event_id:
            return {"awarded": 0, "duplicate": False, "reason": "invalid_identity"}
        game = "farm_harvest"
        idempotency_key = self._idempotency_key(bot_id, user_id, game, event_id)
        reward_date = self._reward_date()

        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                existing = self.conn.execute(
                    """SELECT * FROM game_reward_settlements
                    WHERE bot_id = ? AND user_id = ? AND game = ? AND event_id = ?""",
                    (bot_id, user_id, game, event_id),
                ).fetchone()
                if existing is not None:
                    self.conn.commit()
                    if existing["status"] in {"reserved", "released"}:
                        if existing["status"] == "released":
                            self._mark(existing["settlement_id"], "reserved")
                        awarded = self._deliver(existing)
                        return {
                            "awarded": awarded,
                            "duplicate": True,
                            "reason": "recovered" if awarded else existing["status"],
                        }
                    return {
                        "awarded": int(existing["awarded_amount"] or 0)
                        if existing["status"] == "delivered" else 0,
                        "duplicate": True,
                        "reason": existing["status"],
                    }

                used = self._used_amount(
                    bot_id=bot_id,
                    user_id=user_id,
                    reward_date=reward_date,
                    game=game,
                )
                amount = min(3, max(0, 3 - used))
                status = "reserved" if amount > 0 else "no_quota"
                cursor = self.conn.execute(
                    """INSERT INTO game_reward_settlements (
                        bot_id, user_id, reward_date, game, event_id, group_id,
                        base_amount, awarded_amount, status, idempotency_key
                    ) VALUES (?, ?, ?, ?, ?, ?, 3, ?, ?, ?)""",
                    (
                        bot_id,
                        user_id,
                        reward_date,
                        game,
                        event_id,
                        group_id,
                        amount,
                        status,
                        idempotency_key,
                    ),
                )
                settlement_id = int(cursor.lastrowid)
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

            if amount <= 0:
                return {"awarded": 0, "duplicate": False, "reason": "daily_limit"}
            row = self.conn.execute(
                "SELECT * FROM game_reward_settlements WHERE settlement_id = ?",
                (settlement_id,),
            ).fetchone()
            awarded = self._deliver(row)
            return {
                "awarded": awarded,
                "duplicate": False,
                "reason": "delivered" if awarded else "delivery_failed",
            }

    def recover_pending(self):
        with self.lock:
            rows = self.conn.execute(
                """SELECT * FROM game_reward_settlements
                WHERE status = 'reserved'
                ORDER BY settlement_id"""
            ).fetchall()
            recovered = 0
            for row in rows:
                recovered += int(self._deliver(row) > 0)
            return recovered


_coordinators = {}


def get_game_reward_coordinator(data_root: Optional[Path] = None) -> GameRewardCoordinator:
    root = Path(data_root) if data_root is not None else Path("data")
    key = str(root.resolve())
    if key not in _coordinators:
        _coordinators[key] = GameRewardCoordinator(root / "economy" / "game_rewards.db")
    return _coordinators[key]


def award_game_win(*, bot_id, group_id, user_id, game, event_id, data_root=None):
    return get_game_reward_coordinator(data_root).award_game_win(
        bot_id=bot_id,
        group_id=group_id,
        user_id=user_id,
        game=game,
        event_id=event_id,
    )


def award_farm_harvest(*, bot_id, group_id, user_id, event_id, data_root=None):
    return get_game_reward_coordinator(data_root).award_farm_harvest(
        bot_id=bot_id,
        group_id=group_id,
        user_id=user_id,
        event_id=event_id,
    )


def get_game_reward_usage(*, bot_id, user_id, data_root=None):
    return get_game_reward_coordinator(data_root).usage(
        bot_id=bot_id,
        user_id=user_id,
    )
