import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.services._ai import conversation_state as conversation_state_module
from src.services import suno as suno_module
from src.services.suno import SunoService
from src.support.db import GroupDatabase


@pytest.fixture(autouse=True)
def _clear_conversation_state_cache():
    conversation_state_module._states.clear()
    yield
    conversation_state_module._states.clear()


def _make_service(db, tmp_path):
    sent = []

    async def send_msg(message):
        sent.append(message)
        return {"message_id": 700 + len(sent)}

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        db=db,
        send_msg=send_msg,
        temp_path=tmp_path,
    )
    service = SunoService.__new__(SunoService)
    service.group = group
    service._config = {
        "enabled": True,
        "base_url": "http://127.0.0.1:3000",
        "request_timeout_seconds": 30,
        "poll_interval_seconds": 1,
        "max_wait_seconds": 10,
    }
    uploads = []

    async def download(item):
        path = tmp_path / "song.mp3"
        path.write_bytes(b"audio")
        return path, "测试歌曲.mp3"

    def metadata(path, item):
        return None

    async def upload(path, file_name):
        uploads.append((Path(path).name, file_name))

    service._download_ready_audio_file = download
    service._write_mp3_artist_metadata = metadata
    service._upload_generated_audio_file = upload
    return service, sent, uploads


def _context(message_id=42):
    return {
        "self_id": 99,
        "group_id": 123,
        "user_id": 7,
        "message_id": message_id,
        "message": "帮我写一首关于雪山的歌",
        "_task_id": f"suno-task-{message_id}",
    }


