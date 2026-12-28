"""图片生成能力上游调用辅助。"""

import asyncio
from pathlib import Path
import time
import traceback
from typing import Optional

import aiohttp

from src.support.ai import config, get_upstream_context, has_upstream_for_model
from src.support.model_cost import CostLedger
from src.services._ai.model_requests import current_model_run

from .model_catalog import classify_upstream_error, ensure_candidates, mark_model_result
from .runtime_stats import estimate_call, record_call


def _image_cost_ledger(job, run):
    db_path = getattr(getattr(getattr(job, "group", None), "db", None), "db_path", None)
    if db_path:
        path = Path(db_path)
        root = path.parents[2] if path.parent.parent.name == "group_management" else Path("data")
        return CostLedger(root)
    if run is not None and getattr(run, "ledger", None) is not None:
        return run.ledger
    return None


def _start_image_observation(job, run, model_name):
    try:
        ledger = _image_cost_ledger(job, run)
        if ledger is None:
            return None, None
        data = getattr(job, "data", {}) or {}
        state = getattr(run, "state", None)
        bot_id = data.get("self_id") or getattr(run, "bot_id", "") or getattr(state, "self_id", "")
        group_id = (
            getattr(getattr(job, "group", None), "group_id", "")
            or data.get("group_id")
            or getattr(run, "group_id", "")
            or getattr(state, "group_id", "")
        )
        user_id = data.get("user_id") or getattr(run, "user_id", "")
        task_id = str(data.get("task_id") or getattr(run, "task_id", "") or "")
        job_id = str(getattr(job, "job_id", "") or "")
        dedupe_key = (
            f"image_generation:{bot_id}:{group_id}:{job_id}:{model_name}"
            if job_id else None
        )
        attempt = ledger.start_native(
            provider="modelscope",
            model=model_name,
            flow="image_generation",
            operation="image_generations_submit",
            unit="image_request",
            units=1,
            task_id=task_id,
            job_id=job_id,
            provider_job_id=str(data.get("provider_task_id") or ""),
            bot_id=bot_id,
            group_id=group_id,
            user_id=user_id,
            dedupe_key=dedupe_key,
        )
        return ledger, attempt
    except Exception:
        return None, None


def _finish_image_observation(
    ledger,
    attempt,
    status,
    *,
    provider_job_id=None,
    provider_request_id=None,
    error_type="",
):
    if ledger is None or not attempt:
        return
    try:
        ledger.finish_native(
            attempt,
            status=status,
            provider_job_id=provider_job_id,
            provider_request_id=provider_request_id,
            error_type=error_type,
        )
    except Exception:
        pass


