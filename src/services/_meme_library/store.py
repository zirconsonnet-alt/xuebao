"""群级表情库 SQLite 存储。"""

import base64
import io
import hashlib
import json
import math
import sqlite3
import threading
import time
import unicodedata
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageOps
from rapidfuzz import fuzz


FINGERPRINT_VERSION = 2
FINGERPRINT_THRESHOLDS = {
    "aspect_ratio_delta": 0.025,
    "static_same_dims_phash": 3,
    "static_same_dims_mae": 0.045,
    "static_same_dims_rmse": 0.055,
    "static_same_dims_block": 0.13,
    "static_same_dims_local_ratio": 0.0003,
    "static_resized_phash": 6,
    "static_resized_mae": 0.055,
    "static_resized_rmse": 0.085,
    "static_resized_block": 0.24,
    "static_resized_local_ratio": 0.0003,
    "static_color_mismatch_ratio": 0.003,
    "animated_frame_phash": 3,
    "animated_frame_mae": 0.055,
    "animated_frame_rmse": 0.09,
    "animated_frame_block": 0.2,
    "animated_frame_local_ratio": 0.003,
    "animated_color_mismatch_ratio": 0.003,
    "animated_duration_delta": 0.2,
}
_FP_STATIC_SIZE = 64
_FP_DETAIL_SIZE = 128
_FP_COLOR_SIZE = 32
_FP_LOCAL_DELTA = 8
_FP_ANIMATED_LOCAL_DELTA = 24
_FP_COLOR_DELTA = 24
_FP_ANIMATED_SAMPLES = 12
_FP_DCT_SIZE = 32
_FP_HASH_SIZE = 8
_FP_COS = tuple(
    tuple(
        math.cos(math.pi * (2 * x + 1) * u / (2 * _FP_DCT_SIZE))
        for x in range(_FP_DCT_SIZE)
    )
    for u in range(_FP_HASH_SIZE)
)


@dataclass(frozen=True)
class MemeItem:
    id: int
    group_id: int
    sha256: str
    relative_path: str
    media_type: str
    category: str
    caption: str
    tags: tuple[str, ...]
    file_size: int
    source_user_id: int
    created_at: float
    usage_context: dict = field(default_factory=dict)
    fingerprint_version: int = 0
    fingerprint: dict = field(default_factory=dict)

    def resolve_path(self, media_dir: Path) -> Path:
        return media_dir / self.relative_path


def _opaque_rgb(image):
    if image.mode in {"RGBA", "LA"} or (
        image.mode == "P" and "transparency" in image.info
    ):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        background.alpha_composite(rgba)
        return background.convert("RGB")
    return image.convert("RGB")


def _gray_frame(image, size):
    frame = _opaque_rgb(image)
    return frame.resize((int(size), int(size)), Image.Resampling.BILINEAR).convert("L")


def _color_frame(image):
    frame = _opaque_rgb(image)
    return frame.resize(
        (_FP_COLOR_SIZE, _FP_COLOR_SIZE),
        Image.Resampling.BILINEAR,
    ).tobytes()


