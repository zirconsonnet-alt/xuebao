import asyncio
import base64
import io
import json
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image, ImageDraw, ImageFont

from src.services._meme_library.store import MemeLibraryStore


def _png_payload(*, text=None, dot=None):
    image = Image.new("RGB", (48, 32), "white")
    draw = ImageDraw.Draw(image)
    if text is not None:
        draw.text((4, 8), text, fill="black")
    if dot is not None:
        draw.ellipse(dot, fill="red")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _gif_payload(frames):
    images = [Image.new("RGB", (32, 32), "white") for _ in range(len(frames))]
    for image, dot in zip(images, frames):
        ImageDraw.Draw(image).ellipse(dot, fill="black")
    buffer = io.BytesIO()
    images[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=100,
        loop=0,
    )
    return buffer.getvalue()


def _scene_image(
    *,
    text="HAHA",
    shape_color=(220, 60, 60),
    square=False,
    font_size=38,
    with_polygon=True,
):
    size = (420, 420) if square else (480, 320)
    image = Image.new("RGB", size, (242, 238, 228))
    draw = ImageDraw.Draw(image)
    width, height = size
    for offset in range(0, width, 12):
        shade = 205 + (offset // 12) % 18
        draw.rectangle((offset, 0, offset + 11, height), fill=(shade, shade, shade))
    draw.rectangle((18, 18, width - 19, height - 19), outline=(24, 28, 34), width=5)
    draw.rectangle((25, 25, width - 26, height - 26), fill=(242, 238, 228))
    draw.ellipse(
        (width - 115, 38, width - 45, 108),
        fill=shape_color,
    )
    if with_polygon:
        draw.polygon(
            [
                (52, height - 75),
                (150, height - 145),
                (130, height - 55),
            ],
            fill=(40, 108, 182),
        )
    draw.text(
        (76, height // 2 - 22),
        text,
        fill=(12, 12, 12),
        font=ImageFont.load_default(size=font_size),
    )
    return image


def _encode_image(image, format_name="PNG", *, quality=85):
    buffer = io.BytesIO()
    kwargs = {"quality": quality} if format_name in {"JPEG", "WEBP"} else {}
    image.save(buffer, format=format_name, **kwargs)
    return buffer.getvalue()


def _resized_gif_payload(frames, *, size=(240, 160), resize=None):
    images = [Image.new("RGB", size, "white") for _ in frames]
    for image, box in zip(images, frames):
        ImageDraw.Draw(image).ellipse(box, fill="black")
    if resize is not None:
        images = [
            image.resize(resize, Image.Resampling.LANCZOS)
            for image in images
        ]
    buffer = io.BytesIO()
    images[0].save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=images[1:],
        duration=100,
        loop=0,
    )
    return buffer.getvalue()


@pytest.mark.skipif(
    not shutil.which("ffmpeg") or not shutil.which("ffprobe"),
    reason="未安装 ffmpeg 或 ffprobe",
)
def test_r108_valid_time_locates_target_window_and_rejects_video_end(tmp_path):
    from src.services._vision.describe_api import VisionDescribeApiMixin

    video = tmp_path / "timed.mkv"
    preview = tmp_path / "target.jpg"
    subprocess.run(
        [
            "ffmpeg", "-v", "error",
            "-f", "lavfi", "-i", "color=c=red:s=32x24:r=1:d=82",
            "-f", "lavfi", "-i", "color=c=green:s=32x24:r=1:d=2",
            "-f", "lavfi", "-i", "color=c=blue:s=32x24:r=1:d=1",
            "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[out]",
            "-map", "[out]", "-c:v", "ffv1", str(video),
        ],
        check=True,
        timeout=30,
    )

    evidence = VisionDescribeApiMixin._sample_video(
        video,
        "1分23秒那里发生了什么？",
        preview,
    )
    assert "82.00～84.00 秒" in evidence
    assert "六帧采样" in evidence
    with Image.open(preview) as image:
        red, green, blue = image.convert("RGB").getpixel((12, 12))
    assert green > 100 and red < 40 and blue < 40

    with pytest.raises(ValueError, match="超出"):
        VisionDescribeApiMixin._sample_video(
            video,
            "1分25秒那里呢？",
            tmp_path / "out-of-range.jpg",
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("finish_state", "expect_progress"),
    [
        pytest.param("before", False, id="within-15s"),
        pytest.param("exact", False, id="at-15s"),
        pytest.param("after", True, id="after-15s"),
    ],
)
async def test_r112_fifteen_second_feedback_never_replaces_final_result(
    monkeypatch,
    finish_state,
    expect_progress,
):
    from src.services._vision import tools as vision_tools

    class Assistant:
        def __init__(self):
            self.feedback = []

        @staticmethod
        def build_media_description_key(media_type, media_url, prompt):
            return media_type, media_url, prompt

        @staticmethod
        def get_pending_media_description_task(_key):
            return None

        @staticmethod
        def set_pending_media_description_task(_key, _task, **_kwargs):
            return None

        @staticmethod
        def clear_pending_media_description_task(_key):
            return None

        async def send_text(self, text):
            self.feedback.append(text)

    timeouts = []
    real_asyncio = vision_tools.asyncio

    async def controlled_wait(tasks, *, timeout):
        timeouts.append(timeout)
        pending = set(tasks)
        task = next(iter(pending))
        if finish_state == "after":
            return set(), pending
        await task
        return pending, set()

    monkeypatch.setattr(
        vision_tools,
        "asyncio",
        SimpleNamespace(create_task=real_asyncio.create_task, wait=controlled_wait),
    )

    async def describe(_url, _prompt):
        return "最终视频结论"

    assistant = Assistant()
    result = await vision_tools.VisionToolMixin()._describe_media_with_pending_task(
        ai_assistant=assistant,
        media_type="video",
        media_id="vid",
        media_url="https://example.test/video.mp4",
        prompt="看看动作",
        describe_func=describe,
        request_context={},
    )
    assert timeouts == [15]
    assert result == "最终视频结论"
    assert bool(assistant.feedback) is expect_progress
    if expect_progress:
        assert "还需要一点时间" in assistant.feedback[0]
        assert assistant.feedback[0] != result


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "context",
    [
        "这张是自拍照",
        "群友发的聊天截图",
        "复习资料",
        "这是我画的作品",
        "做成羞辱图嘲笑他",
        "这是明确发给别人的图",
    ],
)
async def test_r117_restricted_automatic_candidates_leave_no_artifacts(
    tmp_path,
    monkeypatch,
    context,
):
    from src.services._meme_library import automatic

    library = MemeLibraryStore(tmp_path, 123)
    data = {("automation", "collect"): True}
    service = SimpleNamespace(
        library=library,
        group=SimpleNamespace(group_id=123),
        enabled=True,
        get_state_entry=lambda scope, key: data.get((scope, key)),
        put_state_entry=lambda scope, key, value: data.update({(scope, key): value}),
    )
    classifier = AsyncMock(return_value={"caption": "开心大笑", "reaction": "大笑"})
    monkeypatch.setattr(automatic, "classify", classifier)
    url = "data:image/png;base64," + base64.b64encode(
        _png_payload(text="meme"),
    ).decode("ascii")
    try:
        await automatic.collect(
            service,
            None,
            7,
            url,
            found_context=context,
        )
        assert classifier.await_count == 0
        assert library.stats()["items"] == 0
        assert list(library.media_dir.iterdir()) == []
        assert ("automation", "recent") not in data
    finally:
        library.conn.close()


