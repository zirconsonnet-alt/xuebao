import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace


REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from nonebot.adapters.onebot.v11 import Message

import bilibili_api
import src.services.resolver as resolver_module
from src.services.resolver import (
    ResolverService,
    format_bilibili_search_results,
)


class _ResolverGroup:
    group_id = 123
    self_id = 999

    def __init__(self):
        self.sent = []

    async def send_msg(self, message):
        self.sent.append(str(message))


def test_bilibili_search_results_are_clean_and_numbered():
    output = format_bilibili_search_results(
        "雪豹",
        (
            {
                "title": '<em class="keyword">雪豹</em>纪录片',
                "author": "自然频道",
                "duration": "12:30",
                "bvid": "BV1demo00001",
            },
            {
                "title": "高原生灵",
                "author": "观察者",
                "duration": "08:00",
                "bvid": "BV1demo00002",
            },
        ),
    )

    assert "1. 雪豹纪录片" in output
    assert "https://www.bilibili.com/video/BV1demo00001" in output
    assert "2. 高原生灵" in output
    assert "/B站下载 序号" in output


def test_bilibili_search_and_download_are_ai_tool_callable():
    assert (
        ResolverService.search_bilibili_videos.__service_action__[
            "tool_callable"
        ]
        is True
    )
    assert (
        ResolverService.download_bilibili_search_result.__service_action__[
            "tool_callable"
        ]
        is True
    )
def test_bilibili_target_extracts_bv_from_share_text():
    from src.vendors.nonebot_plugin_resolver.bootstrap import (
        normalize_bilibili_target,
    )

    target = normalize_bilibili_target(
        "分享视频：雪豹纪录片 BV1xx411c7mD 来自哔哩哔哩"
    )

    assert target == "https://www.bilibili.com/video/BV1xx411c7mD"


def test_bilibili_target_handles_escaped_mobile_url():
    from src.vendors.nonebot_plugin_resolver.bootstrap import (
        normalize_bilibili_target,
    )

    target = normalize_bilibili_target(
        '{"url":"https:\\/\\/m.bilibili.com\\/video\\/BV1xx411c7mD"}'
    )

    assert target == "https://m.bilibili.com/video/BV1xx411c7mD"


def test_bilibili_target_handles_url_encoded_share_card():
    from src.vendors.nonebot_plugin_resolver.bootstrap import (
        normalize_bilibili_target,
    )

    encoded = (
        "https%3A%2F%2Fm.bilibili.com%2Fvideo%2FBV1xx411c7mD"
        "%3Fshare_source%3Dcopy_web"
    )

    assert (
        normalize_bilibili_target(encoded)
        == "https://m.bilibili.com/video/BV1xx411c7mD?share_source=copy_web"
    )
    assert ResolverService._matches_supported_candidate(encoded)


def test_bilibili_qq_miniapp_short_link_uses_redirect_location(monkeypatch):
    import src.vendors.nonebot_plugin_resolver.bootstrap as bootstrap

    class _Response:
        status_code = 302
        headers = {
            "location": (
                "https://www.bilibili.com/video/BV1Eg8K6dEMR"
                "?-Arouter=story&p=1"
            )
        }
        text = ""

    def fake_get(url, **kwargs):
        assert "b23.tv/OjmwojO" in url
        assert kwargs["follow_redirects"] is False
        return _Response()

    monkeypatch.setattr(bootstrap.httpx, "get", fake_get)
    payload = (
        '{"meta":{"detail_1":{"qqdocurl":'
        '"https:\\\\/\\\\/b23.tv\\\\/OjmwojO"}}}'
    )
    assert (
        bootstrap.normalize_bilibili_target(payload)
        == "https://www.bilibili.com/video/BV1Eg8K6dEMR"
    )


