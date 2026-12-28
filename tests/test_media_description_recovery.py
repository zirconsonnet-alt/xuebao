import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.services._ai import conversation_state as conversation_state_module
from src.services._ai.group_state import GroupStateMixin
from src.services._ai.conversation_state import ConversationState
from src.services._vision.tools import VisionToolMixin
from src.support.db import GroupDatabase


@pytest.fixture(autouse=True)
def _clear_conversation_state_cache():
    conversation_state_module._states.clear()
    yield
    conversation_state_module._states.clear()


class MediaStateAssistant(GroupStateMixin):
    def __init__(self, db, *, bot_id=99, group_id=123):
        self._assistant_group_db = db
        self._assistant_group = SimpleNamespace(group_id=group_id, db=db)
        self.bot_self_id = str(bot_id)
        self.server_id = group_id
        self._pending_media_description_tasks = {}
        self._pending_media_description_meta = {}
        self._completed_media_description_results = {}
        self._completed_media_description_meta = {}
        self._completed_media_description_order = []
        self.sent = []

    async def send_quoted_text(self, text, message_id, **kwargs):
        self.sent.append(("quote", message_id, text))
        return {"message_id": 500 + len(self.sent)}

    async def send_text(self, text, **kwargs):
        self.sent.append(("text", kwargs.get("at_user_id"), text))
        return {"message_id": 500 + len(self.sent)}


def _request_context(message_id=42, user_id=7, bot_id=99):
    return {
        "self_id": bot_id,
        "group_id": 123,
        "user_id": user_id,
        "message_id": message_id,
        "message": "看看这个视频",
        "_task_id": f"task-{message_id}",
    }


