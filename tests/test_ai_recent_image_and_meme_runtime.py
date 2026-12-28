"""最近图片回查、自然语言收藏表情与再发送回归。"""

import asyncio
import io
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from PIL import Image

from src.services._ai import conversation_state as conversation_state_module
from src.services._ai.conversation_state import ConversationState, get_conversation_state
from src.services._ai.message_references import _reference, prepare_reference_context
from src.services._ai.native_media import native_content
from src.services._meme_library.store import MemeLibraryStore
from src.support.db import GroupDatabase


def _png(color="red"):
    stream = io.BytesIO()
    Image.new("RGB", (24, 24), color).save(stream, format="PNG")
    return stream.getvalue()


def _image_event(message_id, user_id, url, *, self_id=99, group_id=123, text=""):
    message = Message(MessageSegment.image(url))
    if text:
        message = Message(text) + message
    return NS(
        self_id=self_id, group_id=group_id, user_id=user_id, message_id=message_id,
        reply=None, sender=NS(user_id=user_id, nickname="Haki", card="Haki the Immortal", role="owner"),
        get_message=lambda m=message: m, is_tome=lambda: False,
    )


def _text_event(message_id, user_id, text, *, self_id=99, group_id=123):
    message = Message(text)
    return NS(
        self_id=self_id, group_id=group_id, user_id=user_id, message_id=message_id,
        reply=None, sender=NS(user_id=user_id, nickname="Haki", card="Haki the Immortal", role="owner"),
        get_message=lambda: message, is_tome=lambda: False,
    )


class _ArrayMsgBot:
    """模拟 NapCat messagePostFormat=array 的 get_msg 原始响应。"""

    def __init__(self, payload):
        self.payload = payload
        self.reads = []

    async def get_msg(self, *, message_id):
        self.reads.append(message_id)
        return self.payload


def _napcat_payload(message_id, user_id, url, *, group_id=123):
    return {
        "message_type": "group", "message_id": message_id, "group_id": group_id,
        "time": 1798379771, "sender": {"user_id": user_id, "nickname": "Haki the Immortal"},
        "message": [{"type": "image", "data": {
            "file": "A630A0CA03ADC6955D74AA9045A07E23.jpg", "sub_type": 1, "summary": "[动画表情]", "url": url,
        }}],
    }


@pytest.mark.asyncio
async def test_array_format_get_msg_recovers_quoted_image_and_attaches_native(monkeypatch):
    from src.services._meme_library import media
    url = "https://multimedia.nt.qq.com.cn/download?appid=1407&fileid=abc"
    payload = _napcat_payload(804552898, 7, url)
    assert _reference(payload, 804552898)["images"] == [url]
    bot = _ArrayMsgBot(payload)
    monkeypatch.setattr(media, "_read_remote_image", AsyncMock(return_value=_png()))

    class Assistant:
        _image_registry = {}
        def _get_runtime_bot(self):
            return bot
        def register_image(self, image_url):
            key = f"img_{len(self._image_registry) + 1}"
            self._image_registry[key] = image_url
            return key
        def register_video(self, video_url):
            return ""

    assistant = Assistant()
    event = _text_event(1174471242, 7, "那算了，雪豹我刚刚发的这个图片是什么？")
    event.original_message = Message(MessageSegment.reply(804552898) + event.get_message())
    config = {"_conversation_records": [],
              "_conversation_user_text": event.get_message().extract_plain_text()}
    resolved = await prepare_reference_context(assistant, event, config)
    assert not resolved.get("_reference_clarification")
    assert resolved.get("_reference_target_id") == 804552898
    assert bot.reads == [804552898]
    assert any(row.get("images") == [url] for row in resolved["_conversation_records"])
    context = {
        "event": event, "bot": bot, "service_config": resolved,
        "image_registry": {key: value for key, value in assistant._image_registry.items()},
        "message": event.get_message().extract_plain_text(),
    }
    parts = await native_content(context, "deepseek-chat", None)
    assert any(part.get("type") == "image_url" for part in parts)
    assert any("引用消息 804552898" in str(part) for part in parts)