def test_bilibili_stream_selection_tolerates_missing_codec_metadata():
    from src.vendors.nonebot_plugin_resolver.bootstrap import (
        select_bilibili_media_stream_candidates,
        select_bilibili_media_streams,
    )

    payload = {
        "dash": {
            "video": [
                {
                    "id": 80,
                    "base_url": "https://example/video-hevc",
                    "codecs": None,
                    "codecid": None,
                    "bandwidth": 900,
                },
                {
                    "id": 64,
                    "base_url": "https://example/video-avc",
                    "backup_url": [
                        "https://backup/video-avc",
                        "https://example/video-avc",
                    ],
                    "codecs": "avc1.64001F",
                    "codecid": 7,
                    "bandwidth": 700,
                },
            ],
            "audio": [
                {
                    "id": 30280,
                    "base_url": "https://example/audio",
                    "backup_url": "https://backup/audio",
                    "bandwidth": 192000,
                }
            ],
        }
    }
    video_url, audio_url, direct_url = select_bilibili_media_streams(payload)
    video_urls, audio_urls, direct_urls = (
        select_bilibili_media_stream_candidates(payload)
    )

    assert video_url == "https://example/video-avc"
    assert audio_url == "https://example/audio"
    assert direct_url == ""
    assert video_urls == [
        "https://example/video-avc",
        "https://backup/video-avc",
        "https://example/video-hevc",
    ]
    assert audio_urls == [
        "https://example/audio",
        "https://backup/audio",
    ]
    assert direct_urls == []


def test_bilibili_search_command_caches_results(monkeypatch):
    async def fake_search(*_args, **_kwargs):
        return {
            "result": [
                {
                    "type": "video",
                    "title": "雪豹纪录片",
                    "author": "自然频道",
                    "duration": "12:30",
                    "bvid": "BV1demo00001",
                }
            ]
        }

    async def ensure_runtime(_self):
        return None

    monkeypatch.setattr(
        ResolverService,
        "enabled",
        property(lambda _self: True),
    )
    monkeypatch.setattr(
        ResolverService,
        "_ensure_runtime",
        ensure_runtime,
    )
    monkeypatch.setattr(
        bilibili_api.search,
        "search_by_type",
        fake_search,
    )
    resolver_module._BILIBILI_SEARCH_CACHE.clear()

    service = ResolverService.__new__(ResolverService)
    service.group = _ResolverGroup()
    asyncio.run(service.search_bilibili_videos(Message("雪豹")))

    assert "B站搜索：雪豹" in service.group.sent[-1]
    cached = resolver_module._cached_bilibili_search(123)
    assert cached[0]["bvid"] == "BV1demo00001"


def test_bilibili_download_uses_cached_result_link(monkeypatch):
    resolver_module._BILIBILI_SEARCH_CACHE[123] = (
        resolver_module.time.time() + 60,
        (
            {
                "title": "雪豹纪录片",
                "author": "自然频道",
                "duration": "12:30",
                "bvid": "BV1xx411c7mD",
            },
        ),
    )
    captured = []

    async def dispatch(
        bot,
        event,
        *,
        message_text,
    ):
        captured.append(message_text)
        return True

    async def ensure_runtime(_self):
        return None

    monkeypatch.setattr(
        ResolverService,
        "enabled",
        property(lambda _self: True),
    )
    monkeypatch.setattr(
        ResolverService,
        "_ensure_runtime",
        ensure_runtime,
    )
    monkeypatch.setattr(resolver_module.nonebot, "get_bot", lambda: object())
    from src.vendors.nonebot_plugin_resolver import bootstrap

    monkeypatch.setattr(
        bootstrap,
        "dispatch_resolver_message",
        dispatch,
    )

    service = ResolverService.__new__(ResolverService)
    service.group = _ResolverGroup()
    event = SimpleNamespace(group_id=123, user_id=7)
    asyncio.run(
        service.download_bilibili_search_result(
            event,
            Message("1"),
        )
    )

    assert captured == ["https://www.bilibili.com/video/BV1xx411c7mD"]
    assert "准备下载" in service.group.sent[0]
