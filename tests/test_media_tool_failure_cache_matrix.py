"""Media understanding failures must not be reported as success or cached."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import Message

from src.services._ai.context_retrieval import inspect_message_media_tool
from src.services._ai.group_state import GroupStateMixin
from src.services._vision import tools as vision_tools
from src.services._vision.tools import VisionToolMixin
from src.support.core import ToolDefinition, ToolRegistry


class CacheAssistant(GroupStateMixin):
    def __init__(self, cache_dir):
        self._media_cache_dir = cache_dir
        self._media_cache_dir.mkdir(parents=True, exist_ok=True)
        self._media_cache_files = []
        self._pending_media_description_tasks = {}
        self._pending_media_description_meta = {}
        self._completed_media_description_results = {}
        self._completed_media_description_meta = {}
        self._completed_media_description_order = []

    async def send_text(self, text):
        return None


def _event(text="看看这张图"):
    return SimpleNamespace(
        self_id=99,
        group_id=123,
        user_id=7,
        message_id=42,
        message_type="group",
        reply=None,
        get_message=lambda: Message(text),
    )


def _failure_result(factory, outcome):
    if outcome == "timeout":
        raise TimeoutError("vision provider timed out")
    if outcome == "empty":
        return ""
    if outcome == "blank":
        return "   "
    if outcome == "none":
        return None
    return factory()


def _registry_for(service, variant, assistant, event):
    tool_name = {
        "image": "describe_image",
        "video": "describe_video",
        "avatar": "describe_user_avatar",
        "inspect_image": "inspect_message_media",
        "inspect_video": "inspect_message_media",
    }[variant]

    async def handler(args, context):
        if variant == "image":
            return await service.describe_image_core(
                user_id=7,
                group_id=123,
                image_id="img_001",
                image_registry={"img_001": "https://example.invalid/image.png"},
                ai_assistant=context["ai_assistant"],
            )
        if variant == "video":
            return await service.describe_video_core(
                user_id=7,
                group_id=123,
                video_id="vid_001",
                video_registry={"vid_001": "https://example.invalid/video.mp4"},
                ai_assistant=context["ai_assistant"],
            )
        if variant == "avatar":
            return await service.describe_avatar_core(
                user_id=7,
                group_id=123,
                ai_assistant=context["ai_assistant"],
            )
        media_type = "image" if variant == "inspect_image" else "video"
        return await inspect_message_media_tool(
            {"message_id": 55, "media_type": media_type},
            context,
        )

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            name=tool_name,
            description="media description",
            parameters={"type": "object", "properties": {}},
            handler=handler,
        )
    )
    return registry, tool_name


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "variant",
    ["image", "video", "avatar", "inspect_image", "inspect_video"],
)
@pytest.mark.parametrize("outcome", ["error", "empty", "blank", "none", "timeout"])
async def test_media_failure_matrix_never_succeeds_or_writes_cache(
    variant,
    outcome,
    tmp_path,
    monkeypatch,
):
    assistant = CacheAssistant(tmp_path / "media_cache")
    service = VisionToolMixin()
    error_messages = {
        "image": lambda: "图片识别失败: upstream error",
        "video": lambda: "视频识别失败: upstream error",
        "avatar": lambda: "❌ 图片识别失败: upstream error",
        "inspect_image": lambda: "图片识别失败: upstream error",
        "inspect_video": lambda: "视频识别失败: upstream error",
    }

    async def describe_image(url, prompt=None):
        return _failure_result(error_messages[variant], outcome)

    async def describe_video(url, prompt=None):
        return _failure_result(error_messages[variant], outcome)

    service._describe_image_api = describe_image
    service._describe_video_api = describe_video
    monkeypatch.setattr(
        vision_tools,
        "Group",
        SimpleNamespace(
            get_user_img=AsyncMock(
                return_value="https://example.invalid/avatar.png"
            )
        ),
    )

    media_type = "video" if variant == "inspect_video" else "image"
    bot = SimpleNamespace(
        get_msg=AsyncMock(
            return_value={
                "message_id": 55,
                "group_id": 123,
                "sender": {"user_id": 8},
                "message": [
                    {
                        "type": media_type,
                        "data": {
                            "url": f"https://example.invalid/{media_type}.bin"
                        },
                    }
                ],
            }
        )
    )
    manager = SimpleNamespace(get_service=AsyncMock(return_value=service))
    registry, tool_name = _registry_for(
        service,
        variant,
        assistant,
        _event(),
    )
    context = {
        "event": _event(),
        "group_id": 123,
        "user_id": 7,
        "self_id": 99,
        "ai_assistant": assistant,
        "bot": bot,
        "service_manager": manager if variant.startswith("inspect_") else None,
    }

    result = await registry.execute_tool(tool_name, {}, context)

    assert result["success"] is False, (variant, outcome, result)
    assert assistant._pending_media_description_tasks == {}
    assert assistant._pending_media_description_meta == {}
    assert assistant._completed_media_description_results == {}
    assert assistant._completed_media_description_meta == {}
    assert assistant._completed_media_description_order == []
    assert list(assistant._media_cache_dir.iterdir()) == []
    assert assistant._media_cache_files == []


@pytest.mark.asyncio
@pytest.mark.parametrize("variant", ["image", "video"])
async def test_successful_media_description_is_cached_once(
    variant,
    tmp_path,
):
    assistant = CacheAssistant(tmp_path / "media_cache")
    service = VisionToolMixin()
    describe = AsyncMock(return_value="一只猫坐在窗台上。")
    service._describe_image_api = describe
    service._describe_video_api = describe
    registry, tool_name = _registry_for(
        service,
        variant,
        assistant,
        _event(),
    )
    context = {
        "event": _event(),
        "group_id": 123,
        "user_id": 7,
        "self_id": 99,
        "ai_assistant": assistant,
        "service_manager": None,
    }

    first = await registry.execute_tool(tool_name, {}, context)
    second = await registry.execute_tool(tool_name, {}, context)

    assert first["success"] is True
    assert second["success"] is True
    assert describe.await_count == 1
    assert len(assistant._completed_media_description_results) == 1
    assert assistant._pending_media_description_tasks == {}
