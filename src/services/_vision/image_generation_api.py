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
from .runtime_stats import estimate_call, image_variant, record_call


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


def _record_model_call(*args, **kwargs):
    try:
        return record_call(*args, **kwargs)
    except Exception as exc:
        print(f"[图片生成] 耗时统计写入失败: {exc}")
        return None


def _mark_model_health(model, **kwargs):
    try:
        return mark_model_result(model, **kwargs)
    except Exception as exc:
        print(f"[图片生成] 模型健康状态写入失败: {exc}")
        return None


class _CatalogRefreshBudget:
    def __init__(self, used=False):
        self.catalog_refresh_used = bool(used)

    def reserve_catalog_refresh(self):
        if self.catalog_refresh_used:
            return False
        self.catalog_refresh_used = True
        return True


def _image_result_variant(result, fallback=""):
    result = result if isinstance(result, dict) else {}
    output = result.get("output") if isinstance(result.get("output"), dict) else {}
    size = (
        result.get("size")
        or result.get("image_size")
        or result.get("resolution")
        or output.get("size")
        or output.get("image_size")
    )
    count = None
    for container in (result, output):
        for key in ("output_images", "images", "data", "results"):
            value = container.get(key)
            if isinstance(value, list) and value:
                count = len(value)
                break
        if count is not None:
            break
    if count is None:
        for container in (result, output):
            for key in ("n", "image_count", "count"):
                if container.get(key):
                    count = container.get(key)
                    break
            if count is not None:
                break
    if size or count:
        return image_variant(size=size, count=count or 1)
    return str(fallback or image_variant())


def _complete_image_success(
    job,
    model_name,
    image_url,
    result,
    elapsed,
    stages,
):
    variant = _image_result_variant(
        result,
        job.data.get("variant") if job is not None else "",
    )
    if job is not None:
        job.update(
            status="ready",
            image_url=image_url,
            provider_model=model_name,
            provider_status="SUCCEEDED",
            variant=variant,
            generation_finished_at=time.time(),
            model_stats={
                "model": model_name,
                "variant": variant,
                "elapsed": max(0.0, float(elapsed or 0)),
                "stages": dict(stages or {}),
            },
        )
    _record_model_call(
        model_name,
        "image_generation",
        elapsed,
        outcome="success",
        variant=variant,
        stages=stages,
    )
    _mark_model_health(model_name, status="healthy")
    return variant


