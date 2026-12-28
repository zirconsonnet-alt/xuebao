import asyncio
import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.services._meme_library import (
    FINGERPRINT_VERSION,
    ImageSourceError,
    MemeLibraryStore,
    parse_library_args,
    parse_vision_metadata,
    validate_image_bytes,
)


def _png_bytes(color: str = "red") -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), color).save(buffer, format="PNG")
    return buffer.getvalue()


def test_meme_library_store_deduplicates_searches_and_updates(tmp_path: Path):
    store = MemeLibraryStore(tmp_path / "group-1", 1001)
    image_bytes = _png_bytes()

    item, created = store.add_image(
        image_bytes,
        suffix=".png",
        media_type="png",
        category="无语",
        tags=("猫猫",),
        source_user_id=42,
    )
    duplicate, duplicate_created = store.add_image(
        image_bytes,
        suffix=".png",
        media_type="png",
        category="开心",
        tags=("重复",),
        source_user_id=99,
    )

    assert created is True
    assert duplicate_created is False
    assert duplicate.id == item.id
    assert store.path_for(item).read_bytes() == image_bytes

    updated = store.update_metadata(
        item.id,
        caption="猫咪抬头表示疑惑",
        tags=("猫猫", "疑惑", "无语"),
    )
    assert updated.caption == "猫咪抬头表示疑惑"
    assert updated.tags == ("猫猫", "疑惑", "无语")

    results = store.search("疑惑", limit=5)
    assert results
    assert results[0][0].id == item.id
    assert results[0][1] >= 20
    assert store.search("疑惑", category="开心") == []
    assert store.categories() == [("无语", 1)]
    assert store.stats() == {"items": 1, "bytes": len(image_bytes)}

    assert store.delete(item.id) is True
    assert store.get(item.id) is None
    assert not store.path_for(item).exists()


def test_meme_library_is_isolated_by_group_root(tmp_path: Path):
    first = MemeLibraryStore(tmp_path / "group-1", 1001)
    second = MemeLibraryStore(tmp_path / "group-2", 1002)

    first_item, first_created = first.add_image(
        _png_bytes("red"),
        suffix=".png",
        media_type="png",
        category="开心",
        caption="红色团子",
    )
    second_item, second_created = second.add_image(
        _png_bytes("blue"),
        suffix=".png",
        media_type="png",
        category="难过",
        caption="蓝色团子",
    )

    assert first_created and second_created
    assert first.get(first_item.id).category == "开心"
    assert second.get(second_item.id).category == "难过"
    assert first.search("蓝色") == []
    assert second.search("红色") == []
    assert first.path_for(first_item) != second.path_for(second_item)


def test_store_recomputes_outdated_fingerprint_before_perceptual_lookup(tmp_path: Path):
    store = MemeLibraryStore(tmp_path, 1001)
    try:
        item, created = store.add_image(
            _png_bytes("red"),
            suffix=".png",
            media_type="png",
            category="开心",
        )
        assert created is True
        with store.conn:
            store.conn.execute(
                """
                UPDATE meme_items
                SET fingerprint_version = 1, fingerprint = ?
                WHERE id = ?
                """,
                (json.dumps({"version": 1, "kind": "static"}), item.id),
            )

        buffer = io.BytesIO()
        Image.new("RGB", (32, 32), "red").save(buffer, format="JPEG", quality=45)
        duplicate, duplicate_created = store.add_image(
            buffer.getvalue(),
            suffix=".jpg",
            media_type="jpeg",
            category="开心",
        )

        assert duplicate_created is False
        assert duplicate.id == item.id
        refreshed = store.get(item.id)
        assert refreshed.fingerprint_version == FINGERPRINT_VERSION
        assert refreshed.fingerprint["version"] == FINGERPRINT_VERSION
    finally:
        store.conn.close()


def test_meme_library_metadata_and_image_validation():
    category, tags = parse_library_args("无语，#猫猫，疑惑 猫猫")
    assert category == "无语"
    assert tags == ["猫猫", "疑惑"]

    caption, tags = parse_vision_metadata(
        '```json\n{"caption":"猫咪歪头","tags":["疑惑","猫猫","疑惑"]}\n```'
    )
    assert caption == "猫咪歪头"
    assert tags == ["疑惑", "猫猫"]

    media_type, suffix, width, height = validate_image_bytes(_png_bytes())
    assert (media_type, suffix, width, height) == ("png", ".png", 32, 32)

    try:
        validate_image_bytes(b"not an image")
    except ImageSourceError as exc:
        assert "可识别" in str(exc)
    else:
        raise AssertionError("invalid image bytes should be rejected")


def test_meme_library_tools_and_admin_commands_are_registered():
    MemeService = _load_meme_service_class()

    assert MemeService.search_stored_memes_core.__ai_tool__["name"] == "search_memes"
    assert MemeService.send_meme_core.__ai_tool__["name"] == "send_meme"
    assert MemeService.add_stored_meme.__service_action__["require_admin"] is True
    assert MemeService.delete_stored_meme.__service_action__["require_admin"] is True
    assert MemeService.add_stored_meme.__service_action__["cmd"] == "表情库添加"
    assert MemeService.search_stored_memes.__service_action__["cmd"] == "表情库搜索"


def _load_meme_service_class():
    import nonebot

    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.services.meme import MemeService

    return MemeService


def test_meme_service_saves_and_searches_from_message_image(tmp_path: Path):
    MemeService = _load_meme_service_class()
    image_path = tmp_path / "source.png"
    image_path.write_bytes(_png_bytes("green"))
    arg = Message(MessageSegment.image(image_path.as_uri()))
    event = SimpleNamespace(
        user_id=12345,
        get_message=lambda: arg,
    )
    service = object.__new__(MemeService)
    service.group = SimpleNamespace(
        group_path=tmp_path / "group-root",
        group_id=2001,
    )
    service._library = MemeLibraryStore(service.group.group_path, 2001)
    service._config = {"enabled": True}

    with patch.object(
        MemeService,
        "_describe_library_item",
        new=AsyncMock(return_value=("绿色团子", ["开心"])),
    ):
        item, created, labeled = asyncio.run(
            service._save_library_image(
                event=event,
                arg=arg,
                bot=None,
            )
        )

    assert created is True
    assert labeled is True
    assert item.category == "未分类"
    assert item.tags == ("开心",)
    result = asyncio.run(
        service.search_stored_memes_core(
            user_id=12345,
            group_id=2001,
            query="绿色团子",
        )
    )
    assert result["success"] is True
    assert result["data"]["items"][0]["id"] == item.id
