"""LangGraph BaseStore 的持久 SQLite 实现。"""

import asyncio
from datetime import datetime, timezone
import json
import math
import re
from collections import Counter
from pathlib import Path
import sqlite3
import threading

from langgraph.store.base import (
    BaseStore,
    GetOp,
    Item,
    ListNamespacesOp,
    PutOp,
    SearchItem,
    SearchOp,
)


def _now():
    return datetime.now(timezone.utc)


def topic_vector(text):
    words = re.findall(r"[\u4e00-\u9fff]+|[a-z0-9]+", text.lower())
    vector = Counter(t for word in words for t in
                     ([word] if word.isascii() else [word[i:i+2] for i in range(len(word)-1)]))
    for topic, terms in {
        "农场": ("农场", "种菜", "播种", "庄稼", "收菜", "地块", "作物", "种子"),
        "音乐": ("作曲", "乐章", "交响", "钢琴", "曲子", "听歌", "音乐", "编曲"),
        "表情": ("表情包", "梗图", "斗图"),
        "称呼": ("名字", "叫我", "称呼", "昵称"),
    }.items():
        if any(term in text for term in terms):
            vector["topic:" + topic] += 3
    return vector


def relevance(query, content):
    if not query:
        return 1.0
    if query in content:
        return 2.0
    a, b = topic_vector(query), topic_vector(content)
    norm = math.sqrt(sum(x*x for x in a.values()) * sum(x*x for x in b.values()))
    return sum(a[k]*b[k] for k in a.keys() & b.keys()) / norm if norm else 0


class SQLiteLangGraphStore(BaseStore):
    def __init__(self, db_path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, timeout=10, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.lock = threading.RLock()
        with self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS langgraph_memory_store (
                    namespace TEXT NOT NULL,
                    key TEXT NOT NULL,
                    value_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(namespace, key)
                );
                CREATE INDEX IF NOT EXISTS idx_langgraph_memory_updated
                    ON langgraph_memory_store(updated_at DESC);
                """
            )

    @staticmethod
    def _namespace(value):
        return json.dumps(list(value or ()), ensure_ascii=False)

    @staticmethod
    def _item(row):
        return Item(
            namespace=tuple(json.loads(row["namespace"])),
            key=row["key"],
            value=json.loads(row["value_json"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    @staticmethod
    def _matches_filter(value, filters):
        if not filters:
            return True
        for key, expected in filters.items():
            actual = value.get(key)
            if isinstance(expected, dict):
                if "$eq" in expected and actual != expected["$eq"]:
                    return False
                if "$ne" in expected and actual == expected["ne"]:
                    return False
                if "$in" in expected and actual not in expected["$in"]:
                    return False
                continue
            if actual != expected:
                return False
        return True

    def _search(self, op):
        namespace_prefix = self._namespace(op.namespace_prefix)
        with self.lock:
            rows = self.conn.execute(
                "SELECT * FROM langgraph_memory_store WHERE namespace=? OR substr(namespace,1,?)=? ORDER BY updated_at DESC",
                (namespace_prefix, len(namespace_prefix), namespace_prefix[:-1] + ",") if op.namespace_prefix else ("[]", 0, "")
            ).fetchall()
        query = str(op.query or "").strip().lower()
        results = []
        for row in rows:
            namespace = tuple(json.loads(row["namespace"]))
            if namespace[: len(op.namespace_prefix)] != op.namespace_prefix:
                continue
            value = json.loads(row["value_json"])
            if not self._matches_filter(value, op.filter):
                continue
            score = relevance(query, str(value.get("content") or "").lower())
            if score <= 0:
                continue
            item = self._item(row)
            results.append(
                SearchItem(
                    namespace=item.namespace,
                    key=item.key,
                    value=item.value,
                    created_at=item.created_at,
                    updated_at=item.updated_at,
                    score=score,
                )
            )
        results.sort(key=lambda item: item.score, reverse=True)
        start = max(0, int(op.offset or 0))
        limit = max(0, int(op.limit or 10))
        return results[start:start + limit]

    def _list_namespaces(self, op):
        with self.lock:
            rows = self.conn.execute(
                "SELECT DISTINCT namespace FROM langgraph_memory_store"
            ).fetchall()
        namespaces = [tuple(json.loads(row["namespace"])) for row in rows]
        for condition in op.match_conditions or ():
            path = tuple(condition.path or ())
            if condition.match_type == "prefix":
                namespaces = [item for item in namespaces if item[: len(path)] == path]
            elif condition.match_type == "suffix":
                namespaces = [item for item in namespaces if item[-len(path):] == path]
        if op.max_depth is not None:
            namespaces = [item[: op.max_depth] for item in namespaces]
        namespaces = sorted(set(namespaces))
        start = max(0, int(op.offset or 0))
        return namespaces[start:start + max(0, int(op.limit or 100))]

    def batch(self, ops):
        results = []
        with self.lock:
            for op in ops:
                if isinstance(op, GetOp):
                    row = self.conn.execute(
                        """SELECT * FROM langgraph_memory_store
                        WHERE namespace = ? AND key = ?""",
                        (self._namespace(op.namespace), str(op.key)),
                    ).fetchone()
                    results.append(self._item(row) if row else None)
                elif isinstance(op, PutOp):
                    namespace = self._namespace(op.namespace)
                    key = str(op.key)
                    if op.value is None:
                        with self.conn:
                            self.conn.execute(
                                "DELETE FROM langgraph_memory_store WHERE namespace = ? AND key = ?",
                                (namespace, key),
                            )
                    else:
                        now = _now().isoformat()
                        existing = self.conn.execute(
                            """SELECT created_at FROM langgraph_memory_store
                            WHERE namespace = ? AND key = ?""",
                            (namespace, key),
                        ).fetchone()
                        created = existing["created_at"] if existing else now
                        with self.conn:
                            self.conn.execute(
                                """INSERT INTO langgraph_memory_store (
                                    namespace, key, value_json, created_at, updated_at
                                ) VALUES (?, ?, ?, ?, ?)
                                ON CONFLICT(namespace, key) DO UPDATE SET
                                    value_json = excluded.value_json,
                                    updated_at = excluded.updated_at""",
                                (
                                    namespace,
                                    key,
                                    json.dumps(dict(op.value), ensure_ascii=False),
                                    created,
                                    now,
                                ),
                            )
                    results.append(None)
                elif isinstance(op, SearchOp):
                    results.append(self._search(op))
                elif isinstance(op, ListNamespacesOp):
                    results.append(self._list_namespaces(op))
                else:
                    raise TypeError(f"unsupported store operation: {type(op).__name__}")
        return results

    async def abatch(self, ops):
        return await asyncio.to_thread(self.batch, list(ops))

    def close(self):
        self.conn.close()


__all__ = ["SQLiteLangGraphStore"]
