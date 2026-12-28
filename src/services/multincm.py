"""
nonebot_plugin_multincm 的 services owner facade。

`src.vendors.nonebot_plugin_multincm` 根包只保留无副作用元信息；
真正的依赖声明、命令加载、缓存清理与登录启动任务统一由本文件显式代管。
"""

import asyncio
import importlib
import os
import json
import re
import shutil
import sys
from typing import Any
from types import ModuleType

import nonebot
from nonebot import get_driver, require
from nonebot.plugin import get_plugin, load_plugin

from src.support.core import Services, ai_tool
from .base import BaseService, config_property, service_action


MULTINCM_VENDOR_PACKAGE = "src.vendors.nonebot_plugin_multincm"
MULTINCM_VENDOR_ALIAS = "nonebot_plugin_multincm"

MULTINCM_DEPENDENCY_PLUGINS: tuple[str, ...] = (
    "nonebot_plugin_alconna",
    "nonebot_plugin_waiter",
    "nonebot_plugin_localstore",
    "nonebot_plugin_htmlrender",
)

MULTINCM_SUPPORT_MODULES: tuple[str, ...] = (
    "config",
    "const",
    "data_source",
    "interaction",
)

_MUSIC_KIND_ALIASES = {
    "auto": "auto",
    "song": "song",
    "歌曲": "song",
    "单曲": "song",
    "album": "album",
    "专辑": "album",
    "playlist": "playlist",
    "歌单": "playlist",
    "radio": "radio",
    "电台": "radio",
    "program": "program",
    "声音": "program",
    "节目": "program",
}
_COLLECTION_KINDS = {"album", "playlist", "radio"}
_COLLECTION_CHILD_KINDS = {"album": "song", "playlist": "song", "radio": "program"}
_SEARCHER_NAMES = {
    "song": "SongSearcher",
    "album": "AlbumSearcher",
    "playlist": "PlaylistSearcher",
    "radio": "RadioSearcher",
    "program": "ProgramSearcher",
}
_NETEASE_MUSIC_LINK = re.compile(r"(?:music\.163\.com|163cn\.tv)", re.IGNORECASE)

_RUNTIME_ACTIVATED = False
_STARTUP_HOOK_REGISTERED = False


class MultiNCMOwnerFacade:
    vendor_package = MULTINCM_VENDOR_PACKAGE
    vendor_alias = MULTINCM_VENDOR_ALIAS
    dependency_plugins = MULTINCM_DEPENDENCY_PLUGINS
    support_modules = MULTINCM_SUPPORT_MODULES

    def load_root_plugin(self):
        plugin = get_plugin(self.vendor_alias) or get_plugin(self.vendor_package)
        if plugin is not None:
            return plugin
        return load_plugin(self.vendor_package)

    def sync_vendor_aliases(self) -> None:
        prefix = f"{self.vendor_package}."
        alias_prefix = f"{self.vendor_alias}."
        for module_name, module in list(sys.modules.items()):
            if module_name == self.vendor_package:
                continue
            if not module_name.startswith(prefix):
                continue
            alias_name = alias_prefix + module_name[len(prefix) :]
            sys.modules.setdefault(alias_name, module)

    def bind_vendor_alias(self) -> ModuleType:
        plugin = self.load_root_plugin()
        if plugin is None:
            vendor_package = importlib.import_module(self.vendor_package)
        else:
            vendor_package = plugin.module
        sys.modules[self.vendor_alias] = vendor_package
        sys.modules[self.vendor_package] = vendor_package
        self.sync_vendor_aliases()
        return vendor_package

    def require_dependencies(self) -> None:
        for plugin_name in self.dependency_plugins:
            require(plugin_name)

    def configure_localstore(self) -> None:
        os.environ.setdefault("LOCALSTORE_USE_CWD", "True")

    def import_vendor_module(self, module_name: str) -> ModuleType:
        module = importlib.import_module(f"{self.vendor_package}.{module_name}")
        self.sync_vendor_aliases()
        return module

    def load_support_modules(self) -> tuple[ModuleType, ...]:
        return tuple(self.import_vendor_module(module_name) for module_name in self.support_modules)

    def clean_song_cache(self) -> None:
        config_module = sys.modules.get(f"{self.vendor_package}.config")
        const_module = sys.modules.get(f"{self.vendor_package}.const")
        if config_module is None or const_module is None:
            return

        config = getattr(config_module, "config", None)
        song_cache_dir = getattr(const_module, "SONG_CACHE_DIR", None)
        if not config or song_cache_dir is None:
            return

        if getattr(config, "clean_cache_on_startup", False) and song_cache_dir.exists():
            shutil.rmtree(song_cache_dir)

    def register_login_startup_hook(self) -> None:
        global _STARTUP_HOOK_REGISTERED
        if _STARTUP_HOOK_REGISTERED:
            return

        data_source_module = sys.modules.get(f"{self.vendor_package}.data_source")
        login = getattr(data_source_module, "login", None) if data_source_module else None
        if login is None:
            return

        driver = get_driver()

        @driver.on_startup
        async def _multincm_login_startup() -> None:
            asyncio.create_task(login())

        _STARTUP_HOOK_REGISTERED = True

    def load_command_entries(self) -> None:
        interaction_module = sys.modules.get(f"{self.vendor_package}.interaction")
        load_commands = getattr(interaction_module, "load_commands", None) if interaction_module else None
        if callable(load_commands):
            load_commands()

    def activate_runtime(self) -> None:
        global _RUNTIME_ACTIVATED
        if _RUNTIME_ACTIVATED:
            return

        self.configure_localstore()
        self.require_dependencies()
        self.load_root_plugin()
        self.bind_vendor_alias()
        self.load_support_modules()
        self.clean_song_cache()
        self.register_login_startup_hook()
        self.load_command_entries()
        _RUNTIME_ACTIVATED = True


