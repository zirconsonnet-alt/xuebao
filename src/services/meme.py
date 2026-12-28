import asyncio
import hashlib
import random
import re
import time
import traceback
from typing import Any, Dict, List, Optional

import aiohttp
import nonebot
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message

from src.support.core import GenerateMemeInput, ListMemesInput, Services, ai_tool
from src.support.group import Group
from src.services._ai.message_utils import build_message_record
from src.services._meme_library import (
    ImageSourceError,
    MemeItem,
    MemeLibraryStore,
    VISION_INDEX_PROMPT,
    merge_tags,
    parse_library_args,
    parse_target_id,
    parse_vision_metadata,
    read_image_source,
    validate_image_bytes,
)

from .base import BaseService, check_enabled, config_property, service_action

try:
    from nonebot.utils import run_sync
    from nonebot_plugin_alconna import UniMessage
    from meme_generator import (
        DeserializeError,
        ImageAssetMissing,
        ImageDecodeError,
        ImageEncodeError,
        ImageNumberMismatch,
        MemeFeedback,
        TextNumberMismatch,
        TextOverLength,
    )
    from meme_generator import Image as MemeImage
    from src.vendors.nonebot_plugin_memes.manager import meme_manager

    _MEME_AVAILABLE = True
except Exception:
    _MEME_AVAILABLE = False

if not _MEME_AVAILABLE:
    raise ImportError("meme 依赖不可用")