@pytest.mark.asyncio
async def test_r117_classifier_receives_context_and_explicit_exclusion_policy(
    monkeypatch,
):
    import src.services._ai.model_requests as model_requests
    import src.support.ai as ai_support
    from src.services._meme_library import automatic

    captured = {}

    class Client:
        def close(self):
            return None

    async def completion(_client, **kwargs):
        captured.update(kwargs)
        return SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(content=json.dumps({
                "safe": True,
                "reaction": "大笑",
                "caption": "开心大笑",
            }, ensure_ascii=False))),
        ])

    monkeypatch.setattr(ai_support, "has_upstream_for_model", lambda _model: True)
    monkeypatch.setattr(
        ai_support,
        "get_upstream_context",
        lambda _model: SimpleNamespace(client=Client()),
    )
    monkeypatch.setattr(model_requests, "create_completion", completion)

    result = await automatic.classify(
        _png_payload(text="meme"),
        None,
        7,
        found_context="公开群聊中的普通反应图",
    )
    assert result == {
        "safe": True,
        "reaction": "大笑",
        "caption": "开心大笑",
    }
    prompt = json.dumps(captured["messages"], ensure_ascii=False)
    for category in ("自拍", "截图", "资料", "作品", "羞辱", "发给他人"):
        assert category in prompt
    assert "公开群聊中的普通反应图" in prompt