@pytest.mark.asyncio
async def test_local_request_no_longer_intercepts_meme_save_and_tool_saves_by_message_id(tmp_path, monkeypatch):
    import nonebot
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.services import local_interactions, meme
    from src.services.meme import MemeService
    from src.support import authorization

    group_id = 880123
    db = GroupDatabase(group_id, tmp_path)
    group = NS(group_id=group_id, db=db, group_path=tmp_path,
               send_msg=AsyncMock(return_value={"message_id": 500}),
               get_group_member_info=AsyncMock(return_value={"role": "owner"}))
    service = object.__new__(MemeService)
    service.group = group
    service._config = {"enabled": True}
    service._library = MemeLibraryStore(tmp_path, group_id)
    service._send_library_item = AsyncMock(return_value={"message_id": 88})
    manager = NS(get_group=lambda gid, **kw: group,
                 get_service=AsyncMock(return_value=service))
    url = "https://multimedia.nt.qq.com.cn/download?appid=1407&fileid=collect"
    image_event = _image_event(804552898, 7, url, group_id=group_id)
    state = get_conversation_state(group, 99)
    state.recent.clear()
    state.observe(image_event)
    reloaded = ConversationState(group.db, 99, group_id=group_id)
    assert reloaded.recent[-1]["images"] == [] and reloaded.recent[-1]["image_count"] == 1
    conversation_state_module._states[(99, group_id)] = reloaded
    bot = _ArrayMsgBot(_napcat_payload(804552898, 7, url, group_id=group_id))
    monkeypatch.setattr(meme, "read_image_source", AsyncMock(return_value=_png()))
    approvals = []

    async def capture(group_obj, event, subject, preview, execute):
        approvals.append((subject, preview, execute))
        return {"success": False, "pending": True, "terminal": True, "delivered": True,
                "message": "已发送预演，等待本人确认，尚未执行。"}

    monkeypatch.setattr(authorization, "offer", capture)
    try:
        collect_event = _text_event(781289253, 7, "雪豹，你能不能收藏这个表情包？", group_id=group_id)
        matcher = Mock()
        assert not await local_interactions.group_request(manager, bot, collect_event, matcher)
        matcher.stop_propagation.assert_not_called()
        pending = await service.save_meme_core(
            user_id=7, group_id=group_id, tags="", target_message_id=804552898,
            _tool_context={"event": collect_event, "bot": bot},
        )
        assert pending["pending"] is True and len(approvals) == 1
        assert approvals[0][0] == "收藏表情"
        assert "仅本群可见" in approvals[0][1] and url not in approvals[0][1]
        assert service.library.stats()["items"] == 0
        await approvals[0][2]()
        assert service.library.stats()["items"] == 1
        item = service.library.get(1)
        assert service._state_entry("automation", "last_item") is None
        assert service._state_entry("automation", "last_item:7") is None
        sent = await service.send_meme_core(user_id=7, group_id=group_id, target=str(item.id))
        assert sent["success"] is True and sent["data"]["id"] == item.id
        service._send_library_item.assert_awaited_once()
        missing = await service.send_meme_core(user_id=7, group_id=group_id, target="")
        assert missing["success"] is False and "search_memes" in missing["message"]
        send_matcher = Mock()
        send_event = _text_event(1174471242, 7, "雪豹，你能不能把这个表情包发出来？", group_id=group_id)
        assert not await local_interactions.group_request(manager, bot, send_event, send_matcher)
        send_matcher.stop_propagation.assert_not_called()
    finally:
        conversation_state_module._states.pop((99, group_id), None)
        service._library.conn.close()
        db.conn.close()


@pytest.mark.asyncio
async def test_save_meme_tool_uses_resolved_image_and_confirm_then_send_without_id(tmp_path, monkeypatch):
    import nonebot
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.services import meme
    from src.services.meme import MemeService
    from src.support import authorization

    group_id = 880124
    db = GroupDatabase(group_id, tmp_path)
    group = NS(group_id=group_id, db=db, group_path=tmp_path, send_msg=AsyncMock(),
               get_group_member_info=AsyncMock(return_value={"role": "owner"}))
    service = object.__new__(MemeService)
    service.group = group
    service._config = {"enabled": True}
    service._library = MemeLibraryStore(tmp_path, group_id)
    service._send_library_item = AsyncMock(return_value={"message_id": 90})
    url = "https://multimedia.nt.qq.com.cn/download?appid=1407&fileid=tool"
    event = _text_event(781289253, 7, "雪豹，你能不能收藏这个表情包？", group_id=group_id)
    context = {
        "event": event, "bot": None,
        "service_config": {
            "_reference_target_ids": [804552898], "_reference_image_ids": ["img_1"],
            "_conversation_records": [{"message_id": 804552898, "images": [url], "image_ids": ["img_1"]}],
        },
        "image_registry": {"img_1": url},
    }
    monkeypatch.setattr(meme, "read_image_source", AsyncMock(return_value=_png("blue")))
    approvals = []

    async def capture(group_obj, ev, subject, preview, execute):
        approvals.append((subject, preview, execute))
        return {"success": False, "pending": True, "terminal": True, "delivered": True}

    monkeypatch.setattr(authorization, "offer", capture)
    try:
        pending = await service.save_meme_core(user_id=7, group_id=group_id, tags="", _tool_context=context)
        assert pending["pending"] is True and len(approvals) == 1
        assert approvals[0][0] == "收藏表情"
        assert service.library.stats()["items"] == 0
        await approvals[0][2]()
        assert service.library.stats()["items"] == 1
        assert service._state_entry("automation", "last_item") is None
        missing = await service.send_meme_core(user_id=7, group_id=group_id, target="")
        assert missing["success"] is False
        sent = await service.send_meme_core(user_id=7, group_id=group_id, target="1")
        assert sent["success"] is True and sent["data"]["id"] == 1
        service._send_library_item.assert_awaited_once()

        group.get_group_member_info.return_value = {"role": "member"}
        denied = await service.request_save_image(event=event, sources=[url])
        assert not denied["success"] and "管理员" in denied["message"]
    finally:
        service._library.conn.close()
        db.conn.close()


