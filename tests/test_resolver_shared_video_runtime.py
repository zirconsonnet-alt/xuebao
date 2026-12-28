import asyncio
import re
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote, urlparse

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

def _path_for_uri(uri: str) -> Path:
    raw_path = unquote(urlparse(uri).path)
    if re.match(r"^/[A-Za-z]:", raw_path):
        raw_path = raw_path[1:]
    return Path(raw_path)


def test_auto_video_send_uses_onebot_shared_volume(monkeypatch, tmp_path: Path):
    import nonebot

    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.vendors.nonebot_plugin_resolver import bootstrap

    shared_dir = tmp_path / "shared"
    source_path = tmp_path / "BV1demo-res.mp4"
    source_path.write_bytes(b"shared-video")
    captured = {}

    async def fake_send_both(_bot, _event, segment):
        video_path = _path_for_uri(segment.data["file"])
        captured["path"] = video_path
        assert video_path.exists()
        assert video_path.parent == shared_dir.resolve()

    monkeypatch.setattr(
        bootstrap,
        "RESOLVER_SHARED_VIDEO_DIR",
        shared_dir.resolve(),
    )
    monkeypatch.setattr(bootstrap, "send_both", fake_send_both)

    token = bootstrap.current_bot.set(object())
    try:
        result = asyncio.run(
            bootstrap.auto_video_send(
                SimpleNamespace(),
                str(source_path),
            )
        )
    finally:
        bootstrap.current_bot.reset(token)

    assert result is True
    assert not source_path.exists()
    assert not captured["path"].exists()


def test_video_timeout_is_success_when_group_history_confirms_delivery(
    monkeypatch,
    tmp_path: Path,
):
    import nonebot

    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.vendors.nonebot_plugin_resolver import bootstrap

    shared_dir = tmp_path / "shared"
    source_path = tmp_path / "BV1demo-res.mp4"
    source_path.write_bytes(b"shared-video")
    event = GroupMessageEvent(
        time=0,
        self_id=346241182,
        post_type="message",
        sub_type="normal",
        message_type="group",
        group_id=760430808,
        user_id=3125049051,
        message_id=1,
        message=Message("video"),
        original_message=Message("video"),
        raw_message="video",
        font=0,
        sender={"user_id": 3125049051, "role": "member"},
    )

    class _FakeBot:
        def __init__(self):
            self.history_checks = 0

        async def call_api(self, api, **kwargs):
            assert api == "get_group_msg_history"
            self.history_checks += 1
            return {
                "messages": [
                    {
                        "time": int(time.time()),
                        "sender": {"user_id": 346241182},
                        "message": [
                            {
                                "type": "video",
                                "data": {"file": "shared.mp4"},
                            }
                        ],
                    }
                ]
            }

    async def timeout_send(*_args, **_kwargs):
        raise RuntimeError("send timeout")

    fake_bot = _FakeBot()
    monkeypatch.setattr(
        bootstrap,
        "RESOLVER_SHARED_VIDEO_DIR",
        shared_dir.resolve(),
    )
    monkeypatch.setattr(bootstrap, "send_both", timeout_send)

    token = bootstrap.current_bot.set(fake_bot)
    try:
        result = asyncio.run(
            bootstrap.auto_video_send(
                event,
                str(source_path),
            )
        )
    finally:
        bootstrap.current_bot.reset(token)

    assert result is True
    assert fake_bot.history_checks >= 1
    assert not source_path.exists()
    assert list(shared_dir.glob("*")) == []