def test_r120_same_base_with_different_text_or_action_is_not_merged(tmp_path):
    store = MemeLibraryStore(tmp_path, 123)
    try:
        first_text = store.add_image(
            _png_payload(text="HAHA"),
            suffix=".png",
            media_type="png",
            category="反应",
            caption="开心",
        )
        second_text = store.add_image(
            _png_payload(text="MEH"),
            suffix=".png",
            media_type="png",
            category="反应",
            caption="无语",
        )
        assert first_text[1] is True and second_text[1] is True
        assert first_text[0].id != second_text[0].id

        first_action = _gif_payload(
            [(2, 8, 12, 18), (16, 8, 26, 18)],
        )
        second_action = _gif_payload(
            [(8, 8, 18, 18), (16, 8, 26, 18)],
        )
        assert first_action != second_action
        first_gif = store.add_image(
            first_action,
            suffix=".gif",
            media_type="gif",
            category="反应",
            caption="动作一",
        )
        second_gif = store.add_image(
            second_action,
            suffix=".gif",
            media_type="gif",
            category="反应",
            caption="动作二",
        )
        assert first_gif[1] is True and second_gif[1] is True
        assert first_gif[0].id != second_gif[0].id
        assert store.stats()["items"] == 4
    finally:
        store.conn.close()


@pytest.mark.parametrize(
    "variant",
    ["jpeg", "resize_png", "webp", "resize_jpeg"],
)
def test_r119_perceptual_duplicate_does_not_insert_or_increment(tmp_path, variant):
    store = MemeLibraryStore(tmp_path, 123)
    try:
        image = _scene_image()
        original = _encode_image(image, "PNG")
        item, created = store.add_image(
            original,
            suffix=".png",
            media_type="png",
            category="反应",
            caption="原始图",
        )
        assert created is True
        original_files = sorted(path.name for path in store.media_dir.iterdir())

        if variant == "jpeg":
            candidate = _encode_image(image, "JPEG", quality=35)
            suffix, media_type = ".jpg", "jpeg"
        elif variant == "resize_png":
            candidate = _encode_image(
                image.resize((240, 160), Image.Resampling.LANCZOS),
                "PNG",
            )
            suffix, media_type = ".png", "png"
        elif variant == "webp":
            candidate = _encode_image(image, "WEBP", quality=45)
            suffix, media_type = ".webp", "webp"
        else:
            candidate = _encode_image(
                image.resize((240, 160), Image.Resampling.LANCZOS),
                "JPEG",
                quality=45,
            )
            suffix, media_type = ".jpg", "jpeg"

        duplicate, duplicate_created = store.add_image(
            candidate,
            suffix=suffix,
            media_type=media_type,
            category="反应",
            caption="重复变体",
        )
        assert duplicate_created is False
        assert duplicate.id == item.id
        assert store.stats() == {"items": 1, "bytes": len(original)}
        assert sorted(path.name for path in store.media_dir.iterdir()) == original_files
    finally:
        store.conn.close()


