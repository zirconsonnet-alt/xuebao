import asyncio
from pathlib import Path

import httpx
import pytest


class _FakeResponse:
    def __init__(self, url: str, headers: dict[str, str]):
        self.url = url
        self.headers = dict(headers)
        self.status_code = 206 if headers.get("Range") else 200
        if self.status_code == 206:
            self.headers.setdefault("content-length", "3")
            self.headers.setdefault("content-range", "bytes 3-5/6")
        else:
            self.headers.setdefault("content-length", "6")

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        return None

    async def aiter_bytes(self):
        if self.url == "primary" and not self.headers.get("Range"):
            yield b"abc"
            raise httpx.RemoteProtocolError("connection closed")
        if self.url == "primary":
            raise httpx.RemoteProtocolError("connection closed")
        yield b"abcdef"


class _FakeClient:
    def __init__(self, *_args, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def stream(self, _method, url, headers):
        return _FakeResponse(url, headers)


def test_bilibili_download_resumes_partial_file(monkeypatch, tmp_path: Path):
    import src.vendors.nonebot_plugin_resolver.core.bili23 as bili23

    monkeypatch.setattr(bili23.httpx, "AsyncClient", _FakeClient)
    original_stream = _FakeResponse.aiter_bytes

    async def resumeable_stream(self):
        if self.url == "primary" and not self.headers.get("Range"):
            yield b"abc"
            raise httpx.RemoteProtocolError("connection closed")
        if self.url == "primary":
            yield b"def"
            return
        yield b"abcdef"

    monkeypatch.setattr(_FakeResponse, "aiter_bytes", resumeable_stream)
    output = tmp_path / "video.m4s"
    progress = []
    try:
        result = asyncio.run(
            bili23.download_b_file("primary", str(output), progress.append)
        )
    finally:
        monkeypatch.setattr(_FakeResponse, "aiter_bytes", original_stream)

    assert result == str(output)
    assert output.read_bytes() == b"abcdef"
    assert any("断点续传" in item for item in progress)


def test_bilibili_download_switches_to_backup_source(monkeypatch, tmp_path: Path):
    import src.vendors.nonebot_plugin_resolver.core.bili23 as bili23

    monkeypatch.setattr(bili23.httpx, "AsyncClient", _FakeClient)
    output = tmp_path / "video.m4s"
    progress = []

    result = asyncio.run(
        bili23.download_b_file(
            ["primary", "backup"],
            str(output),
            progress.append,
        )
    )

    assert result == str(output)
    assert output.read_bytes() == b"abcdef"
    assert any("切换备用源" in item for item in progress)


def test_bilibili_download_rejects_empty_candidates(tmp_path: Path):
    from src.vendors.nonebot_plugin_resolver.core.bili23 import download_b_file

    with pytest.raises(RuntimeError, match="没有可用下载地址"):
        asyncio.run(download_b_file([], str(tmp_path / "video.m4s"), lambda _x: None))