class ImageGenerationApiMixin:
    async def _generate_image_api(self, prompt: str) -> tuple[bool, str]:
        import json as json_module
        from .image_jobs import current_image_job
        job = current_image_job()

        last_error = "未配置可用的画图模型"
        run = current_model_run()
        try:
            async with aiohttp.ClientSession() as session:
                if job is not None and job.data.get('provider_task_id'):
                    model_name = str(job.data.get('provider_model') or "")
                    upstream = get_upstream_context(model_name)
                    ledger, native = _start_image_observation(job, run, model_name)
                    try:
                        success, value = await self._poll_image_generation(
                            session,
                            upstream.base_url,
                            upstream.headers,
                            job.data['provider_task_id'],
                        )
                    except asyncio.TimeoutError as exc:
                        _finish_image_observation(
                            ledger, native, "timeout", error_type=type(exc).__name__,
                        )
                        raise
                    except Exception as exc:
                        _finish_image_observation(
                            ledger, native, "failed", error_type=type(exc).__name__,
                        )
                        raise
                    status = "success" if success else (
                        "timeout" if "超时" in value else "failed"
                    )
                    _finish_image_observation(
                        ledger,
                        native,
                        status,
                        provider_job_id=job.data['provider_task_id'],
                        error_type="" if success else "generation_failed",
                    )
                    return success, value
                candidates = []
                for capability in ("text_to_image", "image_edit"):
                    values = await ensure_candidates(capability, run=run, limit=3)
                    for model_name in values:
                        if model_name not in candidates:
                            candidates.append(model_name)
                if not candidates:
                    return False, "未找到可在线调用且具备画图能力的模型。"
                for model_name in candidates[:3]:
                    if not has_upstream_for_model(model_name):
                        last_error = f"模型 {model_name} 未配置可用上游"
                        continue
                    started = time.perf_counter()
                    upstream = get_upstream_context(model_name)
                    headers = {
                        **upstream.headers,
                        "X-ModelScope-Async-Mode": "true",
                    }
                    request_body = json_module.dumps(
                        {
                            "model": model_name,
                            "prompt": prompt,
                        },
                        ensure_ascii=False,
                    ).encode("utf-8")
                    if job is not None: job.update(status='submitting', provider_model=model_name)
                    timeout_seconds = estimate_call(
                        model_name,
                        "image_generation",
                        cold_start=600,
                        maximum=1800,
                    )["timeout"]
                    ledger, native = _start_image_observation(job, run, model_name)
                    try:
                        async with session.post(
                            f"{upstream.base_url}/images/generations",
                            headers=headers,
                            data=request_body,
                            timeout=aiohttp.ClientTimeout(total=timeout_seconds),
                        ) as response:
                            if response.status != 200:
                                error_text = await response.text()
                                last_error = f"请求失败: {response.status} - {error_text}"
                                _finish_image_observation(
                                    ledger,
                                    native,
                                    "failed",
                                    error_type=f"http_{response.status}",
                                )
                                native = None
                                kind = classify_upstream_error(response.status, error_text)
                                record_call(
                                    model_name,
                                    "image_generation",
                                    time.perf_counter() - started,
                                    outcome="failure",
                                    stages={"submit": time.perf_counter() - started},
                                )
                                mark_model_result(
                                    model_name,
                                    status="unavailable"
                                    if kind in {"model_unavailable", "model_quota"}
                                    else "degraded",
                                    error=kind,
                                )
                                if kind in {"authentication", "account_quota"}:
                                    return False, f"绘画配置或账号额度不可用：{error_text[:300]}"
                                if kind == "input":
                                    return False, "绘画参数或输入无效，请先修正输入。"
                                continue

                            result = await response.json()
                            print(f"[图片生成] 响应: {result}")
                            image_url = self._extract_image_url(result)
                            if image_url:
                                _finish_image_observation(
                                    ledger,
                                    native,
                                    "success",
                                    provider_job_id=str(result.get("task_id") or ""),
                                    provider_request_id=str(
                                        result.get("request_id") or result.get("id") or ""
                                    ),
                                )
                                native = None
                                record_call(
                                    model_name,
                                    "image_generation",
                                    time.perf_counter() - started,
                                    outcome="success",
                                    stages={"submit": time.perf_counter() - started},
                                )
                                mark_model_result(model_name, status="healthy")
                                return True, image_url

                            task_id = result.get("task_id")
                            request_id = result.get("request_id")
                            if task_id:
                                if job is not None:
                                    job.update(
                                        status='running',
                                        provider_task_id=task_id,
                                        provider_status='SUBMITTED',
                                        submitted_at=time.time(),
                                    )
                                success, value = await self._poll_image_generation(
                                    session,
                                    upstream.base_url,
                                    headers,
                                    task_id,
                                )
                                if success:
                                    _finish_image_observation(
                                        ledger,
                                        native,
                                        "success",
                                        provider_job_id=str(task_id),
                                        provider_request_id=str(request_id or ""),
                                    )
                                    native = None
                                    record_call(
                                        model_name,
                                        "image_generation",
                                        time.perf_counter() - started,
                                        outcome="success",
                                        stages={"generation": time.perf_counter() - started},
                                    )
                                    mark_model_result(model_name, status="healthy")
                                    return True, value
                                last_error = value
                                timed_out = "超时" in value
                                _finish_image_observation(
                                    ledger,
                                    native,
                                    "timeout" if timed_out else "failed",
                                    provider_job_id=str(task_id),
                                    provider_request_id=str(request_id or ""),
                                    error_type="generation_timeout" if timed_out else "generation_failed",
                                )
                                native = None
                                record_call(
                                    model_name,
                                    "image_generation",
                                    time.perf_counter() - started,
                                    outcome="timeout" if timed_out else "failure",
                                    stages={"generation": time.perf_counter() - started},
                                )
                                mark_model_result(model_name, status="degraded", error=value)
                                if timed_out:
                                    return False, value
                                continue
                            if request_id:
                                result2 = await self._fetch_task_result(
                                    session,
                                    upstream.base_url,
                                    headers,
                                    request_id,
                                )
                                if result2:
                                    image_url = self._extract_image_url(result2)
                                    if image_url:
                                        _finish_image_observation(
                                            ledger,
                                            native,
                                            "success",
                                            provider_request_id=str(request_id),
                                        )
                                        native = None
                                        record_call(
                                            model_name,
                                            "image_generation",
                                            time.perf_counter() - started,
                                            outcome="success",
                                            stages={"generation": time.perf_counter() - started},
                                        )
                                        mark_model_result(model_name, status="healthy")
                                        return True, image_url
                            _finish_image_observation(
                                ledger,
                                native,
                                "failed",
                                provider_request_id=str(request_id or ""),
                                error_type="result_unavailable",
                            )
                            native = None
                            last_error = f"未能获取图片: {result}"
                    except asyncio.TimeoutError as exc:
                        _finish_image_observation(
                            ledger, native, "timeout", error_type=type(exc).__name__,
                        )
                        raise
                    except Exception as exc:
                        _finish_image_observation(
                            ledger, native, "failed", error_type=type(exc).__name__,
                        )
                        raise
        except Exception as exc:
            print(f"[图片生成] 失败: {exc}")
            traceback.print_exc()
            return False, f"图片生成失败: {exc}"
        return False, last_error

    async def _fetch_task_result(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        headers: dict,
        request_id: str,
    ) -> Optional[dict]:
        try:
            async with session.get(f"{base_url}/tasks/{request_id}", headers=headers) as response:
                if response.status == 200:
                    result = await response.json()
                    print(f"[图片生成] request_id 查询结果: {result}")
                    return result
        except Exception as exc:
            print(f"[图片生成] request_id 查询失败: {exc}")
        return None

    def _extract_image_url(self, result: dict) -> Optional[str]:
        output_images = result.get("output_images")
        if isinstance(output_images, list) and output_images:
            url = output_images[0]
            if isinstance(url, str) and url:
                return url

        if "images" in result and result["images"]:
            url = result["images"][0].get("url")
            if url:
                return url

        if "data" in result and result["data"]:
            url = result["data"][0].get("url")
            if url:
                return url

        output = result.get("output", {})
        if isinstance(output, dict):
            if "data" in output and output["data"]:
                url = output["data"][0].get("url")
                if url:
                    return url
            if "results" in output and output["results"]:
                url = output["results"][0].get("url")
                if url:
                    return url
            if "image_url" in output:
                return output["image_url"]

        if "results" in result and result["results"]:
            url = result["results"][0].get("url")
            if url:
                return url
        if "image_url" in result:
            return result["image_url"]
        return None

    async def _poll_image_generation(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        headers: dict,
        task_id: str,
    ) -> tuple[bool, str]:
        start_time = time.time()
        from .image_jobs import current_image_job
        job = current_image_job()
        deadline = (
            float(job.data.get("deadline") or 0)
            if job is not None
            else start_time + float(config.image_gen_max_wait)
        )
        if job is not None and not deadline:
            deadline = start_time + 1800
        poll_url = f"{base_url}/tasks/{task_id}"
        poll_headers = {
            **headers,
            "X-ModelScope-Task-Type": "image_generation",
        }

        await asyncio.sleep(1.0)
        while time.time() < deadline:
            try:
                async with session.get(
                    poll_url,
                    headers=poll_headers,
                    timeout=aiohttp.ClientTimeout(total=30),
                ) as response:
                    result = await response.json()
                    print(f"[图片生成] 轮询响应: {result}")

                    errors = result.get("errors", {})
                    if isinstance(errors, dict) and errors.get("code") == 500:
                        error_msg = errors.get("message", "")
                        if "task not found" in error_msg.lower():
                            await asyncio.sleep(config.image_gen_poll_interval)
                            continue
                        return False, f"服务器错误: {error_msg}"

                    status = result.get("status") or result.get("task_status")
                    if job is not None and job.data.get('provider_status') != status:
                        job.update(
                            provider_status=status,
                            last_poll_at=time.time(),
                            waited_seconds=round(time.time() - start_time, 2),
                        )
                    elif job is not None:
                        job.update(
                            last_poll_at=time.time(),
                            waited_seconds=round(time.time() - start_time, 2),
                        )
                    if status in ("SUCCEED", "SUCCEEDED", "SUCCESS"):
                        image_url = self._extract_image_url(result)
                        if image_url:
                            return True, image_url
                        return False, f"任务完成但未获取到图片 URL: {result}"
                    if status in {"FAILED", "CANCELLED", "CANCELED", "EXPIRED"}:
                        error_msg = errors.get("message") if isinstance(errors, dict) else None
                        error_msg = error_msg or result.get("message", result.get("error", "未知错误"))
                        return False, f"生成失败: {error_msg}"
                    await asyncio.sleep(config.image_gen_poll_interval)
            except Exception as exc:
                print(f"[图片生成] 轮询错误: {exc}")
                await asyncio.sleep(config.image_gen_poll_interval)
        return False, "图片生成超时"


__all__ = ["ImageGenerationApiMixin"]
