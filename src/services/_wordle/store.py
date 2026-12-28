"""按群和模式隔离的 Wordle 对局持久化。"""

import json
import sqlite3
import threading
import time
from pathlib import Path


class WordleGameStore:
    def __init__(self, db_path: Path | str = Path("data") / "wordle" / "games.sqlite3"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(
            self.db_path,
            timeout=10,
            check_same_thread=False,
        )
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.lock = threading.RLock()
        with self.lock, self.conn:
            self.conn.execute(
                """
                CREATE TABLE IF NOT EXISTS wordle_games (
                    group_id INTEGER NOT NULL,
                    mode TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (group_id, mode)
                )
                """
            )

    def load(self, group_id: int, mode: str) -> dict | None:
        with self.lock:
            row = self.conn.execute(
                """
                SELECT payload FROM wordle_games
                WHERE group_id = ? AND mode = ?
                """,
                (int(group_id), str(mode)),
            ).fetchone()
        if row is None:
            return None
        try:
            payload = json.loads(str(row["payload"]))
        except (TypeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def save(self, group_id: int, mode: str, payload: dict) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        with self.lock, self.conn:
            self.conn.execute(
                """
                INSERT INTO wordle_games (group_id, mode, payload, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(group_id, mode) DO UPDATE SET
                    payload = excluded.payload,
                    updated_at = excluded.updated_at
                """,
                (int(group_id), str(mode), encoded, time.time()),
            )

    def delete(self, group_id: int, mode: str) -> None:
        with self.lock, self.conn:
            self.conn.execute(
                "DELETE FROM wordle_games WHERE group_id = ? AND mode = ?",
                (int(group_id), str(mode)),
            )


__all__ = ["WordleGameStore"]