def test_suno_pending_generation_is_persisted_and_resumed_without_second_post(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first, first_sent, first_uploads = _make_service(db, tmp_path)
        posts = []

        async def first_request_json(method, path, *, payload=None, params=None):
            assert method == "POST"
            posts.append((path, payload))
            return [
                {"id": "clip-1", "status": "streaming", "title": "雪山"},
                {"id": "clip-2", "status": "streaming", "title": "雪山 2"},
            ]

        async def first_poll(clip_ids):
            return [
                {"id": "clip-1", "status": "streaming", "title": "雪山"},
                {"id": "clip-2", "status": "streaming", "title": "雪山 2"},
            ]

        first._request_json = first_request_json
        first._poll_audio_information = first_poll
        pending = asyncio.run(
            first._generate_music_request(
                prompt="帮我写一首关于雪山的歌",
                send_output=True,
                request_context=_context(),
            )
        )

        assert pending["success"] is True
        assert pending["pending"] is True
        assert pending["data"]["stage"] == "pending_generation"
        assert pending["data"]["clip_ids"] == ["clip-1", "clip-2"]
        assert first_uploads == []
        row = db.list_service_state_entries("suno", "music_jobs")[0]
        assert row["value"]["status"] == "pending_generation"
        assert row["value"]["original_request"]["message_id"] == 42
        assert row["value"]["clip_ids"] == ["clip-1", "clip-2"]

        restarted, second_sent, second_uploads = _make_service(db, tmp_path)

        async def second_request_json(method, path, *, payload=None, params=None):
            assert method == "GET"
            assert path == "/api/get"
            assert params["ids"] == "clip-1,clip-2"
            return [
                {
                    "id": "clip-1",
                    "status": "complete",
                    "title": "雪山",
                    "audio_url": "https://example.invalid/clip-1.mp3",
                },
                {
                    "id": "clip-2",
                    "status": "complete",
                    "title": "雪山 2",
                    "audio_url": "https://example.invalid/clip-2.mp3",
                },
            ]

        restarted._request_json = second_request_json
        resumed = asyncio.run(
            restarted._generate_music_request(
                prompt="帮我写一首关于雪山的歌",
                send_output=True,
                request_context=_context(),
            )
        )

        assert len(posts) == 1
        assert resumed["success"] is True
        assert resumed["data"]["stage"] == "uploaded"
        assert resumed["data"]["uploaded"] is True
        assert restarted._load_generation_job(resumed["data"]["job_id"])["status"] == "uploaded"
        assert len(second_uploads) == 1
        assert any("已上传到群文件" in str(message) for message in second_sent)
    finally:
        db.conn.close()


def test_suno_submission_unknown_is_not_retried_as_duplicate(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first, _, _ = _make_service(db, tmp_path)
        posts = []

        async def failing_post(method, path, *, payload=None, params=None):
            posts.append((method, path))
            raise RuntimeError("上游超时，无法确认是否已受理")

        first._request_json = failing_post
        with pytest.raises(RuntimeError, match="无法确认"):
            asyncio.run(
                first._generate_music_request(
                    prompt="一首不确定提交结果的歌",
                    send_output=True,
                    request_context=_context(message_id=50),
                )
            )

        row = db.list_service_state_entries("suno", "music_jobs")[0]
        assert row["value"]["status"] == "submission_unknown"
        assert posts == [("POST", "/api/generate")]

        restarted, sent, uploads = _make_service(db, tmp_path)
        called = []

        async def forbidden_request(*args, **kwargs):
            called.append((args, kwargs))
            pytest.fail("submission_unknown 不得再次 POST 或续查")

        restarted._request_json = forbidden_request
        result = asyncio.run(
            restarted._generate_music_request(
                prompt="一首不确定提交结果的歌",
                send_output=True,
                request_context=_context(message_id=50),
            )
        )
        assert result["success"] is False
        assert result["pending"] is False
        assert result["data"]["stage"] == "submission_unknown"
        assert called == [] and uploads == [] and sent == []
    finally:
        db.conn.close()


def test_suno_restore_polls_existing_clips_uploads_and_notifies_without_post(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        service, sent, uploads = _make_service(db, tmp_path)
        requests = []

        async def request_json(method, path, *, payload=None, params=None):
            requests.append((method, path, params))
            assert method == "GET"
            return [
                {
                    "id": "clip-1",
                    "status": "complete",
                    "title": "归来的歌",
                    "audio_url": "https://example.invalid/ready.mp3",
                }
            ]

        service._request_json = request_json
        job_id = "suno:restore"
        db.upsert_service_state_entry(
            "suno",
            "music_jobs",
            job_id,
            {
                "job_id": job_id,
                "self_id": 99,
                "group_id": 123,
                "user_id": 7,
                "message_id": 60,
                "task_id": "task-60",
                "prompt": "归来的歌",
                "clip_ids": ["clip-1"],
                "items": [{"id": "clip-1", "status": "streaming", "title": "归来的歌"}],
                "status": "pending_generation",
                "stage": "pending_generation",
                "ready": False,
                "uploaded": False,
                "notified": False,
                "file_name": "",
                "response_id": None,
                "original_request": {
                    "self_id": 99,
                    "group_id": 123,
                    "user_id": 7,
                    "message_id": 60,
                    "task_id": "task-60",
                    "request_text": "帮我写一首归来的歌",
                },
                "request": {
                    "self_id": 99,
                    "group_id": 123,
                    "user_id": 7,
                    "message_id": 60,
                    "task_id": "task-60",
                    "request_text": "帮我写一首归来的歌",
                },
            },
        )

        manager = SimpleNamespace(
            get_group=lambda group_id, self_id=None: service.group,
            get_service=lambda *args, **kwargs: _async_value(service),
        )

        async def run():
            restored = await suno_module.restore_suno_generations(
                SimpleNamespace(self_id=99),
                manager,
                [123],
            )
            assert restored == 1
            workers = list(suno_module._generation_workers.values())
            assert workers
            await asyncio.gather(*workers)

        asyncio.run(run())

        assert requests and all(item[0] == "GET" for item in requests)
        assert len(uploads) == 1
        assert any("已上传到群文件" in str(message) for message in sent)
        final = db.get_service_state_entry("suno", "music_jobs", job_id)
        assert final["status"] == "uploaded"
        assert final["notified"] is True
        assert final["uploaded"] is True
    finally:
        db.conn.close()


async def _async_value(value):
    return value


def test_suno_progress_query_uses_message_id_and_never_posts(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        service, sent, uploads = _make_service(db, tmp_path)
        calls = []

        async def request_json(method, path, *, payload=None, params=None):
            calls.append((method, path, params))
            assert method == "GET"
            return [
                {
                    "id": "clip-1",
                    "status": "complete",
                    "title": "进度查询歌",
                    "audio_url": "https://example.invalid/progress.mp3",
                }
            ]

        service._request_json = request_json
        job_id = "suno:progress"
        db.upsert_service_state_entry(
            "suno",
            "music_jobs",
            job_id,
            {
                "job_id": job_id,
                "self_id": 99,
                "group_id": 123,
                "user_id": 7,
                "message_id": 70,
                "task_id": "task-70",
                "prompt": "进度查询歌",
                "clip_ids": ["clip-1"],
                "items": [{"id": "clip-1", "status": "streaming", "title": "进度查询歌"}],
                "status": "pending_generation",
                "stage": "pending_generation",
                "ready": False,
                "uploaded": False,
                "notified": False,
                "original_request": {
                    "self_id": 99,
                    "group_id": 123,
                    "user_id": 7,
                    "message_id": 70,
                    "task_id": "task-70",
                    "request_text": "帮我生成进度查询歌",
                },
                "request": {
                    "self_id": 99,
                    "group_id": 123,
                    "user_id": 7,
                    "message_id": 70,
                    "task_id": "task-70",
                    "request_text": "帮我生成进度查询歌",
                },
            },
        )

        result = asyncio.run(
            service.get_generation_progress_tool(
                user_id=7,
                group_id=123,
                message_id=70,
                _tool_context={"self_id": 99},
            )
        )

        assert result["success"] is True
        assert result["data"]["job_id"] == job_id
        assert result["data"]["status"] == "uploaded"
        assert len(uploads) == 1
        assert any("已上传到群文件" in str(message) for message in sent)
        assert calls and all(item[0] == "GET" for item in calls)
    finally:
        db.conn.close()


def test_suno_upload_attempt_failure_becomes_unknown_without_replay(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first, first_sent, _ = _make_service(db, tmp_path)
        posts = []

        async def first_request_json(method, path, *, payload=None, params=None):
            posts.append((method, path))
            assert method == "POST"
            return [{"id": "clip-1", "status": "streaming", "title": "待补传"}]

        async def first_poll(clip_ids):
            return [
                {
                    "id": "clip-1",
                    "status": "complete",
                    "title": "待补传",
                    "audio_url": "https://example.invalid/clip-1.mp3",
                }
            ]

        async def failing_upload(path, file_name):
            raise RuntimeError("群文件上传暂时失败")

        first._request_json = first_request_json
        first._poll_audio_information = first_poll
        first._upload_generated_audio_file = failing_upload
        failed = asyncio.run(
            first._generate_music_request(
                prompt="一首待补传的歌",
                send_output=True,
                request_context=_context(message_id=80),
            )
        )

        assert posts == [("POST", "/api/generate")]
        assert failed["success"] is False
        assert failed["data"]["stage"] == "delivery_unknown"
        assert failed["data"]["unknown_stage"] == "upload"
        job_id = failed["data"]["job_id"]
        persisted = db.get_service_state_entry("suno", "music_jobs", job_id)
        assert persisted["status"] == "delivery_unknown"
        assert persisted["upload_attempted"] is True

        restarted, sent, uploads = _make_service(db, tmp_path)

        async def forbidden_request(*args, **kwargs):
            pytest.fail("补传不能再次生成或查询外重新提交")

        restarted._request_json = forbidden_request
        retried = asyncio.run(
            restarted._generate_music_request(
                prompt="一首待补传的歌",
                send_output=True,
                request_context=_context(message_id=80),
            )
        )

        assert len(posts) == 1
        assert retried["success"] is False
        assert retried["data"]["stage"] == "delivery_unknown"
        assert retried["data"]["delivery_unknown"] is True
        assert uploads == []
        assert sent == []
        assert any("无法确认" in str(message) for message in first_sent)
    finally:
        db.conn.close()


def test_suno_pre_upload_failure_remains_safely_retryable(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        first, _, first_uploads = _make_service(db, tmp_path)

        async def first_request(method, path, *, payload=None, params=None):
            assert method == "POST"
            return [{"id": "clip-retry", "status": "streaming", "title": "可重试"}]

        async def first_poll(clip_ids):
            return [{
                "id": "clip-retry",
                "status": "complete",
                "title": "可重试",
                "audio_url": "https://example.invalid/retry.mp3",
            }]

        async def failed_download(item):
            raise RuntimeError("下载暂时失败")

        first._request_json = first_request
        first._poll_audio_information = first_poll
        first._download_ready_audio_file = failed_download
        failed = asyncio.run(
            first._generate_music_request(
                prompt="下载失败但未上传",
                send_output=True,
                request_context=_context(message_id=81),
            )
        )
        job_id = failed["data"]["job_id"]
        persisted = db.get_service_state_entry("suno", "music_jobs", job_id)
        assert persisted["status"] == "ready_upload_failed"
        assert persisted["upload_attempted"] is False
        assert first_uploads == []

        restarted, _, uploads = _make_service(db, tmp_path)

        async def status_request(method, path, *, payload=None, params=None):
            assert method == "GET"
            assert path == "/api/get"
            return [{
                "id": "clip-retry",
                "status": "complete",
                "title": "可重试",
                "audio_url": "https://example.invalid/retry.mp3",
            }]

        restarted._request_json = status_request
        retried = asyncio.run(
            restarted._generate_music_request(
                prompt="下载失败但未上传",
                send_output=True,
                request_context=_context(message_id=81),
            )
        )
        assert retried["success"] is True
        assert retried["data"]["stage"] == "uploaded"
        assert len(uploads) == 1
        assert db.get_service_state_entry("suno", "music_jobs", job_id)["upload_attempted"] is True
    finally:
        db.conn.close()


def test_suno_uploaded_but_unnotified_retries_notification_without_reupload(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        service, sent, uploads = _make_service(db, tmp_path)

        async def forbidden_download(item):
            pytest.fail("已经上传的成品不得重新下载或上传")

        service._download_ready_audio_file = forbidden_download
        job_id = "suno:notify-only"
        db.upsert_service_state_entry(
            "suno",
            "music_jobs",
            job_id,
            {
                "job_id": job_id,
                "self_id": 99,
                "group_id": 123,
                "user_id": 7,
                "message_id": 90,
                "task_id": "task-90",
                "prompt": "通知失败",
                "clip_ids": ["clip-1"],
                "items": [
                    {
                        "id": "clip-1",
                        "status": "complete",
                        "title": "通知失败",
                        "audio_url": "https://example.invalid/already.mp3",
                    }
                ],
                "status": "uploaded",
                "stage": "uploaded",
                "ready": True,
                "uploaded": True,
                "notified": False,
                "file_name": "通知失败.mp3",
                "response_id": None,
                "original_request": {
                    "self_id": 99,
                    "group_id": 123,
                    "user_id": 7,
                    "message_id": 90,
                    "task_id": "task-90",
                    "request_text": "帮我写一首通知失败的歌",
                },
                "request": {
                    "self_id": 99,
                    "group_id": 123,
                    "user_id": 7,
                    "message_id": 90,
                    "task_id": "task-90",
                    "request_text": "帮我写一首通知失败的歌",
                },
            },
        )

        result = asyncio.run(
            service.get_generation_progress_tool(
                user_id=7,
                group_id=123,
                message_id=90,
                _tool_context={"self_id": 99},
            )
        )

        assert result["success"] is True
        assert result["data"]["status"] == "uploaded"
        assert uploads == []
        assert any("已上传到群文件" in str(message) for message in sent)
        final = db.get_service_state_entry("suno", "music_jobs", job_id)
        assert final["notified"] is True and final["uploaded"] is True
    finally:
        db.conn.close()


def test_suno_restore_notifies_terminal_generation_failure_once(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        service, sent, uploads = _make_service(db, tmp_path)

        async def failed_request(method, path, *, payload=None, params=None):
            assert method == "GET"
            return [{
                "id": "clip-fail",
                "status": "error",
                "title": "失败样例",
                "error_message": "供应商额度不足",
            }]

        service._request_json = failed_request
        job_id = "suno:terminal-failure"
        db.upsert_service_state_entry(
            "suno",
            "music_jobs",
            job_id,
            {
                "job_id": job_id,
                "self_id": 99,
                "group_id": 123,
                "user_id": 7,
                "message_id": 91,
                "task_id": "task-91",
                "prompt": "失败样例",
                "clip_ids": ["clip-fail"],
                "items": [{"id": "clip-fail", "status": "streaming", "title": "失败样例"}],
                "status": "pending_generation",
                "stage": "pending_generation",
                "ready": False,
                "uploaded": False,
                "notified": False,
                "failure_notified": False,
                "original_request": {
                    "self_id": 99,
                    "group_id": 123,
                    "user_id": 7,
                    "message_id": 91,
                    "task_id": "task-91",
                    "request_text": "帮我生成失败样例",
                },
            },
        )
        manager = SimpleNamespace(
            get_group=lambda group_id, self_id=None: service.group,
            get_service=lambda *args, **kwargs: _async_value(service),
        )

        async def run_once(expected_restored=1):
            restored = await suno_module.restore_suno_generations(
                SimpleNamespace(self_id=99),
                manager,
                [123],
            )
            assert restored == expected_restored
            await asyncio.gather(*list(suno_module._generation_workers.values()))

        asyncio.run(run_once())
        final = db.get_service_state_entry("suno", "music_jobs", job_id)
        assert final["status"] == "failed"
        assert final["failure_notified"] is True
        assert uploads == []
        assert len([item for item in sent if "生成失败" in str(item)]) == 1

        asyncio.run(run_once(0))
        assert len([item for item in sent if "生成失败" in str(item)]) == 1
    finally:
        db.conn.close()


def test_suno_restore_interrupted_upload_attempt_is_delivery_unknown(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        service, sent, uploads = _make_service(db, tmp_path)
        job_id = "suno:interrupted-upload"
        db.upsert_service_state_entry(
            "suno",
            "music_jobs",
            job_id,
            {
                "job_id": job_id,
                "self_id": 99,
                "group_id": 123,
                "user_id": 7,
                "message_id": 92,
                "task_id": "task-92",
                "prompt": "上传中断",
                "clip_ids": ["clip-upload"],
                "items": [{
                    "id": "clip-upload",
                    "status": "complete",
                    "title": "上传中断",
                    "audio_url": "https://example.invalid/upload.mp3",
                }],
                "status": "uploading",
                "stage": "uploading",
                "ready": True,
                "uploaded": False,
                "notified": False,
                "upload_attempted": True,
                "original_request": {
                    "self_id": 99,
                    "group_id": 123,
                    "user_id": 7,
                    "message_id": 92,
                    "task_id": "task-92",
                    "request_text": "帮我生成上传中断",
                },
            },
        )
        manager = SimpleNamespace(
            get_group=lambda group_id, self_id=None: service.group,
            get_service=lambda *args, **kwargs: _async_value(service),
        )

        async def run_once(expected_restored=1):
            restored = await suno_module.restore_suno_generations(
                SimpleNamespace(self_id=99),
                manager,
                [123],
            )
            assert restored == expected_restored
            await asyncio.gather(*list(suno_module._generation_workers.values()))

        asyncio.run(run_once())
        final = db.get_service_state_entry("suno", "music_jobs", job_id)
        assert final["status"] == "delivery_unknown"
        assert final["unknown_stage"] == "upload"
        assert final["failure_notified"] is True
        assert uploads == []
        assert len([item for item in sent if "无法确认" in str(item)]) == 1

        asyncio.run(run_once(0))
        assert len([item for item in sent if "无法确认" in str(item)]) == 1
    finally:
        db.conn.close()


def test_suno_restore_interrupted_notification_attempt_is_delivery_unknown(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        service, sent, uploads = _make_service(db, tmp_path)

        async def forbidden_download(item):
            pytest.fail("已上传任务不得重新下载")

        service._download_ready_audio_file = forbidden_download
        job_id = "suno:interrupted-notify"
        db.upsert_service_state_entry(
            "suno",
            "music_jobs",
            job_id,
            {
                "job_id": job_id,
                "self_id": 99,
                "group_id": 123,
                "user_id": 7,
                "message_id": 93,
                "task_id": "task-93",
                "prompt": "通知中断",
                "clip_ids": ["clip-notify"],
                "items": [{
                    "id": "clip-notify",
                    "status": "complete",
                    "title": "通知中断",
                    "audio_url": "https://example.invalid/notify.mp3",
                }],
                "status": "uploaded",
                "stage": "uploaded",
                "ready": True,
                "uploaded": True,
                "notified": False,
                "notification_attempted": True,
                "file_name": "通知中断.mp3",
                "original_request": {
                    "self_id": 99,
                    "group_id": 123,
                    "user_id": 7,
                    "message_id": 93,
                    "task_id": "task-93",
                    "request_text": "帮我生成通知中断",
                },
            },
        )
        manager = SimpleNamespace(
            get_group=lambda group_id, self_id=None: service.group,
            get_service=lambda *args, **kwargs: _async_value(service),
        )

        async def run_once(expected_restored=1):
            restored = await suno_module.restore_suno_generations(
                SimpleNamespace(self_id=99),
                manager,
                [123],
            )
            assert restored == expected_restored
            await asyncio.gather(*list(suno_module._generation_workers.values()))

        asyncio.run(run_once())
        final = db.get_service_state_entry("suno", "music_jobs", job_id)
        assert final["status"] == "delivery_unknown"
        assert final["unknown_stage"] == "notification"
        assert final["notified"] is False
        assert final["failure_notified"] is True
        assert uploads == []
        assert not any("已上传到群文件" in str(item) for item in sent)
        assert len([item for item in sent if "无法确认" in str(item)]) == 1

        asyncio.run(run_once(0))
        assert len([item for item in sent if "无法确认" in str(item)]) == 1
    finally:
        db.conn.close()