MULTINCM_OWNER = MultiNCMOwnerFacade()


def activate_owned_vendor() -> None:
    MULTINCM_OWNER.activate_runtime()


def ensure_multincm_runtime_loaded() -> None:
    activate_owned_vendor()


class MultiNCMService(BaseService):
    service_type = Services.Multincm
    default_config = {"enabled": True}
    enabled = config_property("enabled")

    async def _ensure_runtime(self) -> None:
        # 确保 vendor 运行时已加载
        ensure_multincm_runtime_loaded()

    async def _send_song_card_message(self, info: Any) -> None:
        from nonebot.adapters.onebot.v11 import Message, MessageSegment

        await self.group.send_msg(
            Message(
                MessageSegment(
                    "music",
                    {
                        "type": "custom",
                        "url": info.url,
                        "audio": info.playable_url,
                        "title": info.display_name,
                        "image": info.cover_url,
                        "singer": info.display_artists,
                    },
                )
            )
        )

    async def _send_song_text_fallback(self, info: Any) -> None:
        await self.group.send_msg(
            "\n".join(
                [
                    f"已为你找到歌曲：{info.display_name}",
                    f"歌手：{info.display_artists}",
                    f"页面：{info.url}",
                    f"直链：{info.playable_url}",
                ]
            )
        )

    async def _get_song_and_info(self, song_id: int) -> tuple[Any, Any]:
        from src.vendors.nonebot_plugin_multincm.data_source.song import Song

        song = await Song.from_id(song_id)
        info = await song.get_info()
        return song, info

    async def _resolve_song_from_text(self, text: str) -> Any | None:
        if not text:
            return None

        from src.vendors.nonebot_plugin_multincm.data_source import registered_song
        from src.vendors.nonebot_plugin_multincm.interaction.resolver import resolve_from_plaintext

        resolved = await resolve_from_plaintext(
            text,
            expected_type=tuple(registered_song),
            use_cool_down=False,
        )
        return resolved

    @staticmethod
    def _extract_song_id_from_text(text: str) -> int | None:
        if not text:
            return None

        patterns = (
            r"music\.163\.com/(?:#/)?song\?id=(\d+)",
            r"music\.163\.com/(?:#/)?program(?:/|\?id=)(\d+)",
            r"\bid=(\d+)\b",
        )
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                return int(match.group(1))
        return None

    def _extract_song_id_from_reply_message(self, event: Any) -> int | None:
        reply = getattr(event, "reply", None)
        if not reply or not getattr(reply, "message", None):
            return None

        reply_message = reply.message
        try:
            for segment in reply_message:
                segment_type = getattr(segment, "type", "")
                segment_data = getattr(segment, "data", {}) or {}

                if segment_type == "music":
                    direct_id = segment_data.get("id")
                    if direct_id and str(direct_id).isdigit():
                        return int(direct_id)

                    for key in ("url", "audio"):
                        song_id = self._extract_song_id_from_text(str(segment_data.get(key, "")))
                        if song_id:
                            return song_id

                if segment_type == "json":
                    raw_json = str(segment_data.get("data", "") or "")
                    if raw_json:
                        song_id = self._extract_song_id_from_text(raw_json)
                        if song_id:
                            return song_id
                        try:
                            parsed = json.loads(raw_json)
                        except Exception:
                            parsed = None
                        if isinstance(parsed, dict):
                            raw_dump = json.dumps(parsed, ensure_ascii=False)
                            song_id = self._extract_song_id_from_text(raw_dump)
                            if song_id:
                                return song_id
        except Exception:
            pass

        reply_text = ""
        try:
            reply_text = reply_message.extract_plain_text().strip()
        except Exception:
            reply_text = str(reply_message)
        return self._extract_song_id_from_text(reply_text)

    async def _resolve_song_and_info_from_command(
        self,
        arg_text: str,
        event: Any = None,
    ) -> tuple[Any, Any] | tuple[None, None]:
        reply = getattr(event, "reply", None)
        if reply and getattr(reply, "message", None):
            reply_message = reply.message
            try:
                for segment in reply_message:
                    segment_data = getattr(segment, "data", {}) or {}
                    candidates = []
                    if getattr(segment, "type", "") == "music":
                        candidates.extend(
                            str(segment_data.get(key, "") or "")
                            for key in ("url", "audio", "id")
                        )
                    elif getattr(segment, "type", "") == "json":
                        candidates.append(str(segment_data.get("data", "") or ""))

                    for candidate in candidates:
                        song = await self._resolve_song_from_text(candidate)
                        if song:
                            return song, await song.get_info()
            except Exception:
                pass

            try:
                reply_text = reply_message.extract_plain_text().strip()
            except Exception:
                reply_text = str(reply_message)
            song = await self._resolve_song_from_text(reply_text)
            if song:
                return song, await song.get_info()

        song = await self._resolve_song_from_text(arg_text)
        if song:
            return song, await song.get_info()

        song_id = self._resolve_song_id_from_command(arg_text, event)
        if not song_id:
            return None, None
        return await self._get_song_and_info(song_id)

    def _resolve_song_id_from_command(self, arg_text: str, event: Any = None) -> int | None:
        reply_song_id = self._extract_song_id_from_reply_message(event)
        if reply_song_id:
            return reply_song_id

        text_song_id = self._extract_song_id_from_text(arg_text)
        if text_song_id:
            return text_song_id

        match = re.search(r"\d+", arg_text or "")
        if match:
            return int(match.group())
        return None

    async def _resolve_song_id_from_keyword(self, keyword: str) -> int | None:
        if not keyword:
            return None

        from src.vendors.nonebot_plugin_multincm.data_source.song import Song as SongModel
        from src.vendors.nonebot_plugin_multincm.data_source.song import SongSearcher

        searcher = SongSearcher(keyword)
        page = await searcher.get_page(1)
        if not page:
            return None
        if isinstance(page, SongModel):
            return int(page.id)

        content = getattr(page, "content", None)
        if content is None:
            return None
        if not isinstance(content, list):
            content = list(content)
        for raw_song in content:
            song_id = getattr(raw_song, "id", None)
            if song_id is None:
                continue
            try:
                return int(song_id)
            except (TypeError, ValueError):
                continue
        return None

    @staticmethod
    def _normalize_music_kind(value: Any) -> str | None:
        return _MUSIC_KIND_ALIASES.get(str(value or "song").strip().lower())

    @staticmethod
    def _normalize_item_id(value: Any) -> Any:
        if isinstance(value, str) and value.isdigit():
            return int(value)
        return value

    @staticmethod
    def _list_value(value: Any) -> list:
        if value is None:
            return []
        if isinstance(value, list):
            return value
        if isinstance(value, (tuple, set)):
            return list(value)
        return [value]

    @staticmethod
    def _item_kind(item: Any) -> str | None:
        link_types = tuple(getattr(item, "link_types", ()) or ())
        if "song" in link_types:
            return "song"
        if "program" in link_types or "dj" in link_types:
            return "program"
        if "album" in link_types:
            return "album"
        if "playlist" in link_types:
            return "playlist"
        if "radio" in link_types:
            return "radio"
        return None

    @staticmethod
    def _is_page_result(result: Any) -> bool:
        return hasattr(result, "content") and hasattr(result, "transform_to_list_cards")

    @staticmethod
    def _safe_total(source: Any) -> int | None:
        try:
            value = source.total_count
        except Exception:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _serialize_list_item(self, raw: Any, card: Any, kind: str) -> dict:
        row = {
            "id": self._normalize_item_id(getattr(raw, "id", None)),
            "kind": kind,
            "title": str(getattr(card, "title", "") or ""),
            "alias": str(getattr(card, "alias", "") or ""),
            "extras": self._list_value(getattr(card, "extras", None)),
            "small_extras": self._list_value(getattr(card, "small_extras", None)),
        }
        if kind == "song":
            row["album"] = str(getattr(getattr(raw, "al", None), "name", "") or "")
        return row

    async def _serialize_single(self, item: Any, kind: str) -> dict:
        actual_kind = self._item_kind(item) or kind
        info = await item.get_info()
        if actual_kind in _COLLECTION_KINDS:
            name = str(getattr(info, "name", "") or "")
            return {
                "id": self._normalize_item_id(getattr(item, "id", None)),
                "kind": actual_kind,
                "title": name,
                "name": name,
                "creators": list(getattr(info, "creators", ()) or ()),
                "url": str(getattr(info, "url", "") or ""),
                "cover_url": str(getattr(info, "cover_url", "") or ""),
            }
        return {
            "id": self._normalize_item_id(getattr(item, "id", None)),
            "kind": actual_kind,
            "name": info.display_name,
            "artists": info.display_artists,
            "duration": info.display_duration,
            "url": info.playable_url,
            "page_url": info.url,
            "cover_url": info.cover_url,
        }

    async def _serialize_collection(self, collection: Any, kind: str) -> dict:
        info = await collection.get_info()
        name = str(getattr(info, "name", "") or "")
        return {
            "id": self._normalize_item_id(getattr(collection, "id", None)),
            "kind": kind,
            "title": name,
            "name": name,
            "creators": list(getattr(info, "creators", ()) or ()),
            "url": str(getattr(info, "url", "") or ""),
            "cover_url": str(getattr(info, "cover_url", "") or ""),
        }

    async def _page_window(
        self,
        source: Any,
        *,
        page: int,
        limit: int,
        kind: str,
    ) -> dict:
        from src.vendors.nonebot_plugin_multincm.config import config as ncm_config

        vendor_limit = max(1, int(getattr(ncm_config, "list_limit", 20) or 20))
        offset = (page - 1) * limit
        vendor_page = offset // vendor_limit + 1
        within = offset % vendor_limit
        remaining = limit
        rows = []
        total = self._safe_total(source)

        while remaining > 0:
            result = await source.get_page(vendor_page)
            if result is None:
                if total is None:
                    total = offset + len(rows)
                break
            if not self._is_page_result(result):
                if offset == 0 and not rows:
                    row = await self._serialize_single(result, kind)
                    row["index"] = 1
                    return {
                        "results": [row],
                        "total": 1,
                        "has_more": False,
                        "next_page": None,
                    }
                break

            content = list(getattr(result, "content", ()) or ())
            known_total = self._safe_total(source)
            if known_total is not None:
                total = known_total
            elif total is None:
                total = offset + max(0, len(content) - within)
            if not content:
                break
            transform = getattr(result, "transform_to_list_cards", None)
            cards = list(await transform() or ()) if callable(transform) else []
            chunk = content[within : within + remaining]
            if not chunk:
                break
            for index, raw in enumerate(chunk):
                card_index = within + index
                card = cards[card_index] if card_index < len(cards) else None
                row = self._serialize_list_item(raw, card, kind)
                row["index"] = offset + len(rows) + 1
                rows.append(row)
            remaining -= len(chunk)
            processed_end = (vendor_page - 1) * vendor_limit + len(content)
            within = 0
            vendor_page += 1
            if total is not None and (offset + len(rows) >= total or processed_end >= total):
                break

        effective_total = total if total is not None else offset + len(rows)
        has_more = offset + len(rows) < effective_total
        return {
            "results": rows,
            "total": effective_total,
            "has_more": has_more,
            "next_page": page + 1 if has_more else None,
        }

    def _searcher_for_kind(self, kind: str, keyword: str) -> Any:
        module_name = f"{MULTINCM_VENDOR_PACKAGE}.data_source.{kind}"
        module = importlib.import_module(module_name)
        searcher_name = _SEARCHER_NAMES[kind]
        return getattr(module, searcher_name)(keyword)

    async def _resolve_music_link(self, text: str) -> Any:
        from src.vendors.nonebot_plugin_multincm.interaction.resolver import (
            resolve_from_plaintext,
        )

        return await resolve_from_plaintext(text, use_cool_down=False)

    async def _collection_page(
        self,
        collection: Any,
        kind: str,
        *,
        page: int,
        limit: int,
        query: str,
    ) -> dict:
        child_kind = _COLLECTION_CHILD_KINDS[kind]
        window = await self._page_window(
            collection,
            page=page,
            limit=limit,
            kind=child_kind,
        )
        try:
            collection_info = await self._serialize_collection(collection, kind)
        except Exception:
            collection_info = {
                "id": self._normalize_item_id(getattr(collection, "id", None)),
                "kind": kind,
            }
        return {
            "success": True,
            "data": {
                "kind": kind,
                "child_kind": child_kind,
                "query": query,
                "page": page,
                "limit": limit,
                "total": window["total"],
                "has_more": window["has_more"],
                "next_page": window["next_page"],
                "collection": collection_info,
                "results": window["results"],
            },
        }

    async def _resolved_link_result(
        self,
        item: Any,
        *,
        requested_kind: str,
        query: str,
        page: int,
        limit: int,
    ) -> dict:
        actual_kind = self._item_kind(item)
        if not actual_kind:
            return {"success": False, "message": "无法识别这个音乐链接的条目类型。"}
        if requested_kind not in {"auto", "song"} and requested_kind != actual_kind:
            return {
                "success": False,
                "message": f"链接类型是 {actual_kind}，与请求的 {requested_kind} 不一致。",
            }
        if actual_kind in _COLLECTION_KINDS:
            return await self._collection_page(
                item,
                actual_kind,
                page=page,
                limit=limit,
                query=query,
            )
        row = await self._serialize_single(item, actual_kind)
        row["index"] = 1
        return {
            "success": True,
            "data": {
                "kind": actual_kind,
                "query": query,
                "page": 1,
                "limit": limit,
                "total": 1,
                "has_more": False,
                "next_page": None,
                "results": [row],
            },
        }

    async def _get_playable_and_info(self, song_id: int, kind: str) -> tuple[Any, Any]:
        if kind == "program":
            from src.vendors.nonebot_plugin_multincm.data_source.program import Program

            item = await Program.from_id(song_id)
            return item, await item.get_info()
        return await self._get_song_and_info(song_id)

    async def _get_lyrics_result(self, song_id: int, kind: str) -> dict:
        try:
            if kind == "program":
                from src.vendors.nonebot_plugin_multincm.data_source.program import Program

                item = await Program.from_id(song_id)
            else:
                from src.vendors.nonebot_plugin_multincm.data_source.song import Song

                item = await Song.from_id(song_id)
        except (IndexError, ValueError):
            return {"success": False, "message": f"未找到歌曲 ID：{song_id}"}
        except Exception as exc:
            return {"success": False, "message": f"获取歌词失败: {exc}"}

        try:
            lyrics = await item.get_lyrics()
        except Exception as exc:
            return {"success": False, "message": f"获取歌词失败: {exc}"}
        data = {
            "id": self._normalize_item_id(getattr(item, "id", song_id)),
            "kind": kind,
            "has_lyrics": bool(lyrics),
        }
        if not lyrics:
            return {
                "success": True,
                "message": "该歌曲没有歌词",
                "delivered": False,
                "data": data,
            }
        try:
            from nonebot.adapters.onebot.v11 import MessageSegment
            from src.vendors.nonebot_plugin_multincm.render import render_lyrics

            image = await render_lyrics(groups=lyrics)
            await self.group.send_msg(MessageSegment.image(bytes(image)))
        except Exception as exc:
            return {"success": False, "message": f"歌词渲染或发送失败: {exc}"}
        return {
            "success": True,
            "message": "已发送歌词图片",
            "delivered": True,
            "data": data,
        }

    async def prepare_schedule_tool_args(
        self,
        *,
        tool_name: str,
        tool_args: dict[str, Any] | None,
        context: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        args = dict(tool_args or {})
        context = dict(context or {})

        if tool_name not in {"multincm_get_song_url", "multincm_upload_song"}:
            return args, ""

        if not self.enabled:
            return None, "点歌服务未开启"

        raw_song_id = args.get("song_id")
        if raw_song_id not in (None, ""):
            try:
                args["song_id"] = int(raw_song_id)
                return args, ""
            except (TypeError, ValueError):
                return None, f"歌曲 ID 无效：{raw_song_id}"

        await self._ensure_runtime()

        candidate_texts: list[str] = []
        for key in ("keyword", "song_keyword", "song_name", "song_query", "query", "url", "link", "message", "arg_text"):
            value = str(args.get(key) or "").strip()
            if value:
                candidate_texts.append(value)

        for key in ("reply_text", "message"):
            value = str(context.get(key) or "").strip()
            if value:
                candidate_texts.append(value)

        normalized_candidates: list[str] = []
        seen_candidates = set()
        for text in candidate_texts:
            if text in seen_candidates:
                continue
            normalized_candidates.append(text)
            seen_candidates.add(text)

        for candidate in normalized_candidates:
            direct_song_id = self._extract_song_id_from_text(candidate)
            if direct_song_id:
                return {"song_id": int(direct_song_id)}, ""

        for candidate in normalized_candidates:
            resolved_song_id = await self._resolve_song_id_from_keyword(candidate)
            if resolved_song_id:
                return {"song_id": int(resolved_song_id)}, ""

        return None, "定时点歌需要 song_id，或在创建时提供可解析的关键词/网易云链接"

    async def _resolve_upload_source_path(self, info: Any) -> str:
        from src.vendors.nonebot_plugin_multincm.config import config as multincm_config
        from src.vendors.nonebot_plugin_multincm.interaction.message.song_file import download_song

        if multincm_config.ob_v11_local_mode:
            file_path = await download_song(info)
            return str(file_path.resolve())

        bot = self.group.gateway._bot() if hasattr(self.group.gateway, "_bot") else nonebot.get_bot()
        download_result = await bot.download_file(url=info.playable_url)
        remote_file = download_result.get("file") if isinstance(download_result, dict) else None
        if remote_file:
            return str(remote_file)

        file_path = await download_song(info)
        return str(file_path.resolve())

    async def _upload_song_to_group_file(self, info: Any) -> str:
        file_path = await self._resolve_upload_source_path(info)
        bot = self.group.gateway._bot() if hasattr(self.group.gateway, "_bot") else nonebot.get_bot()
        from src.support.group import upload_group_attachment
        await upload_group_attachment(bot, self.group.group_id, file_path, info.display_filename)
        return file_path

    @service_action(
        cmd="下载歌曲",
        aliases={"上传歌曲"},
        desc="回复音乐卡片或提供歌曲 ID，下载并上传到群文件",
        need_arg=True,
        record_ai_context=True,
        ai_context_label="下载并上传歌曲到群文件",
        ai_context_include_arg=True,
    )
    async def download_song_command(self, arg, event=None, **kwargs):
        if not self.enabled:
            await self.group.send_msg("点歌服务未开启")
            return

        arg_text = arg.extract_plain_text().strip()

        await self._ensure_runtime()
        try:
            song, info = await self._resolve_song_and_info_from_command(arg_text, event)
            if song is None or info is None:
                await self.group.send_msg(
                    "请回复一条音乐卡片后发送“下载歌曲”，或直接使用“下载歌曲 1901371647”"
                )
                return
            await self._upload_song_to_group_file(info)
            await self.group.send_msg(f"已上传到群文件：{info.display_filename}")
        except (IndexError, ValueError):
            await self.group.send_msg("未找到对应歌曲")
        except Exception:
            await self.group.send_msg("没能核实群文件上传结果，请先查看群文件，避免重复上传。")

    @ai_tool(
        name="multincm_search_song",
        desc=(
            "搜索或解析网易云真实曲目、专辑、歌单、电台、声音和标准/短链接，支持分页连续挑选与版本核对。"
            "kind=album/playlist/radio 且 keyword 为该合集 ID 或链接时列出其中条目。只搜索，不发送。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "作品、作者、合集关键词，或网易云标准/短链接"},
                "limit": {"type": "integer", "description": "每页返回数量", "default": 5},
                "page": {"type": "integer", "description": "页码，从 1 开始", "default": 1},
                "kind": {
                    "type": "string",
                    "enum": ["auto", "song", "album", "playlist", "radio", "program"],
                    "description": "真实接口类型；auto 对链接自动识别，其他文本默认按 song 搜索",
                    "default": "song",
                },
            },
            "required": ["keyword"],
        },
        category="multincm",
        triggers=["点歌", "搜索歌曲"],
    )
    async def search_song(
        self,
        user_id: int,
        group_id: int,
        keyword: str,
        limit: int = 5,
        page: int = 1,
        kind: str = "song",
        **kwargs,
    ) -> dict:
        if not self.enabled:
            return {"success": False, "message": "点歌服务未开启"}

        normalized_kind = self._normalize_music_kind(kind)
        if not normalized_kind:
            return {
                "success": False,
                "message": f"不支持的音乐类型：{kind}",
                "parameter_error": True,
                "not_submitted": True,
            }
        try:
            page_number = int(page)
            limit_number = int(limit)
        except (TypeError, ValueError):
            return {
                "success": False,
                "message": "页码和每页数量必须是整数。",
                "parameter_error": True,
                "not_submitted": True,
            }
        if page_number < 1 or limit_number < 1:
            return {
                "success": False,
                "message": "页码和每页数量必须大于 0。",
                "parameter_error": True,
                "not_submitted": True,
            }
        limit_number = min(limit_number, 20)
        query = str(keyword or "").strip()
        if not query:
            return {
                "success": False,
                "message": "请提供搜索关键词或音乐链接。",
                "parameter_error": True,
                "not_submitted": True,
            }

        await self._ensure_runtime()
        try:
            if _NETEASE_MUSIC_LINK.search(query):
                resolved = await self._resolve_music_link(query)
                if resolved is None:
                    return {
                        "success": False,
                        "message": "未能解析这个网易云音乐链接。",
                        "not_submitted": True,
                    }
                return await self._resolved_link_result(
                    resolved,
                    requested_kind=normalized_kind,
                    query=query,
                    page=page_number,
                    limit=limit_number,
                )

            search_kind = "song" if normalized_kind == "auto" else normalized_kind
            if query.isdigit() and search_kind in _COLLECTION_KINDS:
                searcher = self._searcher_for_kind(search_kind, query)
                resolved = await searcher.get_page(1)
                if resolved is None:
                    return {
                        "success": True,
                        "message": "未找到任何结果",
                        "data": {
                            "kind": search_kind,
                            "query": query,
                            "page": page_number,
                            "limit": limit_number,
                            "total": 0,
                            "has_more": False,
                            "next_page": None,
                            "results": [],
                        },
                    }
                if self._item_kind(resolved) in _COLLECTION_KINDS and hasattr(resolved, "get_page"):
                    return await self._collection_page(
                        resolved,
                        search_kind,
                        page=page_number,
                        limit=limit_number,
                        query=query,
                    )
                if not self._is_page_result(resolved):
                    row = await self._serialize_single(resolved, search_kind)
                    return {
                        "success": True,
                        "data": {
                            "kind": search_kind,
                            "query": query,
                            "page": 1,
                            "limit": limit_number,
                            "total": 1,
                            "has_more": False,
                            "next_page": None,
                            "results": [row],
                        },
                    }

            searcher = self._searcher_for_kind(search_kind, query)
            window = await self._page_window(
                searcher,
                page=page_number,
                limit=limit_number,
                kind=search_kind,
            )
            data = {
                "kind": search_kind,
                "query": query,
                "page": page_number,
                "limit": limit_number,
                **window,
            }
            result = {"success": True, "data": data}
            if not window["results"]:
                result["message"] = "未找到任何结果"
            return result
        except Exception as exc:
            return {"success": False, "message": f"点歌失败: {exc}"}

    @ai_tool(
        name="multincm_get_song_url",
        desc=(
            "核对真实歌曲或声音结果后交付：mode=card 发音乐卡片；mode=link 只返回页面和播放直链、不发送；"
            "mode=lyrics 获取并发送歌词图片。不要用改编曲、同作者其他作品替代；上传群文件不要使用本工具。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "song_id": {"type": "integer", "description": "歌曲或声音 ID"},
                "kind": {
                    "type": "string",
                    "enum": ["song", "program"],
                    "description": "song 为歌曲，program 为网易声音",
                    "default": "song",
                },
                "mode": {
                    "type": "string",
                    "enum": ["card", "link", "lyrics"],
                    "description": "card 发卡片，link 仅取链接，lyrics 发歌词图片",
                    "default": "card",
                },
            },
            "required": ["song_id"],
        },
        category="multincm",
        triggers=["获取歌曲链接", "发送音乐卡片", "播放歌曲"],
    )
    async def get_song_url(
        self,
        user_id: int,
        group_id: int,
        song_id: int,
        kind: str = "song",
        mode: str = "card",
        **kwargs,
    ) -> dict:
        if not self.enabled:
            return {"success": False, "message": "点歌服务未开启"}

        normalized_kind = self._normalize_music_kind(kind)
        if normalized_kind == "auto":
            normalized_kind = "song"
        if normalized_kind in _COLLECTION_KINDS:
            return {
                "success": False,
                "message": "专辑、歌单和电台不能直接播放，请先用 multincm_search_song 查看并选择其中条目。",
                "parameter_error": True,
                "not_submitted": True,
            }
        if normalized_kind not in {"song", "program"}:
            return {
                "success": False,
                "message": f"不支持的音乐类型：{kind}",
                "parameter_error": True,
                "not_submitted": True,
            }
        mode_aliases = {
            "card": "card",
            "卡片": "card",
            "link": "link",
            "url": "link",
            "链接": "link",
            "直链": "link",
            "lyrics": "lyrics",
            "歌词": "lyrics",
        }
        normalized_mode = mode_aliases.get(str(mode or "card").strip().lower())
        if normalized_mode is None:
            return {
                "success": False,
                "message": f"不支持的交付方式：{mode}",
                "parameter_error": True,
                "not_submitted": True,
            }
        await self._ensure_runtime()
        if normalized_mode == "lyrics":
            return await self._get_lyrics_result(song_id, normalized_kind)

        try:
            song, info = await self._get_playable_and_info(song_id, normalized_kind)
            base_data = {
                "id": song.id,
                "kind": normalized_kind,
                "name": info.display_name,
                "artists": info.display_artists,
                "duration": info.display_duration,
                "url": info.playable_url,
                "page_url": info.url,
                "cover_url": info.cover_url,
            }
            if normalized_mode == "link":
                return {
                    "success": True,
                    "message": "已取得歌曲直链，未发送音乐卡片。",
                    "delivered": False,
                    "data": {**base_data, "playable_url": info.playable_url},
                }
            card_sent = True
            try:
                await self._send_song_card_message(info)
            except Exception:
                card_sent = False
                await self._send_song_text_fallback(info)

            result = {
                "success": True,
                "message": "已发送音乐卡片" if card_sent else "音乐卡片发送失败，已改为发送文本链接",
                "delivered": True,
                "data": {
                    **base_data,
                    "card_sent": card_sent,
                },
            }
            if not card_sent:
                # 降级文本链接不是完整卡片交付，不能据此提前终止“点歌后继续扒谱”等后续目标。
                result["answered"] = False
            return result
        except (IndexError, ValueError):
            return {"success": False, "message": f"未找到歌曲 ID：{song_id}"}
        except Exception as exc:
            return {"success": False, "message": f"获取歌曲链接失败: {exc}"}

    @ai_tool(
        name="multincm_upload_song",
        desc="下载歌曲并上传到群文件。当用户要求下载歌曲、上传歌曲文件、发送到群文件时使用此工具。",
        parameters={
            "type": "object",
            "properties": {
                "song_id": {"type": "integer", "description": "歌曲 ID"},
            },
            "required": ["song_id"],
        },
        category="multincm",
        triggers=["下载歌曲", "上传歌曲", "发送到群文件", "群文件音乐"],
    )
    async def upload_song(
        self,
        user_id: int,
        group_id: int,
        song_id: int,
        **kwargs,
    ) -> dict:
        if not self.enabled:
            return {"success": False, "message": "点歌服务未开启"}

        await self._ensure_runtime()
        try:
            _, info = await self._get_song_and_info(song_id)
            await self._upload_song_to_group_file(info)
            return {
                "success": True,
                "message": "歌曲已上传到群文件",
                "delivered": True,
                "data": {
                    "id": song_id,
                    "name": info.display_name,
                    "artists": info.display_artists,
                    "duration": info.display_duration,
                    "file_name": info.display_filename,
                    "page_url": info.url,
                },
            }
        except (IndexError, ValueError):
            return {"success": False, "message": f"未找到歌曲 ID：{song_id}"}
        except Exception:
            return {"success": False, "message": "没能核实群文件上传结果，请先查看群文件，避免重复上传。"}


__all__ = [
    "MULTINCM_DEPENDENCY_PLUGINS",
    "MULTINCM_OWNER",
    "MULTINCM_SUPPORT_MODULES",
    "MULTINCM_VENDOR_ALIAS",
    "MULTINCM_VENDOR_PACKAGE",
    "MultiNCMOwnerFacade",
    "activate_owned_vendor",
    "ensure_multincm_runtime_loaded",
    "MultiNCMService",
]