def _perceptual_hash(gray):
    values = list(
        gray.resize((_FP_DCT_SIZE, _FP_DCT_SIZE), Image.Resampling.LANCZOS).tobytes()
    )
    rows = [
        values[row * _FP_DCT_SIZE:(row + 1) * _FP_DCT_SIZE]
        for row in range(_FP_DCT_SIZE)
    ]
    horizontal = [
        [
            sum(row[x] * _FP_COS[u][x] for x in range(_FP_DCT_SIZE))
            for u in range(_FP_HASH_SIZE)
        ]
        for row in rows
    ]
    coefficients = [
        sum(
            horizontal[y][u] * _FP_COS[v][y]
            for y in range(_FP_DCT_SIZE)
        )
        for v in range(_FP_HASH_SIZE)
        for u in range(_FP_HASH_SIZE)
    ][1:]
    median = sorted(coefficients)[len(coefficients) // 2]
    bits = "".join("1" if value > median else "0" for value in coefficients)
    return f"{int(bits, 2):016x}"


def _pack_bytes(value):
    return base64.b64encode(zlib.compress(value, level=6)).decode("ascii")


def _unpack_bytes(value, expected_size):
    raw = zlib.decompress(base64.b64decode(str(value or "").encode("ascii")))
    if len(raw) != int(expected_size):
        raise ValueError("invalid fingerprint payload size")
    return raw


def _pack_gray(gray):
    return _pack_bytes(gray.tobytes())


def _unpack_gray(value, size):
    expected = int(size) * int(size)
    raw = _unpack_bytes(value, expected)
    return raw


def _local_mismatch_ratio(
    left,
    right,
    width,
    height,
    *,
    threshold,
    radius=1,
):
    width = int(width)
    height = int(height)
    if len(left) != width * height or len(right) != width * height:
        raise ValueError("invalid local fingerprint size")
    if left == right:
        return 0.0

    def directed(source, target):
        unmatched = 0
        for y in range(height):
            y0 = max(0, y - radius)
            y1 = min(height, y + radius + 1)
            row = y * width
            for x in range(width):
                index = row + x
                value = source[index]
                if abs(value - target[index]) <= threshold:
                    continue
                x0 = max(0, x - radius)
                x1 = min(width, x + radius + 1)
                matched = False
                for neighbor_y in range(y0, y1):
                    neighbor_row = neighbor_y * width
                    for neighbor_x in range(x0, x1):
                        if abs(value - target[neighbor_row + neighbor_x]) <= threshold:
                            matched = True
                            break
                    if matched:
                        break
                if not matched:
                    unmatched += 1
        return unmatched / max(1, width * height)

    return max(directed(left, right), directed(right, left))


def _color_mismatch_ratio(left, right, *, threshold):
    expected = _FP_COLOR_SIZE * _FP_COLOR_SIZE * 3
    if len(left) != expected or len(right) != expected:
        raise ValueError("invalid color fingerprint size")
    worst = 0.0
    for channel in range(3):
        worst = max(
            worst,
            _local_mismatch_ratio(
                left[channel::3],
                right[channel::3],
                _FP_COLOR_SIZE,
                _FP_COLOR_SIZE,
                threshold=threshold,
            ),
        )
    return worst


def is_current_fingerprint(value):
    """只检查版本和必需字段，内容损坏由比较函数保守判为不匹配。"""
    if not isinstance(value, dict):
        return False
    try:
        if int(value.get("version") or 0) != FINGERPRINT_VERSION:
            return False
        if int(value.get("width") or 0) <= 0 or int(value.get("height") or 0) <= 0:
            return False
    except (TypeError, ValueError):
        return False
    kind = value.get("kind")
    if kind == "static":
        return all(
            value.get(key)
            for key in ("phash", "luma64", "luma128", "color32")
        )
    if kind == "animated":
        frames = value.get("sampled_frames")
        return bool(
            value.get("frame_hashes")
            and isinstance(frames, list)
            and frames
            and all(
                isinstance(frame, dict)
                and frame.get("phash")
                and frame.get("luma64")
                and frame.get("color32")
                for frame in frames
            )
        )
    return False


def compute_image_fingerprint(image_bytes):
    """生成可版本化的静态图/动图指纹；失败时由调用方保守回退到 SHA-256。"""
    with Image.open(io.BytesIO(image_bytes)) as opened:
        frame_count = int(getattr(opened, "n_frames", 1) or 1)
        animated = frame_count > 1
        image = opened if animated else ImageOps.exif_transpose(opened)
        width, height = image.size
        if not width or not height:
            raise ValueError("empty image")
        parent = opened
        if animated:
            frame_hashes = []
            sample_indices = set()
            if frame_count <= _FP_ANIMATED_SAMPLES:
                sample_indices.update(range(frame_count))
            else:
                sample_indices.update(
                    round(i * (frame_count - 1) / (_FP_ANIMATED_SAMPLES - 1))
                    for i in range(_FP_ANIMATED_SAMPLES)
                )
            sampled = []
            duration_ms = 0
            for index in range(frame_count):
                parent.seek(index)
                gray = _gray_frame(parent, _FP_STATIC_SIZE)
                frame_hash = _perceptual_hash(gray)
                frame_hashes.append(frame_hash)
                duration_ms += max(1, int(parent.info.get("duration") or 100))
                if index in sample_indices:
                    sampled.append({
                        "index": index,
                        "phash": frame_hash,
                        "luma64": _pack_gray(gray),
                        "color32": _pack_bytes(_color_frame(parent)),
                    })
            return {
                "version": FINGERPRINT_VERSION,
                "kind": "animated",
                "width": int(width),
                "height": int(height),
                "frame_count": frame_count,
                "duration_ms": int(duration_ms),
                "frame_hashes": frame_hashes,
                "sampled_frames": sampled,
            }
        gray64 = _gray_frame(image, _FP_STATIC_SIZE)
        gray128 = _gray_frame(image, _FP_DETAIL_SIZE)
        return {
            "version": FINGERPRINT_VERSION,
            "kind": "static",
            "width": int(width),
            "height": int(height),
            "phash": _perceptual_hash(gray64),
            "luma64": _pack_gray(gray64),
            "luma128": _pack_gray(gray128),
            "color32": _pack_bytes(_color_frame(image)),
        }


def _hex_distance(left, right):
    return (int(str(left), 16) ^ int(str(right), 16)).bit_count()


def _luma_metrics(left, right, size, *, blocks=8):
    if len(left) != len(right) or len(left) != int(size) * int(size):
        raise ValueError("invalid luma data")
    count = len(left)
    total = 0
    squared = 0
    block_size = int(size) // int(blocks)
    block_means = []
    for block_y in range(blocks):
        y0 = block_y * block_size
        y1 = y0 + block_size
        for block_x in range(blocks):
            x0 = block_x * block_size
            x1 = x0 + block_size
            block_total = 0
            for y in range(y0, y1):
                start = y * int(size) + x0
                end = y * int(size) + x1
                for index in range(start, end):
                    delta = abs(left[index] - right[index])
                    total += delta
                    squared += delta * delta
                    block_total += delta
            block_means.append(block_total / max(1, block_size * block_size))
    return {
        "mae": total / max(1, count) / 255.0,
        "rmse": math.sqrt(squared / max(1, count)) / 255.0,
        "block": max(block_means, default=0.0) / 255.0,
    }


def _compare_fingerprints(left, right):
    """保守比较两份版本化指纹；无法确认时返回 False。"""
    if not is_current_fingerprint(left) or not is_current_fingerprint(right):
        return False
    if (
        int(left.get("version") or 0) != FINGERPRINT_VERSION
        or int(right.get("version") or 0) != FINGERPRINT_VERSION
        or left.get("kind") != right.get("kind")
    ):
        return False
    try:
        left_ratio = int(left["width"]) / max(1, int(left["height"]))
        right_ratio = int(right["width"]) / max(1, int(right["height"]))
    except (KeyError, TypeError, ValueError):
        return False
    if abs(left_ratio - right_ratio) > FINGERPRINT_THRESHOLDS["aspect_ratio_delta"]:
        return False
    if left.get("kind") == "animated":
        left_hashes = list(left.get("frame_hashes") or [])
        right_hashes = list(right.get("frame_hashes") or [])
        if (
            not left_hashes
            or len(left_hashes) != len(right_hashes)
            or int(left.get("frame_count") or 0) != int(right.get("frame_count") or 0)
        ):
            return False
        if any(
            _hex_distance(a, b)
            > FINGERPRINT_THRESHOLDS["animated_frame_phash"]
            for a, b in zip(left_hashes, right_hashes)
        ):
            return False
        left_duration = int(left.get("duration_ms") or 0)
        right_duration = int(right.get("duration_ms") or 0)
        duration_base = max(1, left_duration, right_duration)
        if (
            abs(left_duration - right_duration) / duration_base
            > FINGERPRINT_THRESHOLDS["animated_duration_delta"]
        ):
            return False
        left_frames = list(left.get("sampled_frames") or [])
        right_frames = list(right.get("sampled_frames") or [])
        if len(left_frames) != len(right_frames) or not left_frames:
            return False
        for left_frame, right_frame in zip(left_frames, right_frames):
            if int(left_frame.get("index")) != int(right_frame.get("index")):
                return False
            if (
                _hex_distance(left_frame.get("phash"), right_frame.get("phash"))
                > FINGERPRINT_THRESHOLDS["animated_frame_phash"]
            ):
                return False
            metrics = _luma_metrics(
                _unpack_gray(left_frame.get("luma64"), _FP_STATIC_SIZE),
                _unpack_gray(right_frame.get("luma64"), _FP_STATIC_SIZE),
                _FP_STATIC_SIZE,
            )
            if any((
                metrics["mae"] > FINGERPRINT_THRESHOLDS["animated_frame_mae"],
                metrics["rmse"] > FINGERPRINT_THRESHOLDS["animated_frame_rmse"],
                metrics["block"] > FINGERPRINT_THRESHOLDS["animated_frame_block"],
            )):
                return False
            left_luma = _unpack_gray(left_frame.get("luma64"), _FP_STATIC_SIZE)
            right_luma = _unpack_gray(right_frame.get("luma64"), _FP_STATIC_SIZE)
            if (
                _local_mismatch_ratio(
                    left_luma,
                    right_luma,
                    _FP_STATIC_SIZE,
                    _FP_STATIC_SIZE,
                    threshold=_FP_ANIMATED_LOCAL_DELTA,
                )
                > FINGERPRINT_THRESHOLDS["animated_frame_local_ratio"]
            ):
                return False
            color_expected = _FP_COLOR_SIZE * _FP_COLOR_SIZE * 3
            left_color = _unpack_bytes(left_frame.get("color32"), color_expected)
            right_color = _unpack_bytes(right_frame.get("color32"), color_expected)
            if (
                _color_mismatch_ratio(
                    left_color,
                    right_color,
                    threshold=_FP_COLOR_DELTA,
                )
                > FINGERPRINT_THRESHOLDS["animated_color_mismatch_ratio"]
            ):
                return False
        return True
    if left.get("kind") != "static":
        return False
    same_dimensions = (
        int(left.get("width") or 0) == int(right.get("width") or 0)
        and int(left.get("height") or 0) == int(right.get("height") or 0)
    )
    phash_distance = _hex_distance(left.get("phash"), right.get("phash"))
    if same_dimensions:
        if phash_distance > FINGERPRINT_THRESHOLDS["static_same_dims_phash"]:
            return False
        left_luma = _unpack_gray(left.get("luma128"), _FP_DETAIL_SIZE)
        right_luma = _unpack_gray(right.get("luma128"), _FP_DETAIL_SIZE)
        metrics = _luma_metrics(
            left_luma,
            right_luma,
            _FP_DETAIL_SIZE,
            blocks=8,
        )
        if any((
            metrics["mae"] > FINGERPRINT_THRESHOLDS["static_same_dims_mae"],
            metrics["rmse"] > FINGERPRINT_THRESHOLDS["static_same_dims_rmse"],
            metrics["block"] > FINGERPRINT_THRESHOLDS["static_same_dims_block"],
        )):
            return False
        if (
            _local_mismatch_ratio(
                left_luma,
                right_luma,
                _FP_DETAIL_SIZE,
                _FP_DETAIL_SIZE,
                threshold=_FP_LOCAL_DELTA,
            )
            > FINGERPRINT_THRESHOLDS["static_same_dims_local_ratio"]
        ):
            return False
    else:
        if phash_distance > FINGERPRINT_THRESHOLDS["static_resized_phash"]:
            return False
        left_luma = _unpack_gray(left.get("luma64"), _FP_STATIC_SIZE)
        right_luma = _unpack_gray(right.get("luma64"), _FP_STATIC_SIZE)
        metrics = _luma_metrics(
            left_luma,
            right_luma,
            _FP_STATIC_SIZE,
            blocks=8,
        )
        if any((
            metrics["mae"] > FINGERPRINT_THRESHOLDS["static_resized_mae"],
            metrics["rmse"] > FINGERPRINT_THRESHOLDS["static_resized_rmse"],
            metrics["block"] > FINGERPRINT_THRESHOLDS["static_resized_block"],
        )):
            return False
        if (
            _local_mismatch_ratio(
                left_luma,
                right_luma,
                _FP_STATIC_SIZE,
                _FP_STATIC_SIZE,
                threshold=_FP_LOCAL_DELTA,
            )
            > FINGERPRINT_THRESHOLDS["static_resized_local_ratio"]
        ):
            return False
    color_expected = _FP_COLOR_SIZE * _FP_COLOR_SIZE * 3
    left_color = _unpack_bytes(left.get("color32"), color_expected)
    right_color = _unpack_bytes(right.get("color32"), color_expected)
    return (
        _color_mismatch_ratio(
            left_color,
            right_color,
            threshold=_FP_COLOR_DELTA,
        )
        <= FINGERPRINT_THRESHOLDS["static_color_mismatch_ratio"]
    )


def fingerprints_match(left, right):
    """保守比较两份版本化指纹；无法确认时返回 False。"""
    try:
        return _compare_fingerprints(left, right)
    except Exception:
        return False


class MemeLibraryStore:
    def __init__(self, group_root: Path | str, group_id: int):
        self.group_id = int(group_id)
        self.root = Path(group_root) / "meme_library"
        self.media_dir = self.root / "media"
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.root / "library.sqlite3"
        self.conn = sqlite3.connect(
            self.db_path,
            timeout=10,
            check_same_thread=False,
        )
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 10000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.lock = threading.RLock()
        self.fts_enabled = False
        with self.lock, self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meme_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_id INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    relative_path TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    category TEXT NOT NULL,
                    caption TEXT NOT NULL DEFAULT '',
                    tags TEXT NOT NULL DEFAULT '[]',
                    file_size INTEGER NOT NULL,
                    source_user_id INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    usage_context TEXT NOT NULL DEFAULT '{}',
                    fingerprint_version INTEGER NOT NULL DEFAULT 0,
                    fingerprint TEXT NOT NULL DEFAULT '',
                    UNIQUE(group_id, sha256)
                );
                CREATE INDEX IF NOT EXISTS idx_meme_items_group
                ON meme_items(group_id, id DESC);
                CREATE INDEX IF NOT EXISTS idx_meme_items_category
                ON meme_items(group_id, category);
                """
            )
            columns = {row[1] for row in self.conn.execute("PRAGMA table_info(meme_items)")}
            if "usage_context" not in columns:
                self.conn.execute("ALTER TABLE meme_items ADD COLUMN usage_context TEXT NOT NULL DEFAULT '{}'")
            if "fingerprint_version" not in columns:
                self.conn.execute("ALTER TABLE meme_items ADD COLUMN fingerprint_version INTEGER NOT NULL DEFAULT 0")
            if "fingerprint" not in columns:
                self.conn.execute("ALTER TABLE meme_items ADD COLUMN fingerprint TEXT NOT NULL DEFAULT ''")
            self._initialize_fts()

    def _initialize_fts(self) -> None:
        try:
            self.conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS meme_library_fts
                USING fts5(
                    item_id UNINDEXED,
                    group_id UNINDEXED,
                    category,
                    caption,
                    tags,
                    tokenize='trigram'
                )
                """
            )
            self.fts_enabled = True
        except sqlite3.OperationalError:
            try:
                self.conn.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS meme_library_fts
                    USING fts5(
                        item_id UNINDEXED,
                        group_id UNINDEXED,
                        category,
                        caption,
                        tags
                    )
                    """
                )
                self.fts_enabled = True
            except sqlite3.OperationalError:
                self.fts_enabled = False
                return
        self._rebuild_fts_if_needed()

    def _rebuild_fts_if_needed(self) -> None:
        item_count = int(
            self.conn.execute(
                "SELECT COUNT(*) FROM meme_items WHERE group_id = ?",
                (self.group_id,),
            ).fetchone()[0]
        )
        fts_count = int(
            self.conn.execute(
                "SELECT COUNT(*) FROM meme_library_fts WHERE group_id = ?",
                (str(self.group_id),),
            ).fetchone()[0]
        )
        if item_count == fts_count:
            return
        self.conn.execute(
            "DELETE FROM meme_library_fts WHERE group_id = ?",
            (str(self.group_id),),
        )
        rows = self.conn.execute(
            "SELECT * FROM meme_items WHERE group_id = ?",
            (self.group_id,),
        ).fetchall()
        self.conn.executemany(
            """
            INSERT INTO meme_library_fts (
                item_id, group_id, category, caption, tags
            ) VALUES (?, ?, ?, ?, ?)
            """,
            [
                (
                    int(row["id"]),
                    str(row["group_id"]),
                    str(row["category"]),
                    str(row["caption"]),
                    str(row["tags"]),
                )
                for row in rows
            ],
        )

    @staticmethod
    def _decode_tags(value: str) -> tuple[str, ...]:
        try:
            tags = json.loads(value or "[]")
        except (TypeError, ValueError):
            tags = []
        if not isinstance(tags, list):
            tags = []
        return tuple(str(tag) for tag in tags if str(tag).strip())

    @staticmethod
    def _decode_context(value) -> dict:
        try:
            data = json.loads(value or "{}")
        except (TypeError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _decode_fingerprint(value) -> dict:
        try:
            data = json.loads(value or "{}")
        except (TypeError, ValueError):
            data = {}
        return data if isinstance(data, dict) else {}

    def _row_to_item(self, row: sqlite3.Row) -> MemeItem:
        keys = row.keys()
        return MemeItem(
            id=int(row["id"]),
            group_id=int(row["group_id"]),
            sha256=str(row["sha256"]),
            relative_path=str(row["relative_path"]),
            media_type=str(row["media_type"]),
            category=str(row["category"]),
            caption=str(row["caption"]),
            tags=self._decode_tags(str(row["tags"])),
            file_size=int(row["file_size"]),
            source_user_id=int(row["source_user_id"]),
            created_at=float(row["created_at"]),
            usage_context=self._decode_context(row["usage_context"] if "usage_context" in keys else "{}"),
            fingerprint_version=int(row["fingerprint_version"] if "fingerprint_version" in keys else 0),
            fingerprint=self._decode_fingerprint(row["fingerprint"] if "fingerprint" in keys else ""),
        )

    def path_for(self, item: MemeItem) -> Path:
        return item.resolve_path(self.media_dir)

    def get(self, item_id: int) -> MemeItem | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM meme_items WHERE id = ? AND group_id = ?",
                (int(item_id), self.group_id),
            ).fetchone()
        return self._row_to_item(row) if row else None

    def has_digest(self, digest: str) -> bool:
        with self.lock:
            return self.conn.execute(
                "SELECT 1 FROM meme_items WHERE group_id=? AND sha256=?", (self.group_id, digest)
            ).fetchone() is not None

    def get_by_digest(self, digest: str) -> MemeItem | None:
        with self.lock:
            row = self.conn.execute(
                "SELECT * FROM meme_items WHERE group_id=? AND sha256=?", (self.group_id, digest)
            ).fetchone()
        return self._row_to_item(row) if row else None

    def _backfill_row_fingerprint(self, row):
        if int(row["fingerprint_version"] or 0) == FINGERPRINT_VERSION:
            stored = self._decode_fingerprint(row["fingerprint"])
            if is_current_fingerprint(stored):
                return stored
        path = self.media_dir / str(row["relative_path"])
        try:
            fingerprint = compute_image_fingerprint(path.read_bytes())
        except Exception:
            return {}
        encoded = json.dumps(fingerprint, ensure_ascii=False, separators=(",", ":"))
        with self.lock, self.conn:
            self.conn.execute(
                """
                UPDATE meme_items
                SET fingerprint_version = ?, fingerprint = ?
                WHERE id = ? AND group_id = ?
                """,
                (
                    FINGERPRINT_VERSION,
                    encoded,
                    int(row["id"]),
                    self.group_id,
                ),
            )
        return fingerprint

    def _find_duplicate_locked(self, image_bytes, fingerprint):
        if not isinstance(fingerprint, dict):
            return None
        rows = self.conn.execute(
            """
            SELECT * FROM meme_items
            WHERE group_id = ?
            ORDER BY id ASC
            """,
            (self.group_id,),
        ).fetchall()
        for row in rows:
            existing = self._backfill_row_fingerprint(row)
            try:
                if fingerprints_match(fingerprint, existing):
                    current = self.conn.execute(
                        "SELECT * FROM meme_items WHERE id = ? AND group_id = ?",
                        (int(row["id"]), self.group_id),
                    ).fetchone()
                    return self._row_to_item(current or row)
            except Exception:
                continue
        return None

    def find_duplicate(self, image_bytes, *, fingerprint=None):
        digest = hashlib.sha256(image_bytes).hexdigest()
        with self.lock:
            exact = self.conn.execute(
                "SELECT * FROM meme_items WHERE group_id = ? AND sha256 = ?",
                (self.group_id, digest),
            ).fetchone()
            if exact:
                return self._row_to_item(exact)
            if fingerprint is None:
                try:
                    fingerprint = compute_image_fingerprint(image_bytes)
                except Exception:
                    return None
            return self._find_duplicate_locked(image_bytes, fingerprint)

    def has_duplicate(self, image_bytes, *, fingerprint=None) -> bool:
        return self.find_duplicate(image_bytes, fingerprint=fingerprint) is not None

    def get_by_image(self, image_bytes, *, fingerprint=None):
        return self.find_duplicate(image_bytes, fingerprint=fingerprint)

    def add_image(
        self,
        image_bytes: bytes,
        *,
        suffix: str,
        media_type: str,
        category: str,
        caption: str = "",
        tags: Iterable[str] = (),
        source_user_id: int = 0,
    ) -> tuple[MemeItem, bool]:
        digest = hashlib.sha256(image_bytes).hexdigest()
        try:
            fingerprint = compute_image_fingerprint(image_bytes)
        except Exception:
            fingerprint = None
        with self.lock:
            existing = self.conn.execute(
                """
                SELECT * FROM meme_items
                WHERE group_id = ? AND sha256 = ?
                """,
                (self.group_id, digest),
            ).fetchone()
            if existing:
                return self._row_to_item(existing), False
            duplicate = self._find_duplicate_locked(image_bytes, fingerprint)
            if duplicate is not None:
                return duplicate, False
            relative_path = f"{digest}{suffix.lower()}"
            image_path = self.media_dir / relative_path
            created_file = False
            if not image_path.exists():
                image_path.write_bytes(image_bytes)
                created_file = True
            encoded_tags = json.dumps(list(tags), ensure_ascii=False)
            encoded_fingerprint = (
                json.dumps(fingerprint, ensure_ascii=False, separators=(",", ":"))
                if fingerprint is not None else ""
            )
            created_at = time.time()
            try:
                with self.conn:
                    cursor = self.conn.execute(
                        """
                        INSERT INTO meme_items (
                            group_id, sha256, relative_path, media_type,
                            category, caption, tags, file_size,
                            source_user_id, created_at,
                            fingerprint_version, fingerprint
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            self.group_id,
                            digest,
                            relative_path,
                            media_type,
                            category or "未分类",
                            caption,
                            encoded_tags,
                            len(image_bytes),
                            int(source_user_id or 0),
                            created_at,
                            FINGERPRINT_VERSION if fingerprint is not None else 0,
                            encoded_fingerprint,
                        ),
                    )
                    item_id = int(cursor.lastrowid)
                    if self.fts_enabled:
                        self.conn.execute(
                            """
                            INSERT INTO meme_library_fts (
                                item_id, group_id, category, caption, tags
                            ) VALUES (?, ?, ?, ?, ?)
                            """,
                            (
                                item_id,
                                str(self.group_id),
                                category or "未分类",
                                caption,
                                encoded_tags,
                            ),
                        )
            except sqlite3.IntegrityError:
                row = self.conn.execute(
                    """
                    SELECT * FROM meme_items
                    WHERE group_id = ? AND sha256 = ?
                    """,
                    (self.group_id, digest),
                ).fetchone()
                if created_file and not row:
                    image_path.unlink(missing_ok=True)
                if row:
                    return self._row_to_item(row), False
                raise
            except Exception:
                if created_file:
                    image_path.unlink(missing_ok=True)
                raise

        item = self.get(item_id)
        if item is None:
            raise RuntimeError("表情写入后无法读取")
        return item, True

    def update_metadata(
        self,
        item_id: int,
        *,
        caption: str,
        tags: Iterable[str],
    ) -> MemeItem:
        encoded_tags = json.dumps(list(tags), ensure_ascii=False)
        with self.lock, self.conn:
            cursor = self.conn.execute(
                """
                UPDATE meme_items
                SET caption = ?, tags = ?
                WHERE id = ? AND group_id = ?
                """,
                (caption, encoded_tags, int(item_id), self.group_id),
            )
            if cursor.rowcount <= 0:
                raise KeyError(item_id)
            if self.fts_enabled:
                row = self.conn.execute(
                    "SELECT * FROM meme_items WHERE id = ?",
                    (int(item_id),),
                ).fetchone()
                self.conn.execute(
                    "DELETE FROM meme_library_fts WHERE item_id = ?",
                    (int(item_id),),
                )
                self.conn.execute(
                    """
                    INSERT INTO meme_library_fts (
                        item_id, group_id, category, caption, tags
                    ) VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        int(item_id),
                        str(self.group_id),
                        str(row["category"]),
                        caption,
                        encoded_tags,
                    ),
                )
        item = self.get(item_id)
        if item is None:
            raise KeyError(item_id)
        return item

    def update_usage_context(self, item_id: int, updates: dict) -> MemeItem:
        """合并群内公开语境；保留来源和置信度，不覆盖已有不同含义。"""
        item = self.get(item_id)
        if item is None:
            raise KeyError(item_id)
        context = dict(item.usage_context or {})
        for key in ("emotions", "uses", "avoid", "sources", "group_meaning"):
            incoming = updates.get(key)
            if incoming is None:
                continue
            values = incoming if isinstance(incoming, (list, tuple)) else [incoming]
            merged = list(context.get(key) or [])
            for value in values:
                if isinstance(value, str):
                    value = value.strip()[:120]
                if value and value not in merged:
                    merged.append(value)
            context[key] = merged[:20]
        if updates.get("confidence"):
            rank = {"low": 0, "medium": 1, "high": 2}
            old = context.get("confidence")
            if rank.get(str(updates["confidence"]), 0) >= rank.get(str(old), -1):
                context["confidence"] = str(updates["confidence"])
        if "last_used_at" in updates:
            context["last_used_at"] = float(updates["last_used_at"])
        context["updated_at"] = time.time()
        with self.lock, self.conn:
            cursor = self.conn.execute(
                "UPDATE meme_items SET usage_context = ? WHERE id = ? AND group_id = ?",
                (json.dumps(context, ensure_ascii=False), int(item_id), self.group_id),
            )
            if cursor.rowcount <= 0:
                raise KeyError(item_id)
        updated = self.get(item_id)
        if updated is None:
            raise KeyError(item_id)
        return updated

    def delete(self, item_id: int) -> bool:
        item = self.get(item_id)
        if item is None:
            return False
        with self.lock, self.conn:
            self.conn.execute(
                "DELETE FROM meme_items WHERE id = ? AND group_id = ?",
                (int(item_id), self.group_id),
            )
            if self.fts_enabled:
                self.conn.execute(
                    "DELETE FROM meme_library_fts WHERE item_id = ?",
                    (int(item_id),),
                )
        self.path_for(item).unlink(missing_ok=True)
        return True

    @staticmethod
    def _normalize(value: str) -> str:
        return unicodedata.normalize("NFKC", str(value or "")).casefold().strip()

    def _fts_candidates(self, query: str, limit: int) -> list[sqlite3.Row]:
        if not self.fts_enabled:
            return []
        phrase = query.replace('"', '""')
        try:
            return self.conn.execute(
                """
                SELECT i.*
                FROM meme_items AS i
                JOIN meme_library_fts AS f ON f.item_id = i.id
                WHERE i.group_id = ?
                  AND meme_library_fts MATCH ?
                ORDER BY i.id DESC
                LIMIT ?
                """,
                (self.group_id, f'"{phrase}"', int(limit)),
            ).fetchall()
        except sqlite3.OperationalError:
            return []

    def _like_candidates(self, query: str, limit: int) -> list[sqlite3.Row]:
        if query:
            pattern = f"%{query}%"
            rows = self.conn.execute(
                """
                SELECT * FROM meme_items
                WHERE group_id = ?
                  AND (category LIKE ? OR caption LIKE ? OR tags LIKE ? OR usage_context LIKE ?)
                ORDER BY id DESC
                LIMIT ?
                """,
                (self.group_id, pattern, pattern, pattern, pattern, int(limit)),
            ).fetchall()
            if rows:
                return rows
        return self.conn.execute(
            """
            SELECT * FROM meme_items
            WHERE group_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (self.group_id, int(limit)),
        ).fetchall()

    def search(
        self,
        query: str = "",
        *,
        category: str = "",
        limit: int = 8,
    ) -> list[tuple[MemeItem, float]]:
        normalized_query = self._normalize(query)
        normalized_category = self._normalize(category)
        bounded_limit = max(1, min(int(limit or 8), 20))
        with self.lock:
            rows = (
                self._fts_candidates(normalized_query, 300)
                if normalized_query
                else []
            )
            if not rows:
                rows = self._like_candidates(normalized_query, 500)

        scored: list[tuple[MemeItem, float]] = []
        for row in rows:
            item = self._row_to_item(row)
            if normalized_category and self._normalize(item.category) != normalized_category:
                continue
            fields = (
                item.category,
                item.caption,
                " ".join(item.tags),
                json.dumps(item.usage_context or {}, ensure_ascii=False),
            )
            normalized_fields = [self._normalize(value) for value in fields if value]
            if not normalized_query:
                score = 100.0
            else:
                score = max(
                    (
                        max(
                            fuzz.WRatio(normalized_query, field),
                            fuzz.partial_ratio(normalized_query, field),
                        )
                        for field in normalized_fields
                    ),
                    default=0.0,
                )
                if any(normalized_query in field for field in normalized_fields):
                    score = min(100.0, score + 20.0)
            scored.append((item, round(float(score), 1)))

        scored.sort(key=lambda pair: (pair[1], pair[0].id), reverse=True)
        if normalized_query and scored and scored[0][1] < 55:
            return []
        return scored[:bounded_limit]

    def categories(self) -> list[tuple[str, int]]:
        with self.lock:
            rows = self.conn.execute(
                """
                SELECT category, COUNT(*) AS item_count
                FROM meme_items
                WHERE group_id = ?
                GROUP BY category
                ORDER BY item_count DESC, category ASC
                """,
                (self.group_id,),
            ).fetchall()
        return [(str(row["category"]), int(row["item_count"])) for row in rows]

    def stats(self) -> dict[str, int]:
        with self.lock:
            row = self.conn.execute(
                """
                SELECT COUNT(*) AS item_count,
                       COALESCE(SUM(file_size), 0) AS total_bytes
                FROM meme_items
                WHERE group_id = ?
                """,
                (self.group_id,),
            ).fetchone()
        return {
            "items": int(row["item_count"]),
            "bytes": int(row["total_bytes"]),
        }


__all__ = [
    "FINGERPRINT_THRESHOLDS",
    "FINGERPRINT_VERSION",
    "MemeItem",
    "MemeLibraryStore",
    "compute_image_fingerprint",
    "fingerprints_match",
    "is_current_fingerprint",
]
