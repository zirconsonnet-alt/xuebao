"""群级表情库的存储与媒体辅助。"""

from .media import (
    ImageSourceError,
    VISION_INDEX_PROMPT,
    merge_tags,
    parse_library_args,
    parse_target_id,
    parse_vision_metadata,
    read_image_source,
    validate_image_bytes,
)
from .store import (
    FINGERPRINT_THRESHOLDS,
    FINGERPRINT_VERSION,
    MemeItem,
    MemeLibraryStore,
    compute_image_fingerprint,
    fingerprints_match,
    is_current_fingerprint,
)

_MIGRATION_EXPORTS = {
    "dry_run_meme_library_migration",
    "inventory_meme_library",
    "migrate_meme_library",
}


def __getattr__(name):
    if name in _MIGRATION_EXPORTS:
        import importlib

        module = importlib.import_module(f"{__name__}.migration")
        return getattr(module, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "FINGERPRINT_THRESHOLDS",
    "FINGERPRINT_VERSION",
    "ImageSourceError",
    "MemeItem",
    "MemeLibraryStore",
    "VISION_INDEX_PROMPT",
    "compute_image_fingerprint",
    "dry_run_meme_library_migration",
    "fingerprints_match",
    "inventory_meme_library",
    "is_current_fingerprint",
    "merge_tags",
    "migrate_meme_library",
    "parse_library_args",
    "parse_target_id",
    "parse_vision_metadata",
    "read_image_source",
    "validate_image_bytes",
]