def test_recent_assistant_replies_reach_group_background_for_correction():
    from src.services._ai.conversation_runtime import _recent_assistant_replies
    from src.services._ai.group_reply import BACKGROUND_FOLLOWUP_RULE, _conversation_background
    from src.services._ai.model_requests import ModelRun

    record = {"time": 1798381586.5}
    tasks = [
        {"message_id": 1, "user_id": 9, "time": 1798381200.0, "delivered": True,
         "reply": "太久以前的回复", "response_id": 10},
        {"message_id": 2, "user_id": 8, "time": 1798381501.0, "delivered": True,
         "reply": "哈哈，是拟人豹训豹，不算严格意义的福瑞喵。", "response_id": 11},
        {"message_id": 3, "user_id": 7, "time": 1798381588.0, "delivered": True,
         "reply": "发送：[image]", "response_id": 12},
        {"message_id": 4, "user_id": 7, "time": 1798381590.0, "kind": "command",
         "delivered": True, "reply": "/签到 完成", "response_id": 13},
    ]
    replies = _recent_assistant_replies(tasks, record)
    assert [item["message_id"] for item in replies] == [11]
    assert replies[0]["reply_to_message_id"] == 2 and "严格意义" in replies[0]["reply"]
    background = _conversation_background({
        "_conversation_records": [{"message_id": 1579241634, "user_id": 7, "name": "Haki",
                                   "time": 1798381586.5, "text": "你应该说不算任何意义的福瑞喵"}],
        "_assistant_replies": replies,
        "_retrieval_manifest": {"note": "仅目录", "recent_media": []},
    })
    turns = background["recent_turns"]
    assert [(item["role"], item["message_id"]) for item in turns] == [
        ("assistant", 11), ("user", 1579241634),
    ]
    assert "严格意义" in turns[0]["text"] and "任何意义" in turns[1]["text"]
    assert background["retrieval_manifest"]["note"] == "仅目录"
    assert "recent_turns" in BACKGROUND_FOLLOWUP_RULE and "retrieval_manifest" in BACKGROUND_FOLLOWUP_RULE
    assert "新表述" in ModelRun(None, "normal").policy


def test_meme_search_finds_save_and_send_tools():
    from src.services._ai.tool_catalog import search_tool_names

    names = ["generate_meme", "list_memes", "save_meme", "search_memes", "send_meme", "query_farm"]
    context = {
        "_tool_catalog_descriptions": {
            "generate_meme": "生成表情包。根据关键词生成对应的表情包图片。",
            "list_memes": "列出可用的表情包关键词。",
            "save_meme": "把用户当前发送、引用或指定历史消息里的图片/表情包收藏保存到本群表情库。用户说收藏/保存这个表情包、保存这张图时调用。",
            "search_memes": "搜索本群表情库。传入想表达的情绪、动作或用途。",
            "send_meme": "从本群表情库按编号发送一张表情图片。",
            "query_farm": "按需查询雪豹农场。玩家问作物熟没熟时调用。",
        },
    }
    save = search_tool_names("收藏这个表情包", names, context, 6)
    assert save and save[0]["name"] == "save_meme"
    send = search_tool_names("把这个表情包发出来", names, context, 6)
    assert any(row["name"] == "send_meme" for row in send)