def test_media_description_restart_marks_running_interrupted_and_blocks_same_request(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first = MediaStateAssistant(db)
        key = first.build_media_description_key("video", "https://example.invalid/a.mp4", "重点看结尾")
        task = SimpleNamespace(done=lambda: False)
        first.set_pending_media_description_task(
            key,
            task,
            media_type="video",
            media_id="vid_001",
            prompt="重点看结尾",
            request_context=_request_context(),
        )

        restarted = MediaStateAssistant(db)
        assert restarted.get_pending_media_description_task(key) is None
        rows = restarted.list_media_description_tasks()
        assert len(rows) == 1
        assert rows[0]["status"] == "interrupted"
        assert rows[0]["request"]["message_id"] == 42
        assert restarted.media_description_submission_blocked(
            key,
            request_context=_request_context(),
        )
        assert not restarted.media_description_submission_blocked(
            key,
            request_context=_request_context(message_id=43),
        )
    finally:
        db.conn.close()


def test_media_description_completed_result_is_delivered_once_after_restart(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first = MediaStateAssistant(db)
        key = first.build_media_description_key("video", "https://example.invalid/a.mp4", "")
        first.set_pending_media_description_task(
            key,
            SimpleNamespace(done=lambda: False),
            media_type="video",
            media_id="vid_001",
            request_context=_request_context(),
        )
        first.set_completed_media_description(
            key,
            "视频里一只白猫从窗台跳下。",
            media_type="video",
            media_id="vid_001",
            request_context=_request_context(),
        )

        restarted = MediaStateAssistant(db)
        summary = asyncio.run(restarted.recover_media_description_tasks())

        assert summary["delivered"] == 1
        assert restarted.sent == [("quote", 42, "视频里一只白猫从窗台跳下。")]
        state = restarted.list_media_description_tasks(include_delivered=True)
        assert state[0]["status"] == "delivered"
        assert restarted.get_completed_media_description(key) == "视频里一只白猫从窗台跳下。"

        summary_again = asyncio.run(restarted.recover_media_description_tasks())
        assert summary_again["delivered"] == 0
        assert len(restarted.sent) == 1
    finally:
        db.conn.close()


def test_media_description_completed_result_already_delivered_is_not_reposted(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first = MediaStateAssistant(db)
        key = first.build_media_description_key("image", "https://example.invalid/a.png", "")
        first.set_pending_media_description_task(
            key,
            SimpleNamespace(done=lambda: False),
            media_type="image",
            media_id="img_001",
            request_context=_request_context(message_id=44),
        )
        first.set_completed_media_description(
            key,
            "一张雪山照片。",
            media_type="image",
            media_id="img_001",
            request_context=_request_context(message_id=44),
        )
        db.upsert_service_state_entry(
            "ai",
            "conversation",
            "99:tasks",
            [
                {
                    "message_id": 44,
                    "user_id": 7,
                    "delivered": True,
                    "source_message_ids": [44],
                }
            ],
        )

        restarted = MediaStateAssistant(db)
        summary = asyncio.run(restarted.recover_media_description_tasks())

        assert summary["already_delivered"] == 1
        assert restarted.sent == []
        state = restarted.list_media_description_tasks(include_delivered=True)[0]
        assert state["status"] == "delivered"
    finally:
        db.conn.close()


def test_media_description_interrupted_task_does_not_duplicate_provider_submit(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first = MediaStateAssistant(db)
        key = first.build_media_description_key("video", "https://example.invalid/a.mp4", "")
        first.set_pending_media_description_task(
            key,
            SimpleNamespace(done=lambda: False),
            media_type="video",
            media_id="vid_001",
            request_context=_request_context(),
        )
        restarted = MediaStateAssistant(db)
        vision = VisionToolMixin()
        calls = []

        async def describe(url, prompt=None):
            calls.append((url, prompt))
            return "这是重试后的视频描述。"

        with pytest.raises(RuntimeError, match="不会重复提交"):
            asyncio.run(
                vision._describe_media_with_pending_task(
                    ai_assistant=restarted,
                    media_type="video",
                    media_id="vid_001",
                    media_url="https://example.invalid/a.mp4",
                    prompt="",
                    describe_func=describe,
                    request_context=_request_context(),
                )
            )
        assert calls == []

        result = asyncio.run(
            vision._describe_media_with_pending_task(
                ai_assistant=restarted,
                media_type="video",
                media_id="vid_001",
                media_url="https://example.invalid/a.mp4",
                prompt="",
                describe_func=describe,
                request_context=_request_context(message_id=43),
            )
        )
        assert result == "这是重试后的视频描述。"
        assert calls == [("https://example.invalid/a.mp4", None)]
    finally:
        db.conn.close()


def test_media_description_running_task_recovers_once_and_delivers_result(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first = MediaStateAssistant(db)
        key = first.build_media_description_key(
            "video",
            "https://example.invalid/recover.mp4",
            "重点看结尾",
        )
        first.set_pending_media_description_task(
            key,
            SimpleNamespace(done=lambda: False),
            media_type="video",
            media_id="vid_recover",
            prompt="重点看结尾",
            request_context=_request_context(message_id=47),
        )

        restarted = MediaStateAssistant(db)
        calls = []

        async def describe(media_type, media_url, prompt):
            calls.append((media_type, media_url, prompt))
            return "视频结尾出现了一只白猫。"

        summary = asyncio.run(
            restarted.recover_media_description_tasks(describe_func=describe)
        )

        assert calls == [(
            "video",
            "https://example.invalid/recover.mp4",
            "重点看结尾",
        )]
        assert summary["recovered"] == 1
        assert summary["delivered"] == 1
        assert restarted.sent == [("quote", 47, "视频结尾出现了一只白猫。")]
        state = restarted.list_media_description_tasks(include_delivered=True)[0]
        assert state["status"] == "delivered"
        assert state["recovery_attempts"] == 1

        async def forbidden_describe(*_args):
            pytest.fail("completed 或已投递结果不得再次调用识别")

        again = asyncio.run(
            restarted.recover_media_description_tasks(
                describe_func=forbidden_describe,
            )
        )
        assert again["recovered"] == 0
        assert calls == [(
            "video",
            "https://example.invalid/recover.mp4",
            "重点看结尾",
        )]
        assert restarted.get_completed_media_description(key) == "视频结尾出现了一只白猫。"
    finally:
        db.conn.close()


def test_media_description_recovery_attempt_is_not_replayed_after_crash(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first = MediaStateAssistant(db)
        key = first.build_media_description_key(
            "image",
            "https://example.invalid/fail-once.png",
            "",
        )
        first.set_pending_media_description_task(
            key,
            SimpleNamespace(done=lambda: False),
            media_type="image",
            media_id="img_fail_once",
            request_context=_request_context(message_id=48),
        )

        restarted = MediaStateAssistant(db)
        calls = []

        async def fail(*_args):
            calls.append("attempt")
            raise RuntimeError("视觉上游暂时不可用")

        summary = asyncio.run(
            restarted.recover_media_description_tasks(describe_func=fail)
        )
        assert summary["failed"] == 1
        assert calls == ["attempt"]

        restarted_again = MediaStateAssistant(db)

        async def forbidden(*_args):
            pytest.fail("一次恢复尝试失败后不得自动重放")

        second = asyncio.run(
            restarted_again.recover_media_description_tasks(
                describe_func=forbidden,
            )
        )
        assert second["recovered"] == 0
        assert calls == ["attempt"]
    finally:
        db.conn.close()


def test_restore_media_description_tasks_uses_vision_service(tmp_path, monkeypatch):
    from src.services._ai import assistant as assistant_module
    from src.services._ai import group_state as group_state_module

    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first = MediaStateAssistant(db)
        key = first.build_media_description_key(
            "image",
            "https://example.invalid/startup.png",
            "",
        )
        first.set_pending_media_description_task(
            key,
            SimpleNamespace(done=lambda: False),
            media_type="image",
            media_id="img_startup",
            request_context=_request_context(message_id=49),
        )
        restarted = MediaStateAssistant(db)
        described = []

        class Vision:
            async def _describe_image_api(self, image_url, prompt=None):
                described.append((image_url, prompt))
                return "启动恢复后看到的雪山。"

        vision = Vision()
        group = SimpleNamespace(group_id=123, db=db)

        async def get_service(*args, **kwargs):
            return vision

        manager = SimpleNamespace(
            get_group=lambda group_id, self_id=None: group,
            get_service=get_service,
        )
        assistant_manager = SimpleNamespace(
            get_group_server=lambda group_id, self_id=None: restarted,
        )
        monkeypatch.setattr(
            assistant_module,
            "get_ai_assistant_manager",
            lambda: assistant_manager,
        )

        recovered = asyncio.run(
            group_state_module.restore_media_description_tasks(
                SimpleNamespace(self_id=99),
                manager,
                [123],
            )
        )

        assert recovered == 1
        assert described == [("https://example.invalid/startup.png", None)]
        assert restarted.sent == [("quote", 49, "启动恢复后看到的雪山。")]
    finally:
        db.conn.close()


def test_media_description_state_is_isolated_by_bot_id(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        bot_a = MediaStateAssistant(db, bot_id=99)
        bot_b = MediaStateAssistant(db, bot_id=100)
        key = bot_a.build_media_description_key("image", "https://example.invalid/a.png", "")
        bot_a.set_pending_media_description_task(
            key,
            SimpleNamespace(done=lambda: False),
            media_type="image",
            media_id="img_001",
            request_context=_request_context(bot_id=99),
        )
        bot_b.set_pending_media_description_task(
            key,
            SimpleNamespace(done=lambda: False),
            media_type="image",
            media_id="img_002",
            request_context=_request_context(bot_id=100),
        )

        assert bot_a.list_media_description_tasks()[0]["media_id"] == "img_001"
        assert bot_b.list_media_description_tasks()[0]["media_id"] == "img_002"
    finally:
        db.conn.close()


def test_normal_conversation_delivery_marks_media_result_delivered(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        assistant = MediaStateAssistant(db)
        key = assistant.build_media_description_key("image", "https://example.invalid/a.png", "")
        assistant.set_pending_media_description_task(
            key,
            SimpleNamespace(done=lambda: False),
            media_type="image",
            media_id="img_001",
            request_context=_request_context(message_id=45),
        )
        assistant.set_completed_media_description(
            key,
            "一张海边照片。",
            media_type="image",
            media_id="img_001",
            request_context=_request_context(message_id=45),
        )
        state = ConversationState(db, 99, group_id=123)
        state.complete(
            {"message_id": 45, "user_id": 7, "text": "看看这张图"},
            reply="这是一张海边照片。",
            response_id=321,
            sent=True,
        )

        row = assistant.list_media_description_tasks(include_delivered=True)[0]
        assert row["status"] == "delivered"
        assert row["response_id"] == 321
        restarted = MediaStateAssistant(db)
        assert asyncio.run(restarted.recover_media_description_tasks())["delivered"] == 0
        assert restarted.sent == []
    finally:
        db.conn.close()
