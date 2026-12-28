import asyncio
from collections import defaultdict
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

from src.services import natural_commands
from src.services._ai import group_reply
from src.services._ai import conversation_runtime
from src.services._ai.conversation_state import ConversationState
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.services._ai.group_reply import GroupReplyMixin
from src.services._memory import runtime as memory_runtime
from src.support.db import GroupDatabase


def event(message_id, text="雪豹，办一下", *, user=7):
    return GroupMessageEvent(
        time=100,
        self_id=99,
        post_type="message",
        message_type="group",
        sub_type="normal",
        user_id=user,
        group_id=123,
        message_id=message_id,
        message=Message(text),
        raw_message=text,
        font=0,
        sender={"user_id": user, "nickname": "群友", "role": "member"},
    )


class ReplyAssistant(GroupReplyMixin, AIAssistantDialogRuntimeMixin):
    server_type = "group"
    server_id = 123
    CHAT_BUFFER_MAX_MESSAGES = 10
    CHAT_BUFFER_MAX_LENGTH = 1500

    def __init__(self):
        self._config = {
            "group_mode": True,
            "rate_limit_enabled": False,
        }
        self._runtime_bot_self_id = "99"
        self._image_registry, self._video_registry = {}, {}
        self._image_counter = self._video_counter = 0
        self._chat_buffer = []
        self.msg_list = [{"role": "system", "content": "雪豹"}]
        self.user_reply_history = defaultdict(list)
        self.sent = []

    def _get_runtime_bot(self):
        return None

    def _get_service_manager(self):
        return None

    def _normalize_registry_media_url(self, url, media_type):
        return url

    def add_message(self, record):
        self.msg_list.append(record)

    def _record_group_text_output(self, *args, **kwargs):
        return None

    async def send(self, text, *args, **kwargs):
        if not str(text or "").strip():
            return None
        receipt = {"message_id": 1000 + len(self.sent)}
        self.sent.append(str(text))
        return receipt


@pytest.fixture
def memory_db(tmp_path, monkeypatch):
    db = memory_runtime.MemoryDatabase(tmp_path / "memory.db")
    monkeypatch.setattr(memory_runtime, "_memory_db", db)

    async def no_summary(*args, **kwargs):
        return None

    monkeypatch.setattr(memory_runtime, "maybe_update_summary", no_summary)
    monkeypatch.setattr(memory_runtime, "inject_memory_messages", lambda *args, **kwargs: [])
    try:
        yield db
    finally:
        db.close()


def _reply_with_tool(memory_db, *, message_id, tool_result, response=""):
    assistant = ReplyAssistant()

    async def get_response(context):
        context["_task_tool_results"] = [{
            "name": "probe",
            "result": tool_result,
        }]
        return response

    assistant._get_response = get_response
    result = asyncio.run(assistant.reply(
        event(message_id),
        {"_conversation_records": []},
    ))
    return result, memory_db.get_summary_inputs("99", "group", "123")


def test_pure_media_delivery_records_fact_once_without_fake_reply(memory_db):
    media = {
        "success": True,
        "delivered": True,
        "delivery": [{
            "kind": "image",
            "message_id": 501,
            "media": ["image"],
            "has_text": False,
            "progress": False,
        }],
    }
    result, rows = _reply_with_tool(memory_db, message_id=20, tool_result=media)
    assert result["delivered"] is True
    assert result["participation_recorded"] is True
    assert len(rows) == 1
    assert rows[0]["text"] == "雪豹，办一下"
    assert rows[0]["reply"] == "[交付事实：媒体=图片]"

    # 同一真实交付重复进入收尾时，不再形成第二条参与记录。
    result_again, rows = _reply_with_tool(memory_db, message_id=20, tool_result=media)
    assert result_again["participation_recorded"] is True
    assert len(rows) == 1


def test_tool_text_delivery_without_final_reply_records_fact(memory_db):
    text_tool = {
        "success": True,
        "delivered": True,
        "delivery": [{
            "kind": "message",
            "message_id": 502,
            "media": [],
            "has_text": True,
            "progress": False,
        }],
    }
    result, rows = _reply_with_tool(memory_db, message_id=21, tool_result=text_tool)
    assert result["delivered"] is True
    assert len(rows) == 1
    assert rows[0]["reply"] == "[交付事实：文字结果]"


def test_confirmed_tool_delivery_without_detail_uses_generic_fact(memory_db):
    confirmed = {
        "success": True,
        "delivered": True,
    }
    result, rows = _reply_with_tool(
        memory_db,
        message_id=22,
        tool_result=confirmed,
    )
    assert result["delivered"] is True
    assert len(rows) == 1
    assert rows[0]["reply"] == "[交付事实：已确认交付]"


