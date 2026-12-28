"""视觉描述能力上游调用辅助。"""

import asyncio
import base64
import json
import re
import math
from pathlib import Path
import subprocess
import tempfile
import time
import traceback
from typing import Optional

import aiohttp

from src.support.ai import config, get_upstream_context, has_upstream_for_model
from src.services._ai.message_utils import resolve_local_media_path
from src.services._ai.model_requests import current_model_run

from .model_catalog import classify_upstream_error, ensure_candidates, mark_model_result
from .runtime_stats import estimate_call, record_call


VISION_IMAGE_INPUT_TOKEN_ESTIMATE = 1024
VISION_VIDEO_INPUT_TOKEN_ESTIMATE = 2048


class VisionDescribeApiMixin:
    @staticmethod
    def _build_local_image_data_url(image_path: Path) -> str:
        suffix = image_path.suffix.lower()
        if suffix in {".jpg", ".jpeg"}:
            mime_type = "image/jpeg"
        elif suffix == ".webp":
            mime_type = "image/webp"
        elif suffix == ".gif":
            mime_type = "image/gif"
        else:
            mime_type = "image/png"

        image_bytes = image_path.read_bytes()
        encoded = base64.b64encode(image_bytes).decode("utf-8")
        return f"data:{mime_type};base64,{encoded}"

    @staticmethod
    def _sample_video(path, prompt, preview):
        import numpy as np
        options = ["-v", "error", "-protocol_whitelist", "file,pipe"]
        def run(*args):
            return subprocess.run(args, timeout=30, check=True, capture_output=True).stdout

        info = json.loads(run("ffprobe", *options, "-show_entries", "format=duration:stream=codec_type",
                              "-of", "json", str(path)))
        duration = float(info["format"]["duration"])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("视频时长无效。")
        start, end = 0, duration
        position = re.search(r"(?:(\d+)\s*(?:分|[:：])\s*(\d+)|(\d+)\s*秒)", prompt)
        if position:
            second = int(position[1] or 0)*60 + int(position[2] or position[3])
            if second >= duration:
                raise ValueError("指定时间超出视频长度。")
            start, end = max(0, second-1), min(duration, second+1)
        elif "后半" in prompt:
            start = duration / 2
        elif "前半" in prompt:
            end = duration / 2
        source = ["ffmpeg", "-nostdin", "-y", *options, "-ss", str(start), "-i", str(path)]
        # 按时间等距采样，末尾不足一帧时用最后可读画面补足拼图。
        run(*source, "-an", "-vf", f"trim=duration={end-start},scale=480:480:force_original_aspect_ratio=decrease,"
            f"tpad=stop_mode=clone:stop_duration={max(1, end-start)},fps={6/(end-start)},tile=3x2",
            "-frames:v", "1", str(preview))
        if not preview.stat().st_size:
            raise ValueError("没有可解码的视频帧。")
        coverage = f"画面为 {start:.2f}～{end:.2f} 秒的六帧采样，间隔内的动作未核实。"
        if not any(t["codec_type"] == "audio" for t in info["streams"]):
            return coverage + "文件没有音轨。"
        if not re.search("声音|听|音频|音乐|音轨|配乐|歌曲|说话|弹奏|唱|乐器|语音|响度|音量", prompt):
            return coverage + "有音轨，未分析声音。"
        try:
            audio = run(*source, "-vn", "-t", str(min(120, end-start)), "-ac", "1", "-ar", "16000",
                        "-f", "f32le", "pipe:1")
            samples = np.frombuffer(audio, dtype="<f4")
            if not samples.size or not np.isfinite(samples).all():
                return coverage + "音轨未读到有效采样。"
            power = np.mean(np.square(samples, dtype=np.float64))
            if not power:
                return coverage + (f"音轨实测 {start:.2f}～{start+samples.size/16000:.2f} 秒，"
                                   "数字静音。未核实语义、旋律或演奏内容。")
            level = 10 * math.log10(power)
            peak = 20 * math.log10(max(float(np.max(np.abs(samples))), 1e-9))
            frame = 400
            usable = samples[: samples.size // frame * frame].reshape(-1, frame)
            frame_rms = np.sqrt(np.mean(np.square(usable, dtype=np.float64), axis=1))
            silence_ratio = float(np.mean(frame_rms < 10 ** (-50 / 20)))
            details = (f"均方根电平 {level:.1f} dBFS，峰值 {peak:.1f} dBFS，"
                       f"-50 dBFS 以下静音帧占比 {silence_ratio * 100:.0f}%")
            try:
                import librosa
                mono = samples.astype(np.float32)
                centroid = float(np.mean(librosa.feature.spectral_centroid(y=mono, sr=16000)))
                tempo, _ = librosa.beat.beat_track(y=mono, sr=16000)
                tempo_value = float(np.asarray(tempo).reshape(-1)[0])
                if math.isfinite(centroid) and centroid > 0:
                    details += f"，频谱重心约 {centroid:.0f} Hz"
                if math.isfinite(tempo_value) and tempo_value > 0 and silence_ratio < 0.95:
                    details += f"，节拍估计约 {tempo_value:.0f} BPM（仅供参考）"
            except Exception:
                details += "，频谱/节拍估计暂不可用"
            return coverage + (f"音轨实测 {start:.2f}～{start+samples.size/16000:.2f} 秒，{details}。"
                               "以上仅为本地信号级证据，未核实语义、旋律、和声或演奏内容。")
        except subprocess.SubprocessError:
            return coverage + "音轨解码失败。"

    async def _describe_local_video_api(self, video_path: Path, prompt: Optional[str] = None) -> str:
        if not video_path.exists():
            return f"视频识别失败: 本地文件不存在 {video_path}"

        preview_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as file:
                preview_path = Path(file.name)
            evidence = await asyncio.to_thread(self._sample_video, video_path, prompt or "", preview_path)
            preview_prompt = (
                (prompt or "请简洁描述这个视频的内容，包括主要人物、动作和场景，不超过150字。").strip()
                + "\n从左到右、从上到下，只陈述可见内容，不推断声音。" + evidence
            )
            result = await self._describe_image_api(str(preview_path), preview_prompt)
            if not result or result.startswith(("图片识别失败", "❌", "未找到")):
                return "视频识别失败，" + evidence
            return result + "\n" + evidence
        except Exception as exc:
            print(f"[视觉API] 本地视频识别失败: {exc}")
            traceback.print_exc()
            return f"视频识别失败: {exc}"
        finally:
            if preview_path and preview_path.exists():
                preview_path.unlink()

    async def _describe_image_api(self, image_url: str, prompt: Optional[str] = None) -> str:
        if not prompt:
            prompt = config.vision_default_prompt

        local_image_path = resolve_local_media_path(image_url)
        request_image_url = image_url
        if local_image_path is not None:
            if not local_image_path.exists():
                return f"图片识别失败: 本地文件不存在 {local_image_path}"
            request_image_url = self._build_local_image_data_url(local_image_path)
        return await self._request_vision(
            task_type="image_understanding",
            content=[
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": request_image_url}},
            ],
            max_tokens=300,
            cold_start=120,
            maximum=300,
            error_prefix="图片识别失败",
        )

    async def _describe_video_api(self, video_url: str, prompt: Optional[str] = None) -> str:
        if not prompt:
            prompt = "请简洁描述这个视频的内容，包括主要人物、动作和场景，不超过150字。"

        local_video_path = resolve_local_media_path(video_url)
        if local_video_path is not None:
            return await self._describe_local_video_api(local_video_path, prompt)

        return await self._request_vision(
            task_type="video_understanding",
            content=[
                {"type": "text", "text": prompt + "\n仅就可见画面回答。该接口未独立核验音轨，涉及声音时说明限制。"},
                {"type": "video_url", "video_url": {"url": video_url}},
            ],
            max_tokens=500,
            cold_start=180,
            maximum=600,
            error_prefix="视频识别失败",
        )

    @staticmethod
    def _estimate_vision_input_tokens(content):
        from src.services._memory.runtime import count_tokens

        text_tokens = 0
        images = 0
        videos = 0
        for part in content or ():
            if not isinstance(part, dict):
                text_tokens += count_tokens(str(part))
                continue
            kind = part.get("type")
            if kind == "image_url":
                images += 1
            elif kind == "video_url":
                videos += 1
            elif kind == "text":
                text_tokens += count_tokens(part.get("text") or "")
            else:
                text_tokens += count_tokens(
                    json.dumps(part, ensure_ascii=False, default=str),
                )
        return max(
            1,
            text_tokens
            + images * VISION_IMAGE_INPUT_TOKEN_ESTIMATE
            + videos * VISION_VIDEO_INPUT_TOKEN_ESTIMATE,
        ), images + videos

    async def _request_vision(
        self,
        *,
        task_type,
        content,
        max_tokens,
        cold_start,
        maximum,
        error_prefix,
    ):
        import json as json_module

        last_error = "未配置可用的视觉模型"
        run = current_model_run()
        input_tokens, media_count = self._estimate_vision_input_tokens(content)
        candidates = await ensure_candidates(task_type, run=run, limit=3)
        if not candidates:
            return "未找到可在线调用且具备所需能力的视觉模型。"
        async with aiohttp.ClientSession() as session:
            for model_name in candidates[:3]:
                if not has_upstream_for_model(model_name):
                    last_error = f"模型 {model_name} 未配置可用上游"
                    continue
                started = time.perf_counter()
                estimate = estimate_call(
                    model_name,
                    task_type,
                    cold_start=cold_start,
                    maximum=maximum,
                )
                upstream = get_upstream_context(model_name)
                request_body = json_module.dumps(
                    {
                        "model": model_name,
                        "messages": [{"role": "user", "content": content}],
                        "max_tokens": max_tokens,
                        "stream": False,
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                from types import SimpleNamespace
                from src.services._ai.model_requests import ModelRun, CostLedger
                current = run or ModelRun(None, task_type)
                if current.ledger is None:
                    current.ledger = CostLedger()
                current.before()
                attempt = current.ledger.reserve(
                    current,
                    model_name,
                    task_type,
                    (input_tokens, max_tokens),
                    metrics={
                        "provider": "modelscope",
                        "stage": task_type,
                        "images": media_count,
                    },
                )
                tokens = provider_id = None
                success = False
                try:
                    async with session.post(
                        f"{upstream.base_url}/chat/completions",
                        headers=dict(upstream.headers),
                        data=request_body,
                        timeout=aiohttp.ClientTimeout(total=estimate["timeout"]),
                    ) as response:
                        if response.status != 200:
                            error_text = await response.text()
                            last_error = f"{error_prefix}: {response.status} - {error_text}"
                            kind = classify_upstream_error(response.status, error_text)
                            record_call(
                                model_name,
                                task_type,
                                time.perf_counter() - started,
                                outcome="failure",
                                stages={"upstream": time.perf_counter() - started},
                            )
                            mark_model_result(
                                model_name,
                                status="unavailable"
                                if kind in {"model_unavailable", "model_quota"}
                                else "degraded",
                                error=kind,
                            )
                            if kind in {"authentication", "account_quota"}:
                                return f"{error_prefix}: {error_text[:300]}"
                            if kind == "input":
                                return f"{error_prefix}: 输入或图片地址无效，请先修正输入。"
                            continue
                        result = await response.json()
                        provider_id = result.get("id")
                        if isinstance(result.get("usage"), dict):
                            tokens = SimpleNamespace(**result["usage"])
                        choices = result.get("choices", [])
                        message = choices[0].get("message", {}) if choices else {}
                        output = message.get("content", "")
                        if output:
                            record_call(
                                model_name,
                                task_type,
                                time.perf_counter() - started,
                                outcome="success",
                                stages={"upstream": time.perf_counter() - started},
                            )
                            mark_model_result(model_name, status="healthy")
                            success = True
                            return output
                        last_error = "无法识别图片内容" if task_type == "image_understanding" else "无法识别视频内容"
                except asyncio.TimeoutError:
                    last_error = f"{error_prefix}超时，请稍后再试"
                    record_call(
                        model_name,
                        task_type,
                        time.perf_counter() - started,
                        outcome="timeout",
                        stages={"upstream": time.perf_counter() - started},
                    )
                    mark_model_result(model_name, status="degraded", error="timeout")
                except Exception as exc:
                    last_error = f"{error_prefix}: {exc}"
                    record_call(
                        model_name,
                        task_type,
                        time.perf_counter() - started,
                        outcome="error",
                        stages={"upstream": time.perf_counter() - started},
                    )
                    mark_model_result(model_name, status="degraded", error=type(exc).__name__)
                finally:
                    current.ledger.settle(attempt, tokens, failed=not success, provider_id=provider_id)
                    current.record(SimpleNamespace(usage=tokens), failed=not success)
                    if hasattr(upstream, "client"):
                        upstream.client.close()
        return last_error


__all__ = ["VisionDescribeApiMixin"]
