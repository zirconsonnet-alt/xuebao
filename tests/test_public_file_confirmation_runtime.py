import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from nonebot.adapters.onebot.v11 import Message


def _event(text="查看内容", *, user_id=456, message_id=100, group_id=123):
    return SimpleNamespace(
        self_id=99,
        group_id=group_id,
        user_id=user_id,
        message_id=message_id,
        message_type="group",
        reply=None,
        get_message=lambda: Message(text),
    )


def _group(sent, *, messages_id_start=500):
    async def send_msg(message):
        sent.append(message)
        return {"message_id": messages_id_start + len(sent)}

    return SimpleNamespace(
        group_id=123,
        self_id=99,
        send_msg=send_msg,
        delete_msg=AsyncMock(),
        get_group_member_info=AsyncMock(return_value={"role": "admin"}),
    )


def _reset_authorization(monkeypatch):
    from src.support import authorization as auth

    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})
    return auth


def test_public_file_command_categories_are_governed():
    from src.services.operations import category

    assert category("生成音乐") == 6
    assert category("生成纯音乐") == 6
    assert category("扒谱") == 6
    # B站下载只有下载完成且超过阈值后才写群文件，不能在分发层无条件确认。
    assert category("B站下载") == 2


def test_suno_command_requires_confirmation_before_generation(tmp_path, monkeypatch):
    import bot  # noqa: F401
    from src.services import suno as suno_module
    from src.support import authorization as auth

    service = suno_module.SunoService.__new__(suno_module.SunoService)
    sent = []
    service.group = _group(sent)
    service._config = {"enabled": True}
    calls = []

    async def generate(**kwargs):
        calls.append(kwargs)
        return {
            "success": True,
            "message": "已生成音乐并上传到群文件",
            "data": {"uploaded": True, "file_name": "测试歌曲.mp3"},
        }

    service._generate_music_request = generate
    service._remember_music = Mock()
    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})
    event = _event("雪豹，帮我生成音乐，雪山清晨", message_id=101)
    confirm = _event("确认", message_id=102)

    async def run():
        pending = await service.generate_music_command(event, Message("雪山清晨"))
        assert pending["pending"] is True
        assert calls == []
        assert sent and "待确认" in str(sent[0])
        assert not any("正在调用 Suno" in str(item) for item in sent)

        plan = auth.candidates(event)[0][1]
        result_box = {}
        original_execute = plan.execute

        async def capture():
            result_box["value"] = await original_execute()
            return result_box["value"]

        plan.execute = capture
        assert await auth.respond(confirm)
        assert not await auth.respond(confirm)
        return result_box["value"]

    result = asyncio.run(run())
    assert result["success"] is True
    assert len(calls) == 1
    assert calls[0]["prompt"] == "雪山清晨"
    assert service._remember_music.call_count == 1


def test_audio2midi_generates_before_upload_confirmation(tmp_path, monkeypatch):
    import bot  # noqa: F401
    from src.services import audio2midi as audio_module
    from src.support import authorization as auth

    service = audio_module.Audio2MidiService.__new__(audio_module.Audio2MidiService)
    sent = []
    service.group = _group(sent)
    service.group.temp_path = tmp_path
    service._config = {"enabled": True}
    source_audio = tmp_path / "source.wav"
    source_audio.write_bytes(b"audio")
    generated = []
    uploads = []

    service._ensure_audio2midi_available = lambda: None

    async def resolve(**kwargs):
        return {"path": source_audio, "name": "source.wav"}

    service._resolve_audio_source = resolve

    async def generate(audio_path, **kwargs):
        index = len(generated) + 1
        midi_path = tmp_path / f"result_{index}.mid"
        midi_path.write_bytes(b"midi")
        generated.append((midi_path, "result.mid", "basic_pitch"))
        return generated[-1]

    async def upload(midi_path, midi_name):
        assert Path(midi_path).is_file()
        uploads.append((Path(midi_path), midi_name))

    service._generate_midi_file = generate
    service._upload_midi_file = upload
    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})
    event = _event("雪豹，把这段音频转成MIDI", message_id=201)
    confirm = _event("确认", message_id=202)

    async def run():
        pending = await service.transcribe_command(event, Message(""))
        assert pending["pending"] is True
        assert len(generated) == 1
        assert uploads == []
        assert generated[0][0].is_file()

        plan = auth.candidates(event)[0][1]
        result_box = {}
        original_execute = plan.execute

        async def capture():
            result_box["value"] = await original_execute()
            return result_box["value"]

        plan.execute = capture
        assert await auth.respond(confirm)
        assert not await auth.respond(confirm)
        return result_box["value"]

    result = asyncio.run(run())
    assert result["success"] is True
    assert len(generated) == 1
    assert uploads == [(generated[0][0], "result.mid")]
    assert not generated[0][0].exists()
    assert any("MIDI 已上传到群文件" in str(item) for item in sent)


