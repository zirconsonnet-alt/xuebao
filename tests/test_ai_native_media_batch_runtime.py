import asyncio
import base64
from io import BytesIO
from types import SimpleNamespace

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from PIL import Image

from src.services._ai import native_media
from src.services._ai.native_media import _image_parts, native_content


def _data_url_parts(parts, mime="png"):
    prefix = f"data:image/{mime};base64,"
    return [
        part
        for part in parts
        if part["type"] == "image_url" and part["image_url"]["url"].startswith(prefix)
    ]


def _decode_png(part):
    encoded = part["image_url"]["url"].split(",", 1)[1]
    return Image.open(BytesIO(base64.b64decode(encoded))).convert("RGB")


def _event(urls):
    message = Message()
    for url in urls:
        message.append(MessageSegment.image(url))
    return SimpleNamespace(
        self_id=99,
        group_id=123,
        user_id=7,
        message_id=42,
        reply=None,
        get_message=lambda: message,
    )


def test_six_images_stay_in_one_main_request_without_batch_summary(monkeypatch):
    urls = [f"https://example.test/{index}.png" for index in range(6)]
    called = []

    async def create_completion(*args, **kwargs):
        called.append((args, kwargs))
        raise AssertionError("六张图不应被额外摘要调用")

    monkeypatch.setattr(native_media, "create_completion", create_completion)
    context = {"event": _event(urls), "message": "比较这六张图"}
    parts = asyncio.run(native_content(context, "deepseek-flash", None))

    images = [part["image_url"]["url"] for part in parts if part["type"] == "image_url"]
    assert images == urls
    assert len(images) == 6
    assert called == []


def test_seven_images_split_into_two_batches_without_losing_order(monkeypatch):
    urls = [f"https://example.test/{index}.png" for index in range(7)]
    requests = []

    async def create_completion(client, **kwargs):
        requests.append(kwargs)
        index = len(requests)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=f"第{index}批观察")
                )
            ]
        )

    monkeypatch.setattr(native_media, "create_completion", create_completion)
    context = {"event": _event(urls), "message": "比较这七张图"}
    parts = asyncio.run(native_content(context, "deepseek-flash", object()))

    assert len(requests) == 2
    batches = []
    for request in requests:
        assert request["max_tokens"] == 800
        user_content = request["messages"][1]["content"]
        batch = [
            item["image_url"]["url"]
            for item in user_content
            if item["type"] == "image_url"
        ]
        batches.append(batch)
    assert [len(batch) for batch in batches] == [6, 1]
    assert [url for batch in batches for url in batch] == urls
    assert parts == [
        {"type": "text", "text": "第1/2组图像观察（资料） 第1批观察"},
        {"type": "text", "text": "第2/2组图像观察（资料） 第2批观察"},
    ]


def test_tall_image_is_sliced_in_top_to_bottom_order():
    raw = BytesIO()
    image = Image.new("RGB", (100, 2100), "white")
    for y in range(1800):
        image.putpixel((0, y), (255, 0, 0))
    for y in range(1800, 2100):
        image.putpixel((0, y), (0, 0, 255))
    image.save(raw, format="PNG")

    parts = _image_parts(raw.getvalue(), "看看这张长图")
    images = [_decode_png(part) for part in _data_url_parts(parts)]

    assert [item.size for item in images] == [(100, 1800), (100, 300)]
    assert images[0].getpixel((0, 0)) == (255, 0, 0)
    assert images[0].getpixel((0, 1799)) == (255, 0, 0)
    assert images[1].getpixel((0, 0)) == (0, 0, 255)
    assert images[1].getpixel((0, 299)) == (0, 0, 255)


def test_gif_action_question_samples_six_ordered_frames():
    frames = [
        Image.new("RGB", (8, 8), (index * 20, 0, 0))
        for index in range(12)
    ]
    raw = BytesIO()
    frames[0].save(
        raw,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=40,
        loop=0,
        disposal=2,
    )
    gif_bytes = raw.getvalue()

    with Image.open(BytesIO(gif_bytes)) as source:
        assert source.n_frames == 12
        originals = []
        for index in range(source.n_frames):
            source.seek(index)
            originals.append(source.convert("RGB").getpixel((0, 0)))

    parts = _image_parts(gif_bytes, "这个动图发生了什么动作")
    images = [_decode_png(part) for part in _data_url_parts(parts)]

    assert parts[0]["type"] == "text"
    assert "12 帧中的 6 个时间采样" in parts[0]["text"]
    assert len(images) == 6
    assert [image.getpixel((0, 0)) for image in images] == [
        originals[index] for index in (0, 2, 4, 7, 9, 11)
    ]


def test_gif_non_action_question_preserves_original_bytes():
    frames = [
        Image.new("RGB", (8, 8), (index * 20, 0, 0))
        for index in range(12)
    ]
    raw = BytesIO()
    frames[0].save(
        raw,
        format="GIF",
        save_all=True,
        append_images=frames[1:],
        duration=40,
        loop=0,
        disposal=2,
    )
    gif_bytes = raw.getvalue()

    parts = _image_parts(gif_bytes, "这张图是什么")

    assert len(parts) == 1
    assert parts[0]["type"] == "image_url"
    encoded = parts[0]["image_url"]["url"]
    assert encoded.startswith("data:image/gif;base64,")
    assert base64.b64decode(encoded.split(",", 1)[1]) == gif_bytes
