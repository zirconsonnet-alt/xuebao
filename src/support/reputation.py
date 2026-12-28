"""声望等级、头衔和显示格式。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ReputationLevel:
    threshold: int
    title: str
    badge: str


REPUTATION_MAX = 100
MAX_GROUP_TITLE_BYTES = 18
REPUTATION_LEVELS = (
    ReputationLevel(100, "雪豹长老", "🏔"),
    ReputationLevel(80, "资深群友", "🔥"),
    ReputationLevel(50, "群务骨干", "🛡"),
    ReputationLevel(20, "候选管理员", "🐾"),
    ReputationLevel(5, "见习群友", "🌱"),
    ReputationLevel(0, "普通群友", "◇"),
)

TOPIC_PROPOSAL_REPUTATION = 5
ADMIN_CANDIDATE_REPUTATION = 20
DAILY_INVITE_REPUTATION_LIMIT = 3


def normalize_reputation(score) -> int:
    return min(REPUTATION_MAX, max(0, int(score or 0)))


def reputation_level(score) -> ReputationLevel:
    normalized = normalize_reputation(score)
    return next(
        level for level in REPUTATION_LEVELS
        if normalized >= level.threshold
    )


def reputation_title(score) -> str:
    level = reputation_level(score)
    return f"{level.badge} {level.title}"


def reputation_badge(score) -> str:
    return reputation_level(score).badge


def format_reputation_name(name: str, score) -> str:
    return f"{reputation_badge(score)} {str(name or '').strip()}".strip()


def strip_reputation_badge(title: str) -> str:
    text = str(title or "").strip()
    badges = {level.badge for level in REPUTATION_LEVELS}
    for badge in badges:
        if text.startswith(badge):
            return text[len(badge):].strip()
    return text


def _truncate_utf8(text: str, max_bytes: int) -> str:
    result = []
    used = 0
    for char in str(text or ""):
        size = len(char.encode("utf-8"))
        if used + size > max_bytes:
            break
        result.append(char)
        used += size
    return "".join(result).rstrip()


def adapt_group_title(title: str, score) -> tuple[str, bool]:
    base = strip_reputation_badge(title)
    badge = reputation_badge(score)
    prefix = f"{badge} "
    available = MAX_GROUP_TITLE_BYTES - len(prefix.encode("utf-8"))
    adapted_base = _truncate_utf8(base, max(0, available))
    return f"{prefix}{adapted_base}".strip(), adapted_base != base


def next_reputation_level(score) -> ReputationLevel | None:
    normalized = normalize_reputation(score)
    levels = sorted(REPUTATION_LEVELS, key=lambda item: item.threshold)
    return next(
        (level for level in levels if normalized < level.threshold),
        None,
    )


def format_reputation(score) -> str:
    normalized = max(0, int(score or 0))
    title = reputation_title(normalized)
    next_level = next_reputation_level(normalized)
    if next_level is None:
        return f"{normalized}/{REPUTATION_MAX}（{title}）"
    return (
        f"{normalized}/{REPUTATION_MAX}（{title}，"
        f"距{next_level.title}还差{next_level.threshold - normalized}）"
    )


__all__ = [
    "ADMIN_CANDIDATE_REPUTATION",
    "DAILY_INVITE_REPUTATION_LIMIT",
    "MAX_GROUP_TITLE_BYTES",
    "REPUTATION_MAX",
    "REPUTATION_LEVELS",
    "ReputationLevel",
    "TOPIC_PROPOSAL_REPUTATION",
    "format_reputation",
    "format_reputation_name",
    "adapt_group_title",
    "normalize_reputation",
    "next_reputation_level",
    "reputation_badge",
    "reputation_level",
    "reputation_title",
    "strip_reputation_badge",
]