def test_audio2midi_direct_tool_confirmation_reject_and_expire_cleanup(tmp_path, monkeypatch):
    import bot  # noqa: F401
    from src.services import audio2midi as audio_module
    from src.support import authorization as auth

    service = audio_module.Audio2MidiService.__new__(audio_module.Audio2MidiService)
    sent = []
    service.group = _group(sent)
    service.group.temp_path = tmp_path
    service._config = {"enabled": True}
    source_audio = tmp_path / "source.wav"
    source_audio.write_bytes(b"audio")
    generated = []
    uploads = []
    service._ensure_audio2midi_available = lambda: None

    async def resolve(**kwargs):
        return {"path": source_audio, "name": "source.wav"}

    service._resolve_audio_source = resolve

    async def generate(audio_path, **kwargs):
        midi_path = tmp_path / f"result_{len(generated) + 1}.mid"
        midi_path.write_bytes(b"midi")
        item = (midi_path, "result.mid", "basic_pitch")
        generated.append(item)
        return item

    async def upload(midi_path, midi_name):
        uploads.append((midi_path, midi_name))

    service._generate_midi_file = generate
    service._upload_midi_file = upload
    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})

    async def run():
        rejected_event = _event("扒谱", message_id=301)
        pending = await service.transcribe_tool(
            user_id=456,
            group_id=123,
            _tool_context={"event": rejected_event},
        )
        assert pending["pending"] is True
        assert uploads == []
        cancel = _event("取消", message_id=302)
        assert await auth.respond(cancel)
        assert uploads == []
        assert not generated[0][0].exists()

        expired_event = _event("扒谱", user_id=457, message_id=311)
        pending = await service.transcribe_tool(
            user_id=457,
            group_id=123,
            self_id=99,
            message_id=311,
            message="扒谱",
        )
        assert pending["pending"] is True
        plan = auth.candidates(expired_event)[0][1]
        plan.expires = 0
        expired = _event("确认", user_id=457, message_id=312)
        assert await auth.respond(expired)
        assert uploads == []
        assert not generated[1][0].exists()

        missing_event = await service.transcribe_tool(
            user_id=458,
            group_id=123,
            source_url="https://example.invalid/song.wav",
        )
        assert missing_event["success"] is False
        assert uploads == []

    asyncio.run(run())
    assert len(generated) == 2


def test_audio2midi_upload_failure_attempts_once(tmp_path, monkeypatch):
    import bot  # noqa: F401
    from src.services import audio2midi as audio_module
    from src.support import authorization as auth

    service = audio_module.Audio2MidiService.__new__(audio_module.Audio2MidiService)
    sent = []
    service.group = _group(sent)
    service.group.temp_path = tmp_path
    service._config = {"enabled": True}
    source_audio = tmp_path / "source.wav"
    source_audio.write_bytes(b"audio")
    uploads = []
    service._ensure_audio2midi_available = lambda: None

    async def resolve(**kwargs):
        return {"path": source_audio, "name": "source.wav"}

    service._resolve_audio_source = resolve

    async def generate(audio_path, **kwargs):
        path = tmp_path / "failed.mid"
        path.write_bytes(b"midi")
        return path, "failed.mid", "basic_pitch"

    async def fail_upload(midi_path, midi_name):
        uploads.append(Path(midi_path))
        raise RuntimeError("上传失败")

    service._generate_midi_file = generate
    service._upload_midi_file = fail_upload
    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})
    event = _event("扒谱", message_id=401)
    confirm = _event("确认", message_id=402)

    async def run():
        pending = await service.transcribe_command(event, Message(""))
        assert pending["pending"] is True
        assert await auth.respond(confirm)
        assert not await auth.respond(confirm)

    asyncio.run(run())
    assert len(uploads) == 1
    assert any("MIDI 上传失败" in str(item) for item in sent)


