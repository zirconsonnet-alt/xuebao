"""视觉工具方法。"""

import asyncio
import time
from typing import Any, Awaitable, Callable, Dict

import aiohttp
from nonebot_plugin_alconna import UniMessage

from src.support.core import (
    DescribeImageInput,
    DescribeUserAvatarInput,
    DescribeVideoInput,
    GenerateImageInput,
    ai_tool,
)
from src.support.group import Group
from src.support.points import IMAGE_GENERATION_POINTS_COST

from .api import VisionApiMixin
from .runtime_stats import estimate_call


class VisionToolMixin(VisionApiMixin):
    @staticmethod
    def _media_request_context(
        *,
        group_id: int,
        user_id: int,
        kwargs: Dict[str, Any],
    ) -> Dict[str, Any]:
        context = kwargs.get("_tool_context") or {}
        event = context.get("event")
        return {
            "self_id": kwargs.get("self_id") or context.get("self_id") or getattr(event, "self_id", 0),
            "group_id": group_id or context.get("group_id") or getattr(event, "group_id", 0),
            "user_id": user_id or context.get("user_id") or getattr(event, "user_id", 0),
            "message_id": kwargs.get("message_id") or context.get("message_id") or getattr(event, "message_id", 0),
            "message": kwargs.get("message") or context.get("message") or "",
            "service_config": context.get("service_config") or {},
            "_task_id": context.get("_task_id") or "",
            "event": event,
        }

    async def _send_media_analysis_feedback(self, ai_assistant: Any, media_type: str):
        if not ai_assistant or not hasattr(ai_assistant, "send_text"):
            return

        try:
            await ai_assistant.send_text("这段视频还需要一点时间，我会看完再回复。")
        except Exception:
            pass

    async def _describe_media_with_pending_task(
        self,
        *,
        ai_assistant: Any,
        media_type: str,
        media_id: str,
        media_url: str,
        prompt: str,
        describe_func: Callable[[str, str | None], Awaitable[str]],
        request_context: Dict[str, Any] | None = None,
    ) -> str:
        required_methods = (
            "build_media_description_key",
            "get_pending_media_description_task",
            "set_pending_media_description_task",
            "clear_pending_media_description_task",
        )
        normalized_prompt = (prompt or "").strip()
        prompt_value = normalized_prompt or None

        async def _describe():
            result = await describe_func(media_url, prompt_value)
            if not result or str(result).startswith(("❌", "识别失败", "分析失败", "视频分析失败", "图片分析失败",
                                                     "视频识别失败", "图片识别失败", "未找到可在线", "无法识别")):
                raise ValueError("本次媒体识别未取得可核实的内容。")
            return result

        if not ai_assistant or not all(hasattr(ai_assistant, method) for method in required_methods):
            return await _describe()

        task_key = ai_assistant.build_media_description_key(media_type, media_url, normalized_prompt)
        if hasattr(ai_assistant, "get_completed_media_description"):
            cached_result = ai_assistant.get_completed_media_description(task_key)
            if cached_result:
                return cached_result

        pending_task = ai_assistant.get_pending_media_description_task(task_key)
        if pending_task:
            return await pending_task

        if (
            hasattr(ai_assistant, "media_description_submission_blocked")
            and ai_assistant.media_description_submission_blocked(
                task_key,
                request_context=request_context,
            )
        ):
            raise RuntimeError("上次媒体识别已中断，尚未取得结果；不会重复提交同一请求。")

        async def _runner():
            try:
                result = await _describe()
            except Exception as exc:
                marker = getattr(ai_assistant, "mark_media_description_failed", None)
                if callable(marker):
                    marker(task_key, exc)
                raise
            if hasattr(ai_assistant, "set_completed_media_description"):
                try:
                    ai_assistant.set_completed_media_description(
                        task_key,
                        result,
                        media_type=media_type,
                        media_id=media_id,
                        prompt=normalized_prompt,
                        request_context=request_context,
                    )
                except TypeError as exc:
                    if "request_context" not in str(exc):
                        raise
                    ai_assistant.set_completed_media_description(
                        task_key,
                        result,
                        media_type=media_type,
                        media_id=media_id,
                        prompt=normalized_prompt,
                    )
            return result

        task = asyncio.create_task(_runner(), name=f"vision_{media_type}_{media_id or 'media'}")
        try:
            ai_assistant.set_pending_media_description_task(
                task_key,
                task,
                media_type=media_type,
                media_id=media_id,
                prompt=normalized_prompt,
                request_context=request_context,
            )
        except TypeError as exc:
            if "request_context" not in str(exc):
                raise
            ai_assistant.set_pending_media_description_task(
                task_key,
                task,
                media_type=media_type,
                media_id=media_id,
                prompt=normalized_prompt,
            )
        try:
            if media_type == "video":
                done, _ = await asyncio.wait({task}, timeout=15)
                if not done:
                    await self._send_media_analysis_feedback(ai_assistant, media_type)
            return await task
        finally:
            ai_assistant.clear_pending_media_description_task(task_key)

    @ai_tool(
        name="describe_user_avatar",
        desc="获取并描述指定用户的QQ头像。当用户请求查看、描述某人的头像时使用此工具。",
        parameters={
            "type": "object",
            "properties": {
                "user_id": {
                    "type": "integer",
                    "description": "要查看头像的用户QQ号，不填则查看当前说话用户的头像",
                },
                "prompt": {
                    "type": "string",
                    "description": "可选的自定义提示词，用于指定想了解头像的哪些方面，如'描述这个人的表情'",
                },
            },
            "required": [],
        },
        category="vision",
        triggers=["看头像", "查看头像", "描述头像", "头像是什么"],
        input_model=DescribeUserAvatarInput,
    )
    async def describe_avatar_core(
        self,
        user_id: int,
        group_id: int,
        prompt: str = "",
        **kwargs,
    ) -> Dict[str, Any]:
        user_id = kwargs.get("target_user_id") or user_id
        avatar_url = await Group.get_user_img(user_id)
        if not prompt:
            prompt = "请描述这个QQ头像的内容，包括主要元素、风格、颜色等，不超过100字。"
        description = await self._describe_image_api(avatar_url, prompt)
        desc_text = str(description or "").strip()
        if not desc_text or desc_text.startswith(("图片识别失败", "未找到", "❌")):
            return {
                "success": False,
                "message": desc_text or "头像识别失败。",
                "data": {"user_id": user_id, "avatar_url": avatar_url},
            }
        return {
            "success": True,
            "message": desc_text,
            "data": {
                "user_id": user_id,
                "avatar_url": avatar_url,
                "description": desc_text,
            },
        }

    @ai_tool(
        name="describe_image",
        desc="获取群聊中图片的内容描述。当群聊记录或用户消息中包含图片标记（如 [图片:img_001]），且需要了解图片内容时调用此工具。",
        parameters={
            "type": "object",
            "properties": {
                "image_id": {
                    "type": "string",
                    "description": "图片标识符，如 img_001、img_002 等",
                },
                "prompt": {
                    "type": "string",
                    "description": "可选的自定义提示词，用于指定想了解图片的哪些方面",
                },
            },
            "required": ["image_id"],
        },
        category="vision",
        triggers=["查看图片", "看图片", "图片内容"],
        input_model=DescribeImageInput,
    )
    async def describe_image_core(
        self,
        user_id: int,
        group_id: int,
        image_id: str = "",
        prompt: str = "",
        **kwargs,
    ) -> Dict[str, Any]:
        if not image_id:
            return {"success": False, "message": "未提供图片标识符"}

        image_registry = kwargs.get("image_registry", {})
        image_url = kwargs.get("_resolved_image_url") or image_registry.get(image_id)
        if not image_url:
            return {
                "success": False,
                "message": f"未找到图片 {image_id}，可能已过期或不存在",
            }

        description = await self._describe_media_with_pending_task(
            ai_assistant=kwargs.get("ai_assistant"),
            media_type="image",
            media_id=image_id,
            media_url=image_url,
            prompt=prompt,
            describe_func=self._describe_image_api,
            request_context=self._media_request_context(
                group_id=group_id,
                user_id=user_id,
                kwargs=kwargs,
            ),
        )
        desc_text = str(description or "").strip()
        if not desc_text or desc_text.startswith(("图片识别失败", "未找到", "❌")):
            return {"success": False, "message": desc_text or "图片识别失败。"}
        return {
            "success": True,
            "message": desc_text,
            "data": {
                "image_id": image_id,
                "description": desc_text,
            },
        }

    @ai_tool(
        name="describe_video",
        desc="获取群聊中视频的内容描述。当群聊记录或用户消息中包含视频标记（如 [视频:vid_001]），且需要了解视频内容时调用此工具。",
        parameters={
            "type": "object",
            "properties": {
                "video_id": {
                    "type": "string",
                    "description": "视频标识符，如 vid_001、vid_002 等",
                },
                "prompt": {
                    "type": "string",
                    "description": "可选的自定义提示词，用于指定想了解视频的哪些方面",
                },
            },
            "required": ["video_id"],
        },
        category="vision",
        triggers=["查看视频", "看视频", "视频内容"],
        input_model=DescribeVideoInput,
    )
    async def describe_video_core(
        self,
        user_id: int,
        group_id: int,
        video_id: str = "",
        prompt: str = "",
        **kwargs,
    ) -> Dict[str, Any]:
        if not video_id:
            return {"success": False, "message": "未提供视频标识符"}

        video_registry = kwargs.get("video_registry", {})
        video_url = kwargs.get("_resolved_video_url") or video_registry.get(video_id)
        if not video_url:
            return {
                "success": False,
                "message": f"未找到视频 {video_id}，可能已过期或不存在",
            }

        description = await self._describe_media_with_pending_task(
            ai_assistant=kwargs.get("ai_assistant"),
            media_type="video",
            media_id=video_id,
            media_url=video_url,
            prompt=prompt,
            describe_func=self._describe_video_api,
            request_context=self._media_request_context(
                group_id=group_id,
                user_id=user_id,
                kwargs=kwargs,
            ),
        )
        desc_text = str(description or "").strip()
        if not desc_text or desc_text.startswith(("视频识别失败", "未找到", "❌")):
            return {"success": False, "message": desc_text or "视频识别失败。"}
        return {
            "success": True,
            "message": desc_text,
            "data": {
                "video_id": video_id,
                "description": desc_text,
            },
        }

    @ai_tool(
        name="generate_image",
        desc="只有本轮明确要求画图或重画才调用。评价、抱怨、询问原因、讨论改法不代表要求重新生成。忠实保留构图、风格和语气，不擅自强化。",
        parameters={
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "description": "忠实表达用户的画面要求。按上下文理解比喻和网络用语，不擅自增加恐怖元素、死亡情节、人物动作或场景。",
                }
            },
            "required": ["prompt"],
        },
        category="vision",
        triggers=["画图", "生成图片", "画一张", "创作图像", "帮我画"],
        input_model=GenerateImageInput,
        points_cost=IMAGE_GENERATION_POINTS_COST,
        points_reason="vision_generate_image",
        points_insufficient_message=(
            "❌ 积分不足，无法生成图片。\n"
            "当前积分：{current_balance}\n"
            "所需积分：{required_points}\n"
            "提示：可以先发送“签到”获取积分。"
        ),
    )
    async def generate_image_core(self, user_id: int, group_id: int, prompt: str = "", **kwargs) -> Dict[str, Any]:
        if not str(prompt).strip():
            return {'success': False, 'message': '未提供图片描述'}
        context = kwargs.get('_tool_context') or {}
        charge = (context.get('_points_charges') or {}).get('generate_image')
        if charge is None:
            return {'success': False, 'message': '未确认绘画积分扣款，暂时无法接收任务'}
        from .image_jobs import submit_image_job
        return await submit_image_job(
            self.group, user_id=user_id, self_id=kwargs.get('self_id') or self.group.self_id,
            message_id=kwargs.get('message_id', 0), prompt=prompt, charge_key=charge[1],
            request_text=(context.get('service_config') or {}).get('_conversation_user_text') or context.get('message'),
            generate=self._generate_image_api, submission=context.setdefault('_image_submission', {}),
        )

    @ai_tool(
        name="get_image_generation_progress",
        desc="查询本次画图任务的真实状态和大致剩余时间。用户询问“还要多久”或确认进度时调用；不得重新生成或编造百分比。",
        parameters={
            "type": "object",
            "properties": {
                "message_id": {"type": "integer", "description": "最初画图请求的消息ID，可选；不填则查询当前用户最近的画图任务"},
            },
            "required": [],
        },
        category="vision",
        triggers=["还要多久", "画好了吗", "进度", "画到哪"],
    )
    async def get_image_generation_progress_core(
        self,
        user_id: int,
        group_id: int,
        message_id: int = 0,
        **kwargs,
    ) -> Dict[str, Any]:
        from .image_jobs import get_image_job_progress

        context = kwargs.get("_tool_context") or {}
        target_message_id = int(message_id or 0)
        self_id = int(kwargs.get("self_id") or context.get("self_id") or self.group.self_id)
        job = get_image_job_progress(
            self_id=self_id,
            group_id=int(group_id),
            user_id=int(user_id),
            message_id=target_message_id,
        )
        if not job:
            return {
                "success": False,
                "message": "当前没有找到与这条请求对应的画图任务。",
            }
        provider_model = str(job.get("provider_model") or "")
        elapsed = max(0.0, time.time() - float(job.get("started_at") or time.time()))
        estimate = estimate_call(
            provider_model or "unknown",
            "image_generation",
            cold_start=600,
            maximum=1800,
        )
        remaining = None
        if estimate.get("known"):
            remaining = {
                "low": max(0.0, float(estimate["low"]) - elapsed),
                "high": max(0.0, float(estimate["high"]) - elapsed),
            }
        return {
            "success": True,
            "message": "已读取同一画图任务的真实状态，不会重新生成。",
            "data": {
                "job_id": job.get("job_id"),
                "status": job.get("status"),
                "provider_status": job.get("provider_status"),
                "provider_model": provider_model,
                "elapsed_seconds": round(elapsed, 1),
                "remaining_estimate": remaining,
                "samples": estimate.get("samples", 0),
                "estimate_known": bool(estimate.get("known")),
                "deadline": job.get("deadline"),
            },
        }


__all__ = ["VisionToolMixin"]