class ImageGenerationApiMixin:
    async def _generate_image_api(self, prompt: str) -> tuple[bool, str]:
        import json as json_module
        from .image_jobs import current_image_job
        job = current_image_job()

        last_error = "未配置可用的画图模型"
        run = current_model_run()
        catalog_budget = run or _CatalogRefreshBudget(
            bool(job.data.get("catalog_refresh_used")) if job is not None else False
        )

        async def load_candidates():
            ordered = []
            for capability in ("text_to_image", "image_edit"):
                values = await ensure_candidates(
                    capability,
                    run=catalog_budget,
                    limit=3,
                )
                for model_name in values:
                    if model_name not in ordered:
                        ordered.append(model_name)
            return ordered

        try:
            async with aiohttp.ClientSession() as session:
                if job is not None and job.data.get('provider_task_id'):
                    model_name = str(job.data.get('provider_model') or "")
                    if not model_name or not has_upstream_for_model(model_name):
                        return False, f"模型 {model_name or 'unknown'} 未配置可用上游"
                    upstream = get_upstream_context(model_name)
                    ledger, native = _start_image_observation(job, run, model_name)
                    base_stages = dict(job.data.get("stats_timing") or {})
                    accepted_at = float(
                        job.data.get("stats_accepted_at")
                        or job.data.get("submitted_at")
                        or job.data.get("started_at")
                        or time.time()
                    )
                    try:
                        success, value, result = await self._poll_image_generation_with_result(
                            session,
                            upstream.base_url,
                            upstream.headers,
                            job.data['provider_task_id'],
                        )
                        stages = {
                            **base_stages,
                            "generation": max(0.0, time.time() - accepted_at),
                        }
                        elapsed = sum(float(stage or 0) for stage in stages.values())
                        if success:
                            _complete_image_success(
                                job,
                                model_name,
                                value,
                                result,
                                elapsed,
                                stages,
                            )
                            _finish_image_observation(
                                ledger,
                                native,
                                "success",
                                provider_job_id=str(job.data.get('provider_task_id') or ""),
                                provider_request_id=str(
                                    job.data.get("provider_request_id") or ""
                                ),
                            )
                            native = None
                            return True, value
                        timed_out = "超时" in value
                        _finish_image_observation(
                            ledger,
                            native,
                            "timeout" if timed_out else "failed",
                            provider_job_id=str(job.data.get('provider_task_id') or ""),
                            provider_request_id=str(
                                job.data.get("provider_request_id") or ""
                            ),
                            error_type="generation_timeout" if timed_out else "generation_failed",
                        )
                        native = None
                        _record_model_call(
                            model_name,
                            "image_generation",
                            elapsed,
                            outcome="timeout" if timed_out else "failure",
                            variant=str(job.data.get("variant") or image_variant()),
                            stages=stages,
                        )
                        _mark_model_health(model_name, status="degraded", error=value)
                        return False, value
                    except asyncio.TimeoutError as exc:
                        _finish_image_observation(
                            ledger, native, "timeout", error_type=type(exc).__name__,
                        )
                        _record_model_call(
                            model_name,
                            "image_generation",
                            time.time() - accepted_at,
                            outcome="timeout",
                            variant=str(job.data.get("variant") or image_variant()),
                            stages=base_stages,
                        )
                        _mark_model_health(model_name, status="degraded", error="timeout")
                        return False, "图片生成超时"
                    except Exception as exc:
                        _finish_image_observation(
                            ledger, native, "failed", error_type=type(exc).__name__,
                        )
                        _record_model_call(
                            model_name,
                            "image_generation",
                            max(0.0, time.time() - accepted_at),
                            outcome="failure",
                            variant=str(job.data.get("variant") or image_variant()),
                            stages=base_stages,
                        )
                        _mark_model_health(
                            model_name,
                            status="degraded",
                            error=type(exc).__name__,
                        )
                        return False, f"图片生成失败: {exc}"
                candidates = await load_candidates()
                if not candidates:
                    return False, "未找到可在线调用且具备画图能力的模型。"

                attempted = set()
                while len(attempted) < 3:
                    model_name = next(
                        (item for item in candidates if item not in attempted),
                        None,
                    )
                    if not model_name:
                        break
                    attempted.add(model_name)
                    if not has_upstream_for_model(model_name):
                        last_error = f"模型 {model_name} 未配置可用上游"
                        continue
                    if job is not None:
                        deadline = float(job.data.get("deadline") or 0)
                        if deadline and time.time() >= deadline:
                            return False, "图片生成超时"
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
                    if job is not None:
                        job.update(
                            status='submitting',
                            provider_model=model_name,
                            provider_task_id="",
                            provider_request_id="",
                            provider_status="PREPARING",
                            stats_timing={},
                            stats_accepted_at=0,
                        )
                    try:
                        timeout_seconds = estimate_call(
                            model_name,
                            "image_generation",
                            cold_start=600,
                            maximum=1800,
                            variant=str(job.data.get("variant") or image_variant())
                            if job is not None else "",
                        )["timeout"]
                    except Exception as exc:
                        print(f"[图片生成] 耗时估计读取失败: {exc}")
                        timeout_seconds = 600
                    if job is not None:
                        remaining = float(job.data.get("deadline") or 0) - time.time()
                        if remaining > 0:
                            timeout_seconds = min(float(timeout_seconds), remaining)
                    ledger, native = _start_image_observation(job, run, model_name)
                    task_accepted = False
                    try:
                        async with session.post(
                            f"{upstream.base_url}/images/generations",
                            headers=headers,
                            data=request_body,
                            timeout=aiohttp.ClientTimeout(total=timeout_seconds),
                        ) as response:
                            response_entered = time.perf_counter()
                            if response.status != 200:
                                error_text = await response.text()
                                body_at = time.perf_counter()
                                last_error = f"请求失败: {response.status} - {error_text}"
                                _finish_image_observation(
                                    ledger,
                                    native,
                                    "failed",
                                    error_type=f"http_{response.status}",
                                )
                                native = None
                                kind = classify_upstream_error(response.status, error_text)
                                stages = {
                                    "submit": response_entered - started,
                                    "upstream": body_at - response_entered,
                                }
                                _record_model_call(
                                    model_name,
                                    "image_generation",
                                    body_at - started,
                                    outcome="rate_limit" if kind == "rate_limit" else "failure",
                                    variant=str(job.data.get("variant") or image_variant())
                                    if job is not None else "",
                                    stages=stages,
                                )
                                if kind not in {"authentication", "account_quota", "input"}:
                                    _mark_model_health(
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
                                if kind in {"model_unavailable", "model_quota"}:
                                    candidates = await load_candidates()
                                continue

                            result = await response.json()
                            payload_at = time.perf_counter()
                            print(f"[图片生成] 响应: {result}")
                            base_stages = {
                                "submit": response_entered - started,
                                "upstream": payload_at - response_entered,
                            }
                            image_url = self._extract_image_url(result)
                            if image_url:
                                stages = {**base_stages, "generation": 0.0}
                                elapsed = payload_at - started
                                _complete_image_success(
                                    job,
                                    model_name,
                                    image_url,
                                    result,
                                    elapsed,
                                    stages,
                                )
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
                                return True, image_url

                            task_id = result.get("task_id")
                            request_id = result.get("request_id")
                            if task_id:
                                task_accepted = True
                                accepted_at = time.time()
                                if job is not None:
                                    job.update(
                                        status='running',
                                        provider_task_id=task_id,
                                        provider_request_id=str(request_id or ""),
                                        provider_status='SUBMITTED',
                                        submitted_at=accepted_at,
                                        stats_timing=base_stages,
                                        stats_accepted_at=accepted_at,
                                    )
                                success, value, polled_result = await self._poll_image_generation_with_result(
                                    session,
                                    upstream.base_url,
                                    headers,
                                    task_id,
                                )
                                generation_seconds = max(
                                    0.0,
                                    time.perf_counter() - payload_at,
                                )
                                stages = {
                                    **base_stages,
                                    "generation": generation_seconds,
                                }
                                elapsed = time.perf_counter() - started
                                if success:
                                    _complete_image_success(
                                        job,
                                        model_name,
                                        value,
                                        polled_result or result,
                                        elapsed,
                                        stages,
                                    )
                                    _finish_image_observation(
                                        ledger,
                                        native,
                                        "success",
                                        provider_job_id=str(task_id),
                                        provider_request_id=str(request_id or ""),
                                    )
                                    native = None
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
                                _record_model_call(
                                    model_name,
                                    "image_generation",
                                    elapsed,
                                    outcome="timeout" if timed_out else "failure",
                                    variant=str(job.data.get("variant") or image_variant())
                                    if job is not None else "",
                                    stages=stages,
                                )
                                _mark_model_health(model_name, status="degraded", error=value)
                                if timed_out:
                                    return False, value
                                if job is not None:
                                    job.update(
                                        status="submitting",
                                        provider_task_id="",
                                        provider_request_id="",
                                        provider_status="",
                                        stats_timing={},
                                        stats_accepted_at=0,
                                    )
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
                                        stages = {
                                            **base_stages,
                                            "generation": max(
                                                0.0,
                                                time.perf_counter() - payload_at,
                                            ),
                                        }
                                        elapsed = time.perf_counter() - started
                                        _complete_image_success(
                                            job,
                                            model_name,
                                            image_url,
                                            result2,
                                            elapsed,
                                            stages,
                                        )
                                        _finish_image_observation(
                                            ledger,
                                            native,
                                            "success",
                                            provider_request_id=str(request_id),
                                        )
                                        native = None
                                        return True, image_url
                            stages = {**base_stages, "generation": 0.0}
                            _finish_image_observation(
                                ledger,
                                native,
                                "failed",
                                provider_request_id=str(request_id or ""),
                                error_type="result_unavailable",
                            )
                            native = None
                            _record_model_call(
                                model_name,
                                "image_generation",
                                time.perf_counter() - started,
                                outcome="failure",
                                variant=str(job.data.get("variant") or image_variant())
                                if job is not None else "",
                                stages=stages,
                            )
                            _mark_model_health(
                                model_name,
                                status="degraded",
                                error="result_unavailable",
                            )
                            last_error = f"未能获取图片: {result}"
                    except asyncio.TimeoutError as exc:
                        _finish_image_observation(
                            ledger, native, "timeout", error_type=type(exc).__name__,
                        )
                        elapsed = time.perf_counter() - started
                        _record_model_call(
                            model_name,
                            "image_generation",
                            elapsed,
                            outcome="timeout",
                            variant=str(job.data.get("variant") or image_variant())
                            if job is not None else "",
                            stages={"submit": elapsed},
                        )
                        _mark_model_health(model_name, status="degraded", error="timeout")
                        if task_accepted or (
                            job is not None
                            and float(job.data.get("deadline") or 0)
                            and time.time() >= float(job.data.get("deadline") or 0)
                        ):
                            return False, "图片生成超时"
                        last_error = f"图片生成请求超时: {exc}"
                        if job is not None:
                            job.update(
                                status="submitting",
                                provider_task_id="",
                                provider_request_id="",
                                provider_status="",
                                stats_timing={},
                                stats_accepted_at=0,
                            )
                        continue
                    except asyncio.CancelledError:
                        _finish_image_observation(
                            ledger, native, "failed", error_type="CancelledError",
                        )
                        raise
                    except Exception as exc:
                        _finish_image_observation(
                            ledger, native, "failed", error_type=type(exc).__name__,
                        )
                        elapsed = time.perf_counter() - started
                        _record_model_call(
                            model_name,
                            "image_generation",
                            elapsed,
                            outcome="failure",
                            variant=str(job.data.get("variant") or image_variant())
                            if job is not None else "",
                            stages={"submit": elapsed},
                        )
                        _mark_model_health(
                            model_name,
                            status="degraded",
                            error=type(exc).__name__,
                        )
                        last_error = f"图片生成失败: {exc}"
                        if task_accepted:
                            return False, last_error
                        if job is not None:
                            job.update(
                                status="submitting",
                                provider_task_id="",
                                provider_request_id="",
                                provider_status="",
                                stats_timing={},
                                stats_accepted_at=0,
                            )
                        continue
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

    async def _poll_image_generation_with_result(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        headers: dict,
        task_id: str,
    ) -> tuple[bool, str, dict]:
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
                        return False, f"服务器错误: {error_msg}", result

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
                            return True, image_url, result
                        return False, f"任务完成但未获取到图片 URL: {result}", result
                    if status in {"FAILED", "CANCELLED", "CANCELED", "EXPIRED"}:
                        error_msg = errors.get("message") if isinstance(errors, dict) else None
                        error_msg = error_msg or result.get("message", result.get("error", "未知错误"))
                        return False, f"生成失败: {error_msg}", result
                    await asyncio.sleep(config.image_gen_poll_interval)
            except Exception as exc:
                print(f"[图片生成] 轮询错误: {exc}")
                await asyncio.sleep(config.image_gen_poll_interval)
        return False, "图片生成超时", {}

    async def _poll_image_generation(
        self,
        session: aiohttp.ClientSession,
        base_url: str,
        headers: dict,
        task_id: str,
    ) -> tuple[bool, str]:
        success, value, _result = await self._poll_image_generation_with_result(
            session,
            base_url,
            headers,
            task_id,
        )
        return success, value


__all__ = ["ImageGenerationApiMixin"]