def test_resolver_large_group_file_requires_confirmation(tmp_path, monkeypatch):
    import bot  # noqa: F401
    from src.support import authorization as auth
    from src.vendors.nonebot_plugin_resolver import bootstrap

    async def run_case(decision):
        sent = []
        group = _group(sent)
        uploads = []
        fake_bot = SimpleNamespace(
            self_id=99,
            send=AsyncMock(return_value=True),
            send_group_msg=AsyncMock(return_value={"message_id": 900}),
        )
        source = tmp_path / f"{decision}.mp4"
        source.write_bytes(b"x" * (2 * 1024 * 1024))
        shared = tmp_path / f"shared-{decision}"
        shared.mkdir()
        monkeypatch.setattr(bootstrap, "RESOLVER_SHARED_VIDEO_DIR", shared)
        monkeypatch.setattr(bootstrap, "VIDEO_MAX_MB", 1)
        monkeypatch.setattr(bootstrap, "_confirmation_group", lambda _event: group)

        async def fake_upload(bot, event, path, name):
            assert Path(path).is_file()
            uploads.append((Path(path).name, name))

        monkeypatch.setattr(bootstrap, "upload_both", fake_upload)
        token = bootstrap.current_bot.set(fake_bot)
        request = _event("打开视频", message_id=501)
        response = _event("确认" if decision == "confirm" else "取消", message_id=502)
        try:
            task = asyncio.create_task(bootstrap.auto_video_send(request, str(source)))
            for _ in range(100):
                await asyncio.sleep(0.01)
                if sent:
                    break
            assert sent, "应当先发送大文件上传预演"
            assert uploads == []
            if decision == "expire":
                plan = auth.candidates(request)[0][1]
                plan.expires = 0
            await auth.respond(response)
            result = await task
            assert not await auth.respond(response)
        finally:
            bootstrap.current_bot.reset(token)
        return result, sent, uploads, source

    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})

    async def run():
        accepted = await run_case("confirm")
        assert accepted[0] is True
        assert len(accepted[2]) == 1
        assert not accepted[3].exists()

        monkeypatch.setattr(auth, "_seen", {})
        monkeypatch.setattr(auth, "_pending", {})
        rejected = await run_case("cancel")
        assert rejected[0] is False
        assert rejected[2] == []
        assert not rejected[3].exists()

        monkeypatch.setattr(auth, "_seen", {})
        monkeypatch.setattr(auth, "_pending", {})
        expired = await run_case("expire")
        assert expired[0] is False
        assert expired[2] == []
        assert not expired[3].exists()

    asyncio.run(run())


def test_resolver_small_file_skips_confirmation(tmp_path, monkeypatch):
    import bot  # noqa: F401
    from src.vendors.nonebot_plugin_resolver import bootstrap

    sent = []
    source = tmp_path / "small.mp4"
    source.write_bytes(b"small")
    shared = tmp_path / "shared"
    shared.mkdir()
    monkeypatch.setattr(bootstrap, "RESOLVER_SHARED_VIDEO_DIR", shared)
    monkeypatch.setattr(bootstrap, "send_both", AsyncMock(return_value=None))
    group = _group(sent)
    monkeypatch.setattr(bootstrap, "_confirmation_group", lambda _event: group)
    token = bootstrap.current_bot.set(SimpleNamespace(self_id=99))
    try:
        result = asyncio.run(
            bootstrap.auto_video_send(_event("小视频", message_id=601), str(source))
        )
    finally:
        bootstrap.current_bot.reset(token)
    assert result is True
    assert sent == []
    assert not source.exists()


def test_audio2midi_missing_event_fails_closed(tmp_path, monkeypatch):
    import bot  # noqa: F401
    from src.services import audio2midi as audio_module

    service = audio_module.Audio2MidiService.__new__(audio_module.Audio2MidiService)
    service.group = SimpleNamespace(temp_path=tmp_path)
    service._config = {"enabled": True}
    service._ensure_audio2midi_available = lambda: None
    service._resolve_audio_source = AsyncMock(return_value={"path": tmp_path / "a.wav"})
    service._generate_midi_file = AsyncMock(
        side_effect=AssertionError("没有真实事件时不应生成 MIDI")
    )
    result = asyncio.run(
        service.transcribe_tool(user_id=456, group_id=123, source_url="https://example.invalid/a.wav")
    )
    assert result["success"] is False
    assert "确认" in result["message"]