class MemeService(BaseService):
    service_type = Services.Meme
    default_config = {"enabled": False}
    enabled = config_property("enabled")

    def __init__(self, group: Group):
        super().__init__(group)

    @property
    def library(self) -> MemeLibraryStore:
        library = getattr(self, "_library", None)
        if library is None:
            library = MemeLibraryStore(
                self.group.group_path,
                self.group.group_id,
            )
            self._library = library
        return library

    @staticmethod
    def _format_file_size(size: int) -> str:
        value = float(max(0, int(size)))
        for unit in ("B", "KB", "MB", "GB"):
            if value < 1024 or unit == "GB":
                return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
            value /= 1024
        return f"{value:.1f} GB"

    @staticmethod
    def _format_library_item(item: MemeItem, score: float | None = None) -> str:
        lines = [f"#{item.id} [{item.category}] {item.caption or '暂无描述'}"]
        if item.tags:
            lines.append("标签：" + "、".join(item.tags))
        if score is not None:
            lines.append(f"匹配度：{score:.0f}")
        return "\n".join(lines)

    async def _event_image_source(
        self,
        event: GroupMessageEvent,
        arg: Message | None,
        bot: Bot | None,
    ) -> str:
        for payload in (arg, event.get_message()):
            record = build_message_record(payload)
            image_urls = record.get("image_urls") or []
            if image_urls:
                return str(image_urls[0])

        reply_id = 0
        for segment in event.get_message():
            if segment.type != "reply":
                continue
            try:
                reply_id = int(segment.data.get("id") or 0)
            except (TypeError, ValueError):
                reply_id = 0
            if reply_id > 0:
                break
        if reply_id <= 0 or bot is None:
            return ""
        try:
            payload = await bot.get_msg(message_id=reply_id)
        except Exception:
            return ""
        record = build_message_record(payload)
        image_urls = record.get("image_urls") or []
        return str(image_urls[0]) if image_urls else ""

    async def _describe_library_item(self, item: MemeItem) -> tuple[str, list[str]]:
        try:
            from src.services.registry import service_manager

            vision = await service_manager.get_service(
                self.group.group_id,
                Services.Vision,
            )
            raw = await asyncio.wait_for(
                vision._describe_image_api(
                    str(self.library.path_for(item)),
                    VISION_INDEX_PROMPT,
                ),
                timeout=45,
            )
        except Exception as exc:
            print(f"[表情库] 视觉标注失败 #{item.id}: {exc}")
            return "", []
        return parse_vision_metadata(raw)

    async def _save_library_image(
        self,
        *,
        event: GroupMessageEvent,
        arg: Message | None,
        bot: Bot | None,
    ) -> tuple[MemeItem, bool, bool]:
        category, tags = parse_library_args(
            (arg.extract_plain_text() if arg is not None else "")
        )
        source = await self._event_image_source(event, arg, bot)
        if not source:
            raise ImageSourceError(
                "请回复一张图片，或在指令后附带图片。"
                "用法：/表情库添加 开心 好笑"
            )
        image_bytes = await read_image_source(source, bot=bot)
        media_type, suffix, _width, _height = validate_image_bytes(image_bytes)
        item, created = self.library.add_image(
            image_bytes,
            suffix=suffix,
            media_type=media_type,
            category=category,
            tags=tags,
            source_user_id=event.user_id,
        )
        if not created:
            return item, False, False

        caption, vision_tags = await self._describe_library_item(item)
        merged_tags = merge_tags(item.tags, vision_tags)
        if caption or merged_tags != list(item.tags):
            item = self.library.update_metadata(
                item.id,
                caption=caption,
                tags=merged_tags,
            )
        return item, True, bool(caption or vision_tags)

    async def _send_library_item(self, item: MemeItem):
        image_path = self.library.path_for(item)
        if not image_path.is_file():
            raise FileNotFoundError("表情原图不存在")
        image_bytes = image_path.read_bytes()
        receipt = await UniMessage.image(raw=image_bytes).send()
        from src.support.tool_delivery import record_delivery

        record_delivery(receipt, kind="image")
        from src.services._ai.message_bridge import record_group_media_output

        record_group_media_output(
            self.group.group_id,
            text=f"表情库 #{item.id} {item.caption}".strip(),
            image_bytes_list=[image_bytes],
            image_suffix=image_path.suffix or ".png",
            message_result=receipt,
            self_id=getattr(self.group, "self_id", None),
        )
        return receipt

    @ai_tool(
        name="search_memes",
        desc="搜索本群已保存的表情库。传入想表达的情绪、动作或用途，返回最多20个候选编号和描述；发送图片要再调用 send_meme。",
        parameters={
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "要表达的情绪、态度、动作或画面关键词",
                },
                "category": {
                    "type": "string",
                    "description": "可选的分类过滤",
                },
                "limit": {
                    "type": "integer",
                    "description": "候选数量，默认8，最多20",
                    "default": 8,
                },
            },
            "required": ["query"],
        },
        category="memes",
        triggers=["找表情包", "搜表情包", "来张表情"],
    )
    async def search_stored_memes_core(
        self,
        user_id: int,
        group_id: int,
        query: str,
        category: str = "",
        limit: int = 8,
        **kwargs,
    ) -> Dict[str, Any]:
        if not self.enabled:
            return {"success": False, "message": "表情包服务未开启"}
        results = self.library.search(
            str(query or "")[:200],
            category=str(category or "")[:32],
            limit=limit,
        )
        results = [
            (item, score) for item, score in results
            if not self._item_blocked(user_id, item)
        ]
        items = [
            {
                "id": item.id,
                "category": item.category,
                "caption": item.caption,
                "tags": list(item.tags),
                "score": score,
            }
            for item, score in results
        ]
        return {
            "success": True,
            "message": f"找到 {len(items)} 张表情",
            "data": {"items": items},
        }

    def _state_entry(self, scope: str, key: str):
        try:
            return self.get_state_entry(scope, key)
        except Exception:
            return None

    def _set_state_entry(self, scope: str, key: str, value) -> None:
        try:
            self.put_state_entry(scope, key, value)
        except Exception:
            pass

    def _item_blocked(self, user_id: int, item: MemeItem) -> bool:
        if self._state_entry("blocked_digest", item.sha256):
            return True
        return bool(self._state_entry("automation", f"refuse:{int(user_id or 0)}:{item.sha256}"))

    def _record_item_use(self, user_id: int, item: MemeItem, source: str) -> None:
        try:
            self.library.update_usage_context(item.id, {
                "uses": [source],
                "sources": [source],
                "confidence": "medium",
                "last_used_at": time.time(),
            })
        except Exception:
            pass

    async def request_save_image(self, *, event, sources, tags: str = "", bot=None) -> Dict[str, Any]:
        if not self.enabled:
            return {"success": False, "message": "表情包服务未开启"}
        try:
            member = await self.group.get_group_member_info(event.user_id)
        except Exception:
            member = {}
        if member.get("role") not in {"owner", "admin"}:
            return {"success": False, "message": "只有群主或管理员可以收藏本群共享表情。"}
        raw = None
        media_type = suffix = None
        last_error = ""
        for source in sources or []:
            try:
                raw = await read_image_source(str(source), bot=bot)
                media_type, suffix, _width, _height = validate_image_bytes(raw)
                break
            except Exception as exc:
                last_error = str(exc)
                raw = None
        if raw is None:
            return {"success": False, "message": last_error or "没找到要收藏的图片，请重新发送或引用原图。"}
        digest = hashlib.sha256(raw).hexdigest()
        existing = self.library.get_by_digest(digest)
        if existing is not None:
            self._record_item_use(event.user_id, existing, "成员收藏表情")
            return {"success": True, "message": f"这张表情已在本群表情库 #{existing.id}，无需重复收藏。", "data": {"id": existing.id}}
        category, tag_list = parse_library_args(tags)
        preview_lines = [f"群 {getattr(self.group, 'group_id', '')} · 操作者 {event.user_id}",
                         "把这张图片加入本群共享表情库（仅本群可见，成员可搜索和发送）。"]
        if category != "未分类" or tag_list:
            preview_lines.append("分类/标签：" + " · ".join([category, *tag_list]))
        from src.support.authorization import offer

        async def execute():
            if not self.enabled:
                return {"message": "本群表情库服务已关闭，未收藏。"}
            try:
                info = await self.group.get_group_member_info(event.user_id)
            except Exception:
                info = {}
            if info.get("role") not in {"owner", "admin"}:
                return {"message": "权限已变化，未收藏。"}
            current = self.library.get_by_digest(digest)
            if current is not None:
                self._record_item_use(event.user_id, current, "成员收藏表情")
                return {"message": f"这张表情已在本群表情库 #{current.id}，无需重复收藏。"}
            item, created = self.library.add_image(
                raw,
                suffix=suffix,
                media_type=media_type,
                category=category,
                caption="",
                tags=tag_list,
                source_user_id=event.user_id,
            )
            if created:
                try:
                    self.library.update_usage_context(item.id, {
                        "uses": ["成员明确要求收藏"],
                        "sources": ["本群成员明确收藏"],
                        "confidence": "medium",
                    })
                except Exception:
                    pass
            self._record_item_use(event.user_id, item, "成员收藏表情")
            if not created:
                return {"message": f"这张表情已在本群表情库 #{item.id}，无需重复收藏。"}
            return {"message": f"已收藏到本群表情库 #{item.id}。之后可以说出编号，或让我搜索表情库后发送。"}

        return await offer(self.group, event, "收藏表情", "\n".join(preview_lines), execute)

    @ai_tool(
        name="save_meme",
        desc=(
            "把用户当前发送、引用或指定历史消息里的图片/表情包收藏保存到本群表情库。"
            "用户说收藏/保存这个表情包、保存这张图时调用；若要收藏历史消息里的图，先从 "
            "find_messages 或 retrieval_manifest.recent_media 取得 message_id 并作为 target_message_id 传入，不需要图片链接。"
            "当前消息或引用消息可留空 target_message_id。收藏前会发出确认。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "tags": {"type": "string", "description": "可选分类或标签，例如 无语 猫猫；不确定时留空"},
                "target_message_id": {
                    "type": "integer",
                    "description": "可选；历史图片所在消息ID（不是当前提问消息ID），从 find_messages 或 retrieval_manifest.recent_media 句柄获取；当前消息或引用消息可留空",
                },
            },
            "required": [],
        },
        category="memes",
        triggers=["收藏这个", "收藏这张", "收藏表情", "保存这个", "保存这张", "保存表情", "存表情", "收藏图片", "保存图片"],
        require_admin=True,
    )
    async def save_meme_core(
        self,
        user_id: int,
        group_id: int,
        tags: str = "",
        target_message_id: int = 0,
        _tool_context: Dict[str, Any] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        if not self.enabled:
            return {"success": False, "message": "表情包服务未开启"}
        context = _tool_context or {}
        event = context.get("event")
        if event is None:
            return {"success": False, "message": "缺少原消息，无法收藏图片。"}
        sources: List[str] = []

        def add_source(url):
            value = str(url or "").strip()
            if value and value not in sources:
                sources.append(value)

        if target_message_id:
            from ._ai.context_retrieval import resolve_message_media_urls
            urls, error = await resolve_message_media_urls(
                context.get("bot"), event, int(target_message_id), media_type="image",
            )
            if not urls:
                return {"success": False, "message": error or "没能读取该消息的图片，请确认消息ID或重新发送原图。"}
            for url in urls:
                add_source(url)
        if not sources:
            registry = context.get("image_registry") or {}
            cfg = context.get("service_config") or {}
            for key in cfg.get("_reference_image_ids") or []:
                add_source(registry.get(key))
            reference_ids = set(cfg.get("_reference_target_ids") or [])
            for row in cfg.get("_conversation_records") or []:
                if row.get("message_id") in reference_ids:
                    for url in row.get("images") or []:
                        add_source(url)
            if hasattr(event, "get_message"):
                for url in build_message_record(event.get_message()).get("image_urls", []):
                    add_source(url)
            reply = getattr(event, "reply", None)
            if reply is not None and getattr(reply, "message", None) is not None:
                try:
                    from ._ai.message_references import _as_message
                    for url in build_message_record(_as_message(reply.message)).get("image_urls", []):
                        add_source(url)
                except Exception:
                    pass
            if not sources:
                for url in registry.values():
                    add_source(url)
        if not sources:
            return {"success": False, "message": "没有找到要收藏的图片，请重新发送、引用原图或提供消息ID。"}
        try:
            return await self.request_save_image(event=event, sources=sources, tags=str(tags or ""), bot=context.get("bot"))
        except Exception as exc:
            return {"success": False, "message": f"收藏表情失败：{type(exc).__name__}"}

    @ai_tool(
        name="send_meme",
        desc="从本群表情库按编号发送一张表情图片。target 必须是 search_memes 返回的编号，或最近收藏回执中明确给出的编号；没有编号时先搜索或从回执确认，不能猜测。",
        parameters={
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "description": "search_memes 返回或最近收藏回执中的表情编号，例如 12",
                },
            },
            "required": ["target"],
        },
        category="memes",
        triggers=["发表情包", "发这张表情", "发出来", "再发一下", "刚才那个表情", "刚才的表情包"],
    )
    async def send_meme_core(
        self,
        user_id: int,
        group_id: int,
        target: str = "",
        **kwargs,
    ) -> Dict[str, Any]:
        if not self.enabled:
            return {"success": False, "message": "表情包服务未开启"}
        matched = re.search(r"\d+", str(target or ""))
        if not matched:
            return {"success": False, "message": "请先通过 search_memes 查出要发送的表情编号，或从最近收藏回执中确认编号。"}
        item_id = int(matched.group(0))
        item = self.library.get(item_id)
        if item is None:
            return {"success": False, "message": f"本群表情库没有 #{item_id}"}
        if self._state_entry("blocked_digest", item.sha256):
            return {"success": False, "message": f"表情 #{item.id} 已在本群禁用"}
        if self._state_entry("automation", f"refuse:{int(user_id or 0)}:{item.sha256}"):
            return {"success": False, "message": f"你已拒绝自动接收表情 #{item.id}"}
        try:
            await self._send_library_item(item)
        except Exception as exc:
            return {"success": False, "message": f"发送表情失败：{exc}"}
        self._record_item_use(user_id, item, "成员明确索取")
        return {
            "success": True,
            "message": f"已发送本群表情 #{item.id}",
            "data": {
                "id": item.id,
                "category": item.category,
                "caption": item.caption,
            },
        }

    @ai_tool(
        name="generate_meme",
        desc="生成表情包。根据关键词生成对应的表情包图片。可以使用群成员头像或指定文字。",
        parameters={"type": "object", "properties": {"keyword": {"type": "string", "description": "表情包关键词，如「摸」「揉」「拍」「亲」「打拳」「吃」等"}, "texts": {"type": "array", "items": {"type": "string"}, "description": "表情包文字内容列表，部分表情包需要文字"}, "user_ids": {"type": "array", "items": {"type": "integer"}, "description": "要使用头像的用户QQ号列表，不填则使用发送者头像"}}, "required": ["keyword"]},
        category="memes",
        triggers=["表情包", "做表情", "生成表情"],
        input_model=GenerateMemeInput,
    )
    async def generate_meme_core(self, user_id: int, group_id: int, keyword: str = "", texts: List[str] = None, user_ids: List[int] = None, **kwargs) -> Dict[str, Any]:
        texts = texts or []
        user_ids = user_ids or []
        if not keyword:
            return {"success": False, "message": "请提供表情包关键词"}

        memes = meme_manager.find(keyword.lower())
        if not memes:
            memes = meme_manager.search(keyword)
            if not memes:
                available = [meme.info.keywords[0] for meme in meme_manager.get_memes()[:20]]
                return {"success": False, "message": f"未找到关键词「{keyword}」对应的表情包。部分可用关键词：{', '.join(available)}"}

        meme = memes[0]
        params = meme.info.params
        if not user_ids:
            user_ids = [user_id]

        meme_images: list[MemeImage] = []
        bot = nonebot.get_bot()
        for uid in user_ids[:params.max_images]:
            try:
                user_info = await bot.get_stranger_info(user_id=uid)
                avatar_url = f"https://q1.qlogo.cn/g?b=qq&nk={uid}&s=640"
                async with aiohttp.ClientSession() as session:
                    async with session.get(avatar_url) as response:
                        if response.status == 200:
                            image_bytes = await response.read()
                            name = user_info.get("nickname", str(uid))
                            meme_images.append(MemeImage(name, image_bytes))
            except Exception as exc:
                print(f"[表情包] 获取用户 {uid} 头像失败: {exc}")

        if len(meme_images) < params.min_images:
            return {"success": False, "message": f"表情包「{keyword}」需要 {params.min_images} 张图片，但只获取到 {len(meme_images)} 张"}

        if len(texts) < params.min_texts:
            texts.extend(params.default_texts[len(texts):])
        texts = texts[:params.max_texts]

        try:
            result = await run_sync(meme.generate)(meme_images, texts, {})
            if isinstance(result, bytes):
                receipt = await UniMessage.image(raw=result).send()
                from src.services._ai.message_bridge import record_group_media_output

                record_group_media_output(
                    group_id,
                    text=f"已生成表情包：{meme.info.keywords[0] if meme.info.keywords else meme.key}",
                    image_bytes_list=[result],
                    message_result=receipt,
                    self_id=getattr(self, "self_id", None) or getattr(getattr(self, "group", None), "self_id", None),
                )
                return {"success": True, "message": f"已生成表情包「{meme.info.keywords[0]}」", "data": {"meme_key": meme.key, "keyword": keyword}}
            error_msg = self._handle_meme_error(result)
            return {"success": False, "message": error_msg or "表情包生成失败"}
        except Exception as exc:
            return {"success": False, "message": f"表情包生成出错: {exc}"}

    @ai_tool(
        name="list_memes",
        desc="列出可用的表情包关键词。当用户询问有哪些表情包可用时调用。",
        parameters={"type": "object", "properties": {"search": {"type": "string", "description": "可选的搜索关键词，用于过滤表情包"}, "limit": {"type": "integer", "description": "返回数量限制，默认20"}}, "required": []},
        category="memes",
        triggers=["表情包列表", "有哪些表情包"],
        input_model=ListMemesInput,
    )
    async def list_memes_core(self, user_id: int, group_id: int, search: str = "", limit: int = 20, **kwargs) -> Dict[str, Any]:
        try:
            memes = meme_manager.search(search, include_tags=True) if search else meme_manager.get_memes()
            memes = memes[:limit]
            meme_list = []
            for meme in memes:
                info = meme.info
                params = info.params
                meme_list.append(
                    {
                        "关键词": info.keywords[0] if info.keywords else meme.key,
                        "别名": info.keywords[1:3] if len(info.keywords) > 1 else [],
                        "需要图片": f"{params.min_images}-{params.max_images}" if params.min_images != params.max_images else str(params.min_images),
                        "需要文字": f"{params.min_texts}-{params.max_texts}" if params.min_texts != params.max_texts else str(params.min_texts),
                    }
                )
            return {"success": True, "message": f"找到 {len(meme_list)} 个表情包", "data": {"memes": meme_list, "total": len(meme_manager.get_memes())}}
        except Exception as exc:
            return {"success": False, "message": f"获取表情包列表出错: {exc}"}

    def _handle_meme_error(self, result) -> Optional[str]:
        if isinstance(result, ImageDecodeError):
            return f"图片解码出错：{result.error}"
        if isinstance(result, ImageEncodeError):
            return f"图片编码出错：{result.error}"
        if isinstance(result, ImageAssetMissing):
            return f"缺少表情包资源文件：{result.path}，请检查 meme_generator 资源是否完整"
        if isinstance(result, DeserializeError):
            return f"表情选项解析出错：{result.error}"
        if isinstance(result, ImageNumberMismatch):
            num = f"{result.min} ~ {result.max}" if result.min != result.max else str(result.min)
            return f"图片数量不符，应为 {num}，实际传入 {result.actual}"
        if isinstance(result, TextNumberMismatch):
            num = f"{result.min} ~ {result.max}" if result.min != result.max else str(result.min)
            return f"文字数量不符，应为 {num}，实际传入 {result.actual}"
        if isinstance(result, TextOverLength):
            text_repr = result.text if len(result.text) <= 10 else (result.text[:10] + "...")
            return f"文字过长：{text_repr}"
        if isinstance(result, MemeFeedback):
            return result.feedback
        return None

    @service_action(cmd="表情包列表", desc="查看可用的表情包")
    @check_enabled
    async def list_memes(self, event: GroupMessageEvent):
        memes = meme_manager.get_memes()
        meme_keywords = []
        for meme in memes[:50]:
            if meme.info.keywords:
                meme_keywords.append(meme.info.keywords[0])
        msg = f"可用表情包（共{len(memes)}个，显示前50个）：\n" + "、".join(meme_keywords)
        msg += "\n\n使用方式：表情包 <关键词> [图片/@某人] [文字]"
        await self.group.send_msg(msg)

    @service_action(cmd="表情包搜索", need_arg=True, desc="搜索表情包")
    @check_enabled
    async def search_memes(self, event: GroupMessageEvent, arg: Message):
        keyword = arg.extract_plain_text().strip()
        if not keyword:
            await self.group.send_msg("请输入搜索关键词")
            return
        memes = meme_manager.search(keyword, include_tags=True)
        if not memes:
            await self.group.send_msg(f"未找到与「{keyword}」相关的表情包")
            return
        meme_list = []
        for meme in memes[:20]:
            keywords = "、".join(meme.info.keywords[:3]) if meme.info.keywords else meme.key
            meme_list.append(f"  {keywords}")
        await self.group.send_msg(f"搜索「{keyword}」的结果（共{len(memes)}个）：\n" + "\n".join(meme_list))

    @service_action(cmd="表情包详情", need_arg=True, desc="查看表情包详情")
    @check_enabled
    async def meme_info(self, event: GroupMessageEvent, arg: Message):
        keyword = arg.extract_plain_text().strip()
        if not keyword:
            await self.group.send_msg("请输入表情包关键词")
            return
        memes = meme_manager.find(keyword.lower()) or meme_manager.search(keyword)
        if not memes:
            await self.group.send_msg(f"未找到表情包「{keyword}」")
            return
        meme = memes[0]
        info = meme.info
        params = info.params
        msg = f"表情包：{meme.key}\n关键词：{', '.join(info.keywords)}\n需要图片：{params.min_images} ~ {params.max_images}\n需要文字：{params.min_texts} ~ {params.max_texts}\n"
        if params.default_texts:
            msg += f"默认文字：{', '.join(params.default_texts)}\n"
        if info.shortcuts:
            shortcuts = [shortcut.humanized or shortcut.pattern for shortcut in info.shortcuts[:5]]
            msg += f"快捷方式：{', '.join(shortcuts)}"
        await self.group.send_msg(msg)

    @service_action(
        cmd="表情库",
        desc="查看本群表情库统计",
    )
    @check_enabled
    async def meme_library(self, event: GroupMessageEvent):
        stats = self.library.stats()
        categories = self.library.categories()
        lines = [
            "📚 本群表情库",
            f"共 {stats['items']} 张，占用 {self._format_file_size(stats['bytes'])}",
        ]
        if categories:
            lines.append(
                "分类："
                + "；".join(f"{name} {count}" for name, count in categories[:12])
            )
        lines.extend(
            [
                "",
                "添加：回复图片后发送 /表情库添加 分类 标签",
                "搜索：/表情库搜索 关键词",
                "发送：/表情库发送 编号",
            ]
        )
        await self.group.send_msg("\n".join(lines))

    @service_action(
        cmd="表情库搜索",
        need_arg=True,
        desc="搜索本群表情库",
    )
    @check_enabled
    async def search_stored_memes(self, event: GroupMessageEvent, arg: Message):
        query = arg.extract_plain_text().strip()
        if not query:
            await self.group.send_msg("请输入要搜索的情绪、动作或用途")
            return
        results = self.library.search(query, limit=8)
        if not results:
            await self.group.send_msg(f"本群表情库没有找到「{query}」")
            return
        lines = [f"🔎 表情库搜索：{query}"]
        lines.extend(
            self._format_library_item(item, score)
            for item, score in results
        )
        lines.append("\n发送：/表情库发送 编号")
        await self.group.send_msg("\n\n".join(lines))

    @service_action(
        cmd="表情库添加",
        need_arg=True,
        desc="添加一张图片或表情包到本群表情库（收藏/保存当前、引用或刚刚发送的表情），格式：分类 标签",
        require_admin=True,
        record_ai_context=True,
        ai_context_label="添加表情库图片",
        ai_context_include_arg=True,
    )
    @check_enabled
    async def add_stored_meme(
        self,
        event: GroupMessageEvent,
        arg: Message,
        bot: Bot,
    ):
        await self.group.send_msg("正在识别并加入本群表情库…")
        try:
            item, created, labeled = await self._save_library_image(
                event=event,
                arg=arg,
                bot=bot,
            )
        except ImageSourceError as exc:
            await self.group.send_msg(f"❌ {exc}")
            return
        if not created:
            self._record_item_use(event.user_id, item, "管理员表情库添加")
            await self.group.send_msg(
                f"这张图已在本群表情库 #{item.id}，无需重复添加。"
            )
            return
        self._record_item_use(event.user_id, item, "管理员表情库添加")
        lines = [
            f"✅ 已加入本群表情库 #{item.id}",
            self._format_library_item(item),
        ]
        if not labeled:
            lines.append("视觉标注暂不可用，之后可删除重加或手动按分类搜索。")
        await self.group.send_msg("\n".join(lines))

    @service_action(
        cmd="表情库删除",
        need_arg=True,
        desc="按编号删除本群表情库图片",
        require_admin=True,
        record_ai_context=True,
        ai_context_label="删除表情库图片",
        ai_context_include_arg=True,
    )
    @check_enabled
    async def delete_stored_meme(self, event: GroupMessageEvent, arg: Message):
        try:
            item_id = parse_target_id(arg.extract_plain_text())
        except ValueError as exc:
            await self.group.send_msg(f"❌ {exc}")
            return
        item = self.library.get(item_id)
        if not item or not self.library.delete(item_id):
            await self.group.send_msg(f"本群表情库没有 #{item_id}")
            return
        self.put_state_entry('blocked_digest', item.sha256, True)
        await self.group.send_msg(f"✅ 已从本群表情库删除 #{item_id}")

    @service_action(
        cmd="表情库发送",
        need_arg=True,
        desc="按编号发送本群表情库图片",
    )
    @check_enabled
    async def send_stored_meme(self, event: GroupMessageEvent, arg: Message):
        try:
            item_id = parse_target_id(arg.extract_plain_text())
        except ValueError as exc:
            await self.group.send_msg(f"❌ {exc}")
            return
        item = self.library.get(item_id)
        if item is None:
            await self.group.send_msg(f"本群表情库没有 #{item_id}")
            return
        if self._state_entry("blocked_digest", item.sha256):
            await self.group.send_msg(f"表情 #{item.id} 已在本群禁用")
            return
        if self._state_entry("automation", f"refuse:{int(event.user_id or 0)}:{item.sha256}"):
            await self.group.send_msg(f"你已拒绝自动接收表情 #{item.id}")
            return
        try:
            receipt = await self._send_library_item(item)
        except Exception as exc:
            await self.group.send_msg(f"发送表情失败：{exc}")
            return
        self._record_item_use(event.user_id, item, "成员按编号索取")
        return {
            "success": True,
            "delivered": True,
            "message": f"已发送本群表情 #{item.id}",
        }

    @service_action(
        cmd="表情包",
        need_arg=True,
        desc="生成表情包",
        record_ai_context=True,
        ai_context_label="生成表情包",
        ai_context_include_arg=True,
    )
    @check_enabled
    async def generate_meme(self, event: GroupMessageEvent, arg: Message):
        keyword = ""
        texts = []
        user_ids = []
        for seg in arg:
            if seg.type == "text":
                text = seg.data.get("text", "").strip()
                if text:
                    parts = text.split()
                    if not keyword and parts:
                        keyword = parts[0]
                        texts.extend(parts[1:])
                    else:
                        texts.extend(parts)
            elif seg.type == "at":
                qq = seg.data.get("qq")
                if qq:
                    user_ids.append(int(qq))
        if not keyword:
            await self.group.send_msg("请输入表情包关键词")
            return
        result = await self.generate_meme_core(
            user_id=event.user_id,
            group_id=event.group_id,
            keyword=keyword,
            texts=texts,
            user_ids=user_ids if user_ids else None,
        )
        if not result.get("success"):
            await self.group.send_msg(result.get("message", "表情包生成失败"))

    @service_action(
        cmd="随机表情包",
        desc="随机生成一个表情包",
        record_ai_context=True,
        ai_context_label="随机生成一个表情包",
    )
    @check_enabled
    async def random_meme(self, event: GroupMessageEvent):
        try:
            user_info = await nonebot.get_bot().get_stranger_info(user_id=event.user_id)
            avatar_url = f"https://q1.qlogo.cn/g?b=qq&nk={event.user_id}&s=640"
            async with aiohttp.ClientSession() as session:
                async with session.get(avatar_url) as response:
                    if response.status != 200:
                        await self.group.send_msg("获取头像失败")
                        return
                    image_bytes = await response.read()
                    name = user_info.get("nickname", str(event.user_id))
                    meme_images = [MemeImage(name, image_bytes)]
        except Exception as exc:
            await self.group.send_msg(f"获取头像失败: {exc}")
            return

        available_memes = [
            meme
            for meme in meme_manager.get_memes()
            if meme.info.params.min_images <= 1 <= meme.info.params.max_images and meme.info.params.min_texts == 0
        ]
        if not available_memes:
            await self.group.send_msg("没有符合条件的表情包")
            return

        meme = random.choice(available_memes)
        try:
            result = await run_sync(meme.generate)(meme_images, [], {})
            if isinstance(result, bytes):
                keyword = meme.info.keywords[0] if meme.info.keywords else meme.key
                message = UniMessage.text(f"随机表情包：{keyword}\n")
                message += UniMessage.image(raw=result)
                receipt = await message.send()
                from src.services._ai.message_bridge import record_group_media_output

                record_group_media_output(
                    event.group_id,
                    text=f"随机表情包：{keyword}",
                    image_bytes_list=[result],
                    message_result=receipt,
                    self_id=event.self_id,
                )
                return
            error_msg = self._handle_meme_error(result)
            if error_msg:
                await self.group.send_msg(error_msg)
        except Exception as exc:
            print(f"[随机表情包] 生成失败: {traceback.format_exc()}")
            await self.group.send_msg(f"表情包生成失败: {exc}")

__all__ = ["MemeService"]
