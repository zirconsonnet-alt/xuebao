"""表情库图片读取、校验和元数据解析。"""

import asyncio
import base64
import binascii
import io
import json
import re
from typing import Any, Iterable
from urllib.parse import unquote_to_bytes

import aiohttp
from PIL import Image, UnidentifiedImageError

from src.services._ai.message_utils import resolve_local_media_path


MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
ALLOWED_IMAGE_FORMATS = {
    "PNG": ".png",
    "JPEG": ".jpg",
    "GIF": ".gif",
    "WEBP": ".webp",
}

VISION_INDEX_PROMPT = (
    "请为这张聊天表情包建立检索索引。识别画面主体、图中文字、情绪和适用聊天场景；"
    "不要猜测人物真实身份。只输出 JSON："
    '{"caption":"不超过100字的中文描述","tags":["情绪或用途","动作","主体"]}。'
    "tags 最多8个，每个不超过12字。"
)


class ImageSourceError(ValueError):
    """图片来源不可读取或格式不符合表情库要求。"""


async def _read_remote_image(url: str, *, allow_redirects: bool = True) -> bytes:
    timeout = aiohttp.ClientTimeout(total=25)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(url, allow_redirects=allow_redirects) as response:
                if response.status != 200:
                    raise ImageSourceError(f"图片下载失败：HTTP {response.status}")
                content_length = response.headers.get("Content-Length")
                if content_length:
                    try:
                        if int(content_length) > MAX_IMAGE_BYTES:
                            raise ImageSourceError("图片超过 8MB，未加入表情库")
                    except ValueError:
                        pass
                body = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    body.extend(chunk)
                    if len(body) > MAX_IMAGE_BYTES:
                        raise ImageSourceError("图片超过 8MB，未加入表情库")
                image_bytes = bytes(body)
    except ImageSourceError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
        raise ImageSourceError("图片下载失败或超时") from exc
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ImageSourceError("图片超过 8MB，未加入表情库")
    return image_bytes


async def read_image_source(source: str, *, bot: Any = None) -> bytes:
    raw_source = str(source or "").strip()
    if not raw_source:
        raise ImageSourceError("没有找到可用图片")

    local_path = resolve_local_media_path(raw_source)
    if local_path is not None and local_path.is_file():
        try:
            image_bytes = local_path.read_bytes()
        except OSError as exc:
            raise ImageSourceError("图片文件读取失败") from exc
        if len(image_bytes) > MAX_IMAGE_BYTES:
            raise ImageSourceError("图片超过 8MB，未加入表情库")
        return image_bytes

    if raw_source.lower().startswith("data:"):
        try:
            metadata, payload = raw_source.split(",", 1)
        except ValueError as exc:
            raise ImageSourceError("图片 data URL 格式无效") from exc
        try:
            image_bytes = (
                base64.b64decode(payload, validate=True)
                if ";base64" in metadata.lower()
                else unquote_to_bytes(payload)
            )
        except (binascii.Error, ValueError, TypeError) as exc:
            raise ImageSourceError("图片 data URL 解码失败") from exc
        if len(image_bytes) > MAX_IMAGE_BYTES:
            raise ImageSourceError("图片超过 8MB，未加入表情库")
        return image_bytes

    if raw_source.lower().startswith(("http://", "https://")):
        return await _read_remote_image(raw_source)

    if bot is not None:
        try:
            payload = await bot.call_api("get_image", file=raw_source)
        except Exception as exc:
            raise ImageSourceError("无法从 QQ 图片缓存中取得原图") from exc
        resolved = str(
            (payload or {}).get("url")
            or (payload or {}).get("file")
            or ""
        ).strip()
        if resolved and resolved.lower().startswith(("http://", "https://")):
            return await _read_remote_image(resolved)
        if resolved:
            resolved_path = resolve_local_media_path(resolved)
            if resolved_path is not None and resolved_path.is_file():
                try:
                    image_bytes = resolved_path.read_bytes()
                except OSError as exc:
                    raise ImageSourceError("图片文件读取失败") from exc
                if len(image_bytes) > MAX_IMAGE_BYTES:
                    raise ImageSourceError("图片超过 8MB，未加入表情库")
                return image_bytes

    raise ImageSourceError("图片地址无法识别")


def validate_image_bytes(image_bytes: bytes) -> tuple[str, str, int, int]:
    if not image_bytes:
        raise ImageSourceError("图片内容为空")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ImageSourceError("图片超过 8MB，未加入表情库")
    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            width, height = image.size
            image_format = str(image.format or "").upper()
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ImageSourceError("文件不是可识别的图片") from exc

    suffix = ALLOWED_IMAGE_FORMATS.get(image_format)
    if suffix is None:
        raise ImageSourceError("仅支持 PNG、JPEG、GIF 和 WEBP 图片")
    if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
        raise ImageSourceError("图片尺寸过大，未加入表情库")
    return image_format.lower(), suffix, width, height


def _normalize_tag(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "").strip().lstrip("#"))[:32]


def merge_tags(*groups: Iterable[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for group in groups:
        for value in group:
            tag = _normalize_tag(value)
            key = tag.casefold()
            if not tag or key in seen:
                continue
            seen.add(key)
            result.append(tag)
            if len(result) >= 8:
                return result
    return result


def parse_library_args(text: str) -> tuple[str, list[str]]:
    normalized = re.sub(r"[,，、#]+", " ", str(text or ""))
    parts = [part.strip() for part in normalized.split() if part.strip()]
    if not parts:
        return "未分类", []
    category = parts[0][:32]
    return category, merge_tags(parts[1:])


def parse_target_id(value: Any) -> int:
    matched = re.search(r"\d+", str(value or ""))
    if not matched:
        raise ValueError("请提供表情编号")
    return int(matched.group(0))


def _extract_json_object(text: str) -> dict | None:
    candidate = str(text or "").strip()
    if candidate.startswith("```"):
        candidate = re.sub(r"^```(?:json)?\s*", "", candidate, flags=re.IGNORECASE)
        candidate = re.sub(r"\s*```$", "", candidate)
    decoder = json.JSONDecoder()
    for index, char in enumerate(candidate):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(candidate[index:])
        except ValueError:
            continue
        return value if isinstance(value, dict) else None
    return None


def parse_vision_metadata(raw_text: str) -> tuple[str, list[str]]:
    text = str(raw_text or "").strip()
    if not text or text.startswith("图片识别失败") or text.startswith("未找到"):
        return "", []
    payload = _extract_json_object(text)
    if payload is None:
        return text[:300], []
    caption = re.sub(r"\s+", " ", str(payload.get("caption") or "")).strip()[:300]
    raw_tags = payload.get("tags")
    tags = merge_tags(raw_tags if isinstance(raw_tags, list) else [])
    return caption, tags


__all__ = [
    "ImageSourceError",
    "MAX_IMAGE_BYTES",
    "VISION_INDEX_PROMPT",
    "merge_tags",
    "parse_library_args",
    "parse_target_id",
    "parse_vision_metadata",
    "read_image_source",
    "validate_image_bytes",
]