@pytest.mark.parametrize(
    "tool_result",
    [
        {
            "success": False,
            "delivered": True,
            "delivery": [{"media": ["image"], "progress": False}],
        },
        {
            "success": True,
            "pending": True,
            "delivered": True,
            "delivery": [{"media": ["image"], "progress": False}],
        },
        {
            "success": True,
            "waiting_confirmation": True,
            "delivered": True,
            "delivery": [{"media": ["image"], "progress": False}],
        },
        {
            "success": True,
            "partial": True,
            "delivered": True,
            "delivery": [{"media": ["image"], "progress": False}],
        },
        {
            "success": True,
            "delivered": True,
            "delivery": [{
                "media": ["image"],
                "has_text": True,
                "progress": True,
            }],
        },
    ],
)
def test_failed_pending_confirming_partial_and_progress_do_not_record(
    memory_db,
    tool_result,
):
    result, rows = _reply_with_tool(
        memory_db,
        message_id=30,
        tool_result=tool_result,
    )
    assert not result["participation_recorded"]
    assert rows == []


def test_progress_only_final_text_is_not_recorded(memory_db):
    assistant = ReplyAssistant()

    async def get_response(context):
        return "正在生成，请稍等。"

    assistant._get_response = get_response
    result = asyncio.run(assistant.reply(
        event(31),
        {"_conversation_records": []},
    ))
    assert result["delivered"] is True
    assert not result["participation_recorded"]
    assert memory_db.get_summary_inputs("99", "group", "123") == []


def test_final_text_records_actual_reply_once(memory_db):
    assistant = ReplyAssistant()

    async def get_response(context):
        return "已经办好。"

    assistant._get_response = get_response
    config = {"_conversation_records": []}
    first = asyncio.run(assistant.reply(event(32), config))
    second = asyncio.run(assistant.reply(event(32), config))
    assert first["participation_recorded"] is True
    assert second["participation_recorded"] is True
    rows = memory_db.get_summary_inputs("99", "group", "123")
    assert len(rows) == 1
    assert rows[0]["reply"] == "已经办好。"


def test_native_command_without_final_text_records_media_fact_once(
    memory_db,
    monkeypatch,
):
    command = SimpleNamespace(cmd="测试媒体命令", handler_name="send_media")
    service = SimpleNamespace(group=SimpleNamespace(db=object()))

    async def get_service(*args, **kwargs):
        return service

    manager = SimpleNamespace(
        _service_classes={"probe": object()},
        get_service_commands=lambda kind: [command],
        get_service=get_service,
    )
    media_result = {
        "success": True,
        "delivered": True,
        "message": "",
        "delivery": [{
            "kind": "image",
            "message_id": 601,
            "media": ["image"],
            "has_text": False,
            "progress": False,
        }],
    }
    calls = []

    async def invoke(*args, **kwargs):
        calls.append(args)
        return dict(media_result)

    async def no_relay(*args, **kwargs):
        return ""

    monkeypatch.setattr(
        "src.services.operations.invoke_command",
        invoke,
    )
    monkeypatch.setattr(natural_commands, "_relay_native_result", no_relay)

    request = natural_commands.Request(command.cmd, tool="probe")
    first = asyncio.run(natural_commands.dispatch(
        manager,
        None,
        event(40, "做一个测试媒体命令"),
        None,
        None,
        request,
        on_match=lambda: None,
    ))
    second = asyncio.run(natural_commands.dispatch(
        manager,
        None,
        event(40, "做一个测试媒体命令"),
        None,
        None,
        request,
        on_match=lambda: None,
    ))
    assert first is True and second is True
    assert len(calls) == 2
    rows = memory_db.get_summary_inputs("99", "group", "123")
    assert len(rows) == 1
    assert rows[0]["reply"] == "[交付事实：媒体=图片]"


def test_proactive_interjection_delivery_is_recorded_once(memory_db, tmp_path, monkeypatch):
    db = GroupDatabase(123, tmp_path)
    now = [1_800_000_000.0]
    state = ConversationState(db, 99, clock=lambda: now[0], group_id=123)
    record = state.observe(event(50, "这段配器很有意思", user=7))
    state.queue_interjection_candidate(record, task_id="chat:50")
    now[0] += 121
    assistant = SimpleNamespace(
        server_type="group",
        server_id=123,
        _runtime_bot_self_id="99",
        _conversation_state=state,
    )
    service = SimpleNamespace(
        enabled=True,
        participation_mode="natural",
    )

    async def judged(*args, **kwargs):
        return {
            "text": "这段弦乐的层次确实很清楚。",
            "receipt": {"message_id": 801},
            "delivered": True,
        }

    monkeypatch.setattr(conversation_runtime, "_judge_and_reply", judged)
    try:
        asyncio.run(conversation_runtime._process_interjection_candidate(
            service,
            assistant,
            state,
            7,
            50,
        ))
        rows = memory_db.get_summary_inputs("99", "group", "123")
        assert len(rows) == 1
        assert rows[0]["message_id"] == "50"
        assert rows[0]["reply"] == "这段弦乐的层次确实很清楚。"
    finally:
        db.conn.close()