def test_r119_text_crop_color_and_content_changes_are_not_merged(tmp_path):
    store = MemeLibraryStore(tmp_path, 123)
    try:
        original_image = _scene_image(text="HAHA")
        original = _encode_image(original_image, "PNG")
        first_item, first_created = store.add_image(
            original,
            suffix=".png",
            media_type="png",
            category="反应",
            caption="原始图",
        )
        assert first_created is True

        variants = [
            (
                _encode_image(_scene_image(text="HEHE"), "PNG"),
                ".png",
                "png",
                "不同文字",
            ),
            (
                _encode_image(
                    _scene_image(text="HEHE", font_size=12),
                    "PNG",
                ),
                ".png",
                "png",
                "小字号不同文字",
            ),
            (
                _encode_image(
                    _scene_image(shape_color=(40, 180, 70)),
                    "PNG",
                ),
                ".png",
                "png",
                "局部改色",
            ),
            (
                _encode_image(
                    _scene_image(with_polygon=False),
                    "PNG",
                ),
                ".png",
                "png",
                "移除主体图形",
            ),
        ]
        added_ids = {first_item.id}
        for payload, suffix, media_type, caption in variants:
            item, created = store.add_image(
                payload,
                suffix=suffix,
                media_type=media_type,
                category="反应",
                caption=caption,
            )
            assert created is True, caption
            assert item.id not in added_ids, caption
            added_ids.add(item.id)

        cropped_square = _scene_image(square=True)
        square_item, square_created = store.add_image(
            _encode_image(cropped_square, "PNG"),
            suffix=".png",
            media_type="png",
            category="反应",
            caption="方形原图",
        )
        assert square_created is True
        cropped_item, cropped_created = store.add_image(
            _encode_image(cropped_square.crop((12, 12, 408, 408)), "PNG"),
            suffix=".png",
            media_type="png",
            category="反应",
            caption="同比例裁剪",
        )
        assert cropped_created is True
        assert cropped_item.id != square_item.id
        assert store.stats()["items"] == len(added_ids) + 2
    finally:
        store.conn.close()


def test_r119_gif_resize_is_duplicate_but_action_change_is_not(tmp_path):
    store = MemeLibraryStore(tmp_path, 123)
    try:
        action = [(18, 35, 78, 95), (62, 35, 122, 95), (105, 35, 165, 95)]
        original = _resized_gif_payload(action)
        resized = _resized_gif_payload(action, resize=(120, 80))
        different_action = _resized_gif_payload(
            [(18, 35, 78, 95), (48, 35, 108, 95), (105, 35, 165, 95)]
        )

        first, created = store.add_image(
            original,
            suffix=".gif",
            media_type="gif",
            category="反应",
            caption="原动图",
        )
        assert created is True
        duplicate, duplicate_created = store.add_image(
            resized,
            suffix=".gif",
            media_type="gif",
            category="反应",
            caption="缩放动图",
        )
        assert duplicate_created is False
        assert duplicate.id == first.id
        changed, changed_created = store.add_image(
            different_action,
            suffix=".gif",
            media_type="gif",
            category="反应",
            caption="动作变化",
        )
        assert changed_created is True
        assert changed.id != first.id
        assert store.stats()["items"] == 2
    finally:
        store.conn.close()


@pytest.mark.asyncio
async def test_r119_automatic_collect_skips_classifier_for_duplicate_variant(
    tmp_path,
    monkeypatch,
):
    from src.services._meme_library import automatic

    library = MemeLibraryStore(tmp_path, 123)
    image = _scene_image()
    library.add_image(
        _encode_image(image, "PNG"),
        suffix=".png",
        media_type="png",
        category="反应",
        caption="已有",
    )
    state = {("automation", "collect"): True}
    service = SimpleNamespace(
        library=library,
        group=SimpleNamespace(group_id=123),
        enabled=True,
        get_state_entry=lambda scope, key: state.get((scope, key)),
        put_state_entry=lambda scope, key, value: state.update({(scope, key): value}),
    )
    classifier = AsyncMock(return_value={"caption": "重复", "reaction": "大笑"})
    monkeypatch.setattr(automatic, "classify", classifier)
    variant = _encode_image(image.resize((240, 160), Image.Resampling.LANCZOS), "PNG")
    url = "data:image/png;base64," + base64.b64encode(variant).decode("ascii")
    try:
        await automatic.collect(service, None, 7, url)
        assert classifier.await_count == 0
        assert library.stats()["items"] == 1
        assert ("automation", "recent") not in state
    finally:
        library.conn.close()
