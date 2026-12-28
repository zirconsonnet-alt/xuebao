"""按群记录的好感度与签到积分倍率。"""

from dataclasses import dataclass


AFFINITY_MIN = 0
AFFINITY_MAX = 100
AFFINITY_INITIAL = 50
DAILY_INTERACTION_AFFINITY = 1


@dataclass(frozen=True)
class AffinityLevel:
    minimum: int
    maximum: int
    name: str
    sign_in_percent: int


AFFINITY_LEVELS = (
    AffinityLevel(0, 19, "冷淡", 80),
    AffinityLevel(20, 39, "普通", 90),
    AffinityLevel(40, 59, "熟悉", 100),
    AffinityLevel(60, 79, "亲近", 110),
    AffinityLevel(80, 100, "信赖", 120),
)


def normalize_affinity(value) -> int:
    try:
        score = int(value)
    except (TypeError, ValueError):
        score = AFFINITY_INITIAL
    return max(AFFINITY_MIN, min(AFFINITY_MAX, score))


def affinity_level(score) -> AffinityLevel:
    normalized = normalize_affinity(score)
    return next(
        (
            level
            for level in AFFINITY_LEVELS
            if level.minimum <= normalized <= level.maximum
        ),
        AFFINITY_LEVELS[2],
    )


def apply_affinity_multiplier(base_points, score) -> int:
    base = max(0, int(base_points or 0))
    percent = affinity_level(score).sign_in_percent
    return max(0, (base * percent + 50) // 100)


def format_affinity_value(score) -> str:
    normalized = normalize_affinity(score)
    level = affinity_level(normalized)
    return f"{normalized}/100（{level.name}，签到 {level.sign_in_percent}%）"


__all__ = [
    "AFFINITY_INITIAL",
    "AFFINITY_LEVELS",
    "AFFINITY_MAX",
    "AFFINITY_MIN",
    "DAILY_INTERACTION_AFFINITY",
    "AffinityLevel",
    "affinity_level",
    "apply_affinity_multiplier",
    "format_affinity_value",
    "normalize_affinity",
]
