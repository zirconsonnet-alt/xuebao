import importlib
import sys
from datetime import datetime
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest


def _module(name, **attrs):
    module = ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


def _patch_module(monkeypatch, name, **attrs):
    parent_name, dot, child = name.rpartition(".")
    parent = None
    if dot:
        try:
            parent = importlib.import_module(parent_name)
        except Exception:
            parent = None
    module = _module(name, **attrs)
    if parent is not None:
        monkeypatch.setattr(parent, child, module, raising=False)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def _group_event(text):
    from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

    return GroupMessageEvent(
        time=0,
        self_id=99,
        post_type="message",
        message_type="group",
        sub_type="normal",
        user_id=7,
        group_id=123,
        message_id=42,
        message=Message(text),
        raw_message=text,
        font=0,
        sender={
            "user_id": 7,
            "nickname": "测试成员",
            "card": "",
            "role": "member",
        },
    )


def _dialect_service():
    from src.services.dialectlist import DialectlistService

    service = object.__new__(DialectlistService)
    service._config = {"enabled": True}
    service.group = SimpleNamespace(group_id=123, send_msg=AsyncMock())
    return service


@pytest.mark.parametrize(
    ("raw", "command", "argument"),
    [
        (
            "雪豹看看今天B话里带 原神 的记录",
            "今日B话榜",
            "-k 原神",
        ),
        (
            "看看 2026-02-01 到 2026-02-05 的B话榜，关键词 测试",
            "历史B话榜",
            "2026-02-01~2026-02-05 -k 测试",
        ),
        (
            "上周 B话榜",
            "上周B话榜",
            "",
        ),
        (
            "看看上星期带原神的B话榜",
            "上周B话榜",
            "-k 原神",
        ),
        (
            "看看群号 999999 的B话榜",
            "B话榜",
            "-g 999999",
        ),
        (
            "看看B话榜 -g 999999 -k 测试",
            "B话榜",
            "-g 999999 -k 测试",
        ),
        (
            "看看 2026-02-01 的B话榜",
            "历史B话榜",
            "2026-02-01",
        ),
    ],
)
def test_dialectlist_natural_language_parameters(raw, command, argument):
    from src.services.natural_commands import Request, interpret

    assert interpret(raw) == Request(command, argument)


def test_dialectlist_flags_support_multiword_keyword_and_range():
    from src.services.dialectlist import _parse_flags

    parsed = _parse_flags("2026-02-01~2026-02-05 -g 123456 -k 原神 剧情")
    assert parsed.time_range == "2026-02-01~2026-02-05"
    assert parsed.group_id == "123456"
    assert parsed.keyword == "原神 剧情"


def test_dialectlist_period_and_history_actions_pass_real_parameters(monkeypatch):
    now = datetime(2026, 2, 6, 12, 0, 0)
    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_dialectlist.time",
        get_datetime_now_with_timezone=lambda: now,
        get_datetime_fromisoformat_with_timezone=datetime.fromisoformat,
    )
    service = _dialect_service()
    service._send_rank = AsyncMock()
    event = _group_event("测试")

    import asyncio
    from nonebot.adapters.onebot.v11 import Message

    async def run():
        await service.今日B话榜(event, Message("-k 原神"))
        service._send_rank.assert_awaited_once()
        kwargs = service._send_rank.await_args.kwargs
        assert kwargs["group_id"] == "123"
        assert kwargs["keyword"] == "原神"
        assert kwargs["start"] == datetime(2026, 2, 6, 0, 0, 0)
        assert kwargs["stop"] == now

        service._send_rank.reset_mock()
        await service.历史B话榜(
            event,
            Message("2026-02-01~2026-02-05 -k 测试"),
        )
        service._send_rank.assert_awaited_once()
        kwargs = service._send_rank.await_args.kwargs
        assert kwargs["keyword"] == "测试"
        assert kwargs["start"] == datetime(2026, 2, 1, 0, 0, 0)
        assert kwargs["stop"] == datetime(2026, 2, 5, 0, 0, 0)

    asyncio.run(run())


def test_dialectlist_cross_group_is_refused_for_rank_and_kkb(monkeypatch):
    import asyncio
    from nonebot.adapters.onebot.v11 import Message

    now = datetime(2026, 2, 6, 12, 0, 0)
    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_dialectlist.time",
        get_datetime_now_with_timezone=lambda: now,
        get_datetime_fromisoformat_with_timezone=datetime.fromisoformat,
    )
    service = _dialect_service()
    service._send_rank = AsyncMock()
    event = _group_event("测试")

    service._ensure_deps = AsyncMock()
    saa_sent = []

    class FakeSaaText:
        def __init__(self, text):
            self.text = text

        async def send(self, **kwargs):
            saa_sent.append(self.text)
            return {"message_id": 1}

    _patch_module(
        monkeypatch,
        "nonebot_plugin_saa",
        Text=FakeSaaText,
    )
    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_dialectlist.config",
        plugin_config=SimpleNamespace(excluded_people=[]),
    )
    get_counts = AsyncMock(return_value={101: 3})
    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_dialectlist.utils",
        get_user_message_counts=get_counts,
        got_rank=lambda raw: [[12345678, 3]],
    )

    async def run():
        await service.rank(event, Message("-g 999999 -k 原神"))
        await service.上周B话榜(event, Message("-g 999999 -k 测试"))
        assert service.group.send_msg.await_count == 2
        assert all(
            call.args[0] == "群聊仅可查询本群统计。"
            for call in service.group.send_msg.await_args_list
        )
        service._send_rank.assert_not_awaited()

        await service.kkb(event, Message("12345678 -g 999999 -k 测试"))
        assert service.group.send_msg.await_args.args[0] == "群聊仅可查询本群统计。"
        get_counts.assert_not_awaited()

        await service.kkb(event, Message("12345678 今日 -k 测试"))
        get_counts.assert_awaited_once()
        kwargs = get_counts.await_args.kwargs
        assert kwargs["keyword"] == "测试"
        assert kwargs["scene_ids"] == ["123"]
        assert kwargs["user_ids"] == ["12345678"]
        assert kwargs["time_start"] == datetime(2026, 2, 6, 0, 0, 0)
        assert kwargs["time_stop"] == now
        assert saa_sent

    asyncio.run(run())


def test_dialectlist_send_rank_preserves_text_and_image(monkeypatch):
    import asyncio
    import nonebot
    from src.services.dialectlist import DialectlistService
    from nonebot.adapters.onebot.v11 import Message

    now = datetime(2026, 2, 6, 12, 0, 0)
    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_dialectlist.time",
        get_datetime_now_with_timezone=lambda: now,
    )
    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_dialectlist.config",
        plugin_config=SimpleNamespace(
            excluded_people=[],
            show_text_rank=True,
            visualization=True,
            suffix=False,
            aggregate_transmission=False,
            string_format="{index}. {nickname}: {chatdatanum}\n",
            string_suffix="{timecost}",
        ),
    )
    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_dialectlist.utils",
        get_user_message_counts=AsyncMock(return_value={101: 3}),
        got_rank=lambda raw: [[101, 3]],
        persist_id2user_id=AsyncMock(return_value=["7"]),
        get_user_infos=AsyncMock(
            return_value=[
                SimpleNamespace(
                    user_index=1,
                    user_nickname="群友",
                    user_bnum=3,
                )
            ]
        ),
        get_rank_image=AsyncMock(return_value=b"rank-image"),
    )
    sent = []

    class FakeMessage:
        def __init__(self, parts):
            self.parts = list(parts)

        def __add__(self, other):
            return FakeMessage([*self.parts, *other.parts])

        async def finish(self, **kwargs):
            sent.append(self.parts)

    _patch_module(
        monkeypatch,
        "nonebot_plugin_saa",
        Text=lambda text: FakeMessage([("text", text)]),
        Image=lambda image: FakeMessage([("image", image)]),
    )
    monkeypatch.setattr(nonebot, "get_bot", lambda: object())
    service = object.__new__(DialectlistService)
    service._config = {"enabled": True}
    service._ensure_deps = AsyncMock()
    service.group = SimpleNamespace(group_id=123, send_msg=AsyncMock())

    asyncio.run(
        service._send_rank(
            event=_group_event("测试"),
            group_id="123",
            keyword="原神",
            start=None,
            stop=None,
        )
    )
    assert len(sent) == 1
    parts = sent[0]
    assert any(kind == "text" and "原神" in str(value) for kind, value in parts)
    assert ("image", b"rank-image") in parts


def _song_info(
    *,
    name="测试歌曲",
    artists="测试歌手",
    duration="03:00",
    playable="https://example.com/audio.mp3",
    page="https://music.163.com/song?id=42",
    cover="https://example.com/cover.jpg",
):
    return SimpleNamespace(
        display_name=name,
        display_artists=artists,
        display_duration=duration,
        playable_url=playable,
        url=page,
        cover_url=cover,
    )


class _FakePage:
    def __init__(self, ids):
        self.content = [
            SimpleNamespace(id=item_id, al=SimpleNamespace(name="测试专辑"))
            for item_id in ids
        ]
        self.cards = [
            SimpleNamespace(
                title=f"曲目{item_id}",
                alias="",
                extras=["测试歌手"],
                small_extras=["03:00"],
            )
            for item_id in ids
        ]

    async def transform_to_list_cards(self):
        return list(self.cards)


class _FakeCollection:
    def __init__(self, item_id, kind, child_ids):
        self.id = item_id
        self.link_types = (kind,)
        self._child_ids = list(child_ids)
        self.total_count = len(self._child_ids)
        self.requested_pages = []

    async def get_info(self):
        return SimpleNamespace(
            name=f"{self.link_types[0]}合集",
            creators=["合集作者"],
            url=f"https://music.163.com/{self.link_types[0]}?id={self.id}",
            cover_url="https://example.com/cover.jpg",
        )

    async def get_page(self, page):
        self.requested_pages.append(page)
        return _FakePage(self._child_ids) if page == 1 else None


def _new_multincm_service():
    from src.services.multincm import MultiNCMService

    service = object.__new__(MultiNCMService)
    service._config = {"enabled": True}
    service.group = SimpleNamespace(send_msg=AsyncMock())
    service._ensure_runtime = AsyncMock()
    return service


def test_multincm_search_paginates_across_vendor_pages(monkeypatch):
    import asyncio
    from src.vendors.nonebot_plugin_multincm.config import config as ncm_config

    monkeypatch.setattr(ncm_config, "list_limit", 2, raising=False)
    pages = {
        1: [101, 102],
        2: [103, 104],
        3: [105],
    }
    instances = []

    class FakeSongSearcher:
        def __init__(self, keyword):
            self.keyword = keyword
            self.loaded = False
            self.requested_pages = []
            instances.append(self)

        @property
        def total_count(self):
            if not self.loaded:
                raise ValueError("total not loaded")
            return 5

        async def get_page(self, page):
            self.loaded = True
            self.requested_pages.append(page)
            if page not in pages:
                return None
            return _FakePage(pages[page])

    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_multincm.data_source.song",
        Song=type("Song", (), {}),
        SongSearcher=FakeSongSearcher,
    )
    service = _new_multincm_service()

    async def run():
        page_two = await service.search_song(
            user_id=7,
            group_id=123,
            keyword="原神",
            limit=2,
            page=2,
        )
        assert page_two["success"] is True
        assert page_two["data"]["kind"] == "song"
        assert page_two["data"]["total"] == 5
        assert page_two["data"]["has_more"] is True
        assert page_two["data"]["next_page"] == 3
        assert [row["id"] for row in page_two["data"]["results"]] == [103, 104]
        assert [row["index"] for row in page_two["data"]["results"]] == [3, 4]
        assert instances[-1].requested_pages == [2]

        first_page = await service.search_song(
            user_id=7,
            group_id=123,
            keyword="原神",
            limit=3,
            page=1,
        )
        assert [row["id"] for row in first_page["data"]["results"]] == [101, 102, 103]
        assert [row["index"] for row in first_page["data"]["results"]] == [1, 2, 3]
        assert instances[-1].requested_pages == [1, 2]

        last_page = await service.search_song(
            user_id=7,
            group_id=123,
            keyword="原神",
            limit=2,
            page=3,
        )
        assert [row["id"] for row in last_page["data"]["results"]] == [105]
        assert last_page["data"]["has_more"] is False
        assert last_page["data"]["next_page"] is None

    asyncio.run(run())


@pytest.mark.parametrize(
    ("kind", "searcher_name", "child_kind"),
    [
        ("album", "AlbumSearcher", "song"),
        ("playlist", "PlaylistSearcher", "song"),
        ("radio", "RadioSearcher", "program"),
    ],
)
def test_multincm_search_collection_kinds_list_real_child_entries(
    monkeypatch,
    kind,
    searcher_name,
    child_kind,
):
    import asyncio

    collection = _FakeCollection(900, kind, [11, 12])

    class FakeSearcher:
        def __init__(self, keyword):
            self.keyword = keyword

        async def get_page(self, page):
            if self.keyword == "900":
                return collection
            return _FakePage([88, 89])

    attrs = {searcher_name: FakeSearcher}
    _patch_module(
        monkeypatch,
        f"src.vendors.nonebot_plugin_multincm.data_source.{kind}",
        **attrs,
    )
    service = _new_multincm_service()

    async def run():
        searched = await service.search_song(
            user_id=7,
            group_id=123,
            keyword="原神",
            kind=kind,
            limit=2,
        )
        assert searched["success"] is True
        assert searched["data"]["kind"] == kind
        assert [row["id"] for row in searched["data"]["results"]] == [88, 89]
        assert all(row["kind"] == kind for row in searched["data"]["results"])

        opened = await service.search_song(
            user_id=7,
            group_id=123,
            keyword="900",
            kind=kind,
            limit=2,
        )
        assert opened["success"] is True
        assert opened["data"]["collection"]["id"] == 900
        assert opened["data"]["collection"]["kind"] == kind
        assert opened["data"]["child_kind"] == child_kind
        assert [row["id"] for row in opened["data"]["results"]] == [11, 12]
        assert all(row["kind"] == child_kind for row in opened["data"]["results"])

    asyncio.run(run())


def test_multincm_search_program_and_link_resolution(monkeypatch):
    import asyncio

    class FakeProgram:
        link_types = ("program", "dj")
        id = 321

        async def get_info(self):
            return _song_info(name="电台声音", page="https://music.163.com/program?id=321")

    class FakeProgramSearcher:
        def __init__(self, keyword):
            self.keyword = keyword

        async def get_page(self, page):
            return FakeProgram()

    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_multincm.data_source.program",
        Program=FakeProgram,
        ProgramSearcher=FakeProgramSearcher,
    )

    class NeverSongSearcher:
        def __init__(self, keyword):
            raise AssertionError("链接解析不应回退为歌曲文本搜索")

    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_multincm.data_source.song",
        Song=type("Song", (), {}),
        SongSearcher=NeverSongSearcher,
    )

    async def resolve_plaintext(text, **_kwargs):
        if "song?id=555" in text:
            return SimpleNamespace(
                id=555,
                link_types=("song", "url"),
                get_info=AsyncMock(
                    return_value=_song_info(
                        name="链接歌曲",
                        page="https://music.163.com/song?id=555",
                    )
                ),
            )
        return None

    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_multincm.interaction.resolver",
        resolve_from_plaintext=resolve_plaintext,
    )
    service = _new_multincm_service()

    async def run():
        program = await service.search_song(
            user_id=7,
            group_id=123,
            keyword="电台声音",
            kind="program",
        )
        assert program["success"] is True
        assert program["data"]["results"][0]["kind"] == "program"
        assert program["data"]["results"][0]["id"] == 321

        linked = await service.search_song(
            user_id=7,
            group_id=123,
            keyword="https://music.163.com/song?id=555",
            kind="auto",
        )
        assert linked["success"] is True
        assert linked["data"]["kind"] == "song"
        assert linked["data"]["results"][0]["id"] == 555
        assert linked["data"]["results"][0]["page_url"].endswith("song?id=555")

        missing = await service.search_song(
            user_id=7,
            group_id=123,
            keyword="https://163cn.tv/missing",
            kind="auto",
        )
        assert missing["success"] is False
        assert "未能解析" in missing["message"]

    asyncio.run(run())


def test_multincm_get_song_url_keeps_card_link_lyrics_and_upload_effects_distinct(monkeypatch):
    import asyncio
    from nonebot.adapters.onebot.v11 import Message

    class FakeSong:
        link_types = ("song", "url")

        def __init__(self, song_id):
            self.id = song_id

        @classmethod
        async def from_id(cls, song_id):
            if int(song_id) not in {42, 43}:
                raise ValueError("Song not found")
            return cls(int(song_id))

        async def get_info(self):
            return _song_info(
                page=f"https://music.163.com/song?id={self.id}",
            )

        async def get_lyrics(self):
            if self.id == 43:
                return None
            return [SimpleNamespace(time=0, lrc={"main": "测试歌词"})]

    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_multincm.data_source.song",
        Song=FakeSong,
        SongSearcher=type("SongSearcher", (), {}),
    )

    class FakeProgram:
        link_types = ("program", "dj")

        def __init__(self, program_id):
            self.id = program_id

        @classmethod
        async def from_id(cls, program_id):
            return cls(program_id)

        async def get_info(self):
            return _song_info(
                name="电台声音",
                page=f"https://music.163.com/program?id={self.id}",
            )

    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_multincm.data_source.program",
        Program=FakeProgram,
        ProgramSearcher=type("ProgramSearcher", (), {}),
    )
    render_calls = []

    async def render_lyrics(*, groups):
        render_calls.append(groups)
        return b"lyrics-image"

    _patch_module(
        monkeypatch,
        "src.vendors.nonebot_plugin_multincm.render",
        render_lyrics=render_lyrics,
    )
    service = _new_multincm_service()

    async def run():
        link = await service.get_song_url(
            user_id=7,
            group_id=123,
            song_id=42,
            mode="link",
        )
        assert link["success"] is True
        assert link["delivered"] is False
        assert link["data"]["url"] == "https://example.com/audio.mp3"
        assert link["data"]["page_url"].endswith("song?id=42")
        service.group.send_msg.assert_not_awaited()

        program_link = await service.get_song_url(
            user_id=7,
            group_id=123,
            song_id=321,
            kind="program",
            mode="link",
        )
        assert program_link["success"] is True
        assert program_link["data"]["kind"] == "program"
        assert program_link["data"]["page_url"].endswith("program?id=321")
        service.group.send_msg.assert_not_awaited()

        card = await service.get_song_url(
            user_id=7,
            group_id=123,
            song_id=42,
            mode="card",
        )
        assert card["success"] is True
        assert card["delivered"] is True and card["data"]["card_sent"] is True
        assert service.group.send_msg.await_count == 1
        message = service.group.send_msg.await_args.args[0]
        assert isinstance(message, Message)
        assert message[0].type == "music"

        service.group.send_msg.reset_mock()
        lyrics = await service.get_song_url(
            user_id=7,
            group_id=123,
            song_id=42,
            mode="lyrics",
        )
        assert lyrics["success"] is True
        assert lyrics["delivered"] is True
        assert render_calls
        assert service.group.send_msg.await_count == 1
        assert service.group.send_msg.await_args.args[0].type == "image"

        service.group.send_msg.reset_mock()
        no_lyrics = await service.get_song_url(
            user_id=7,
            group_id=123,
            song_id=43,
            mode="lyrics",
        )
        assert no_lyrics["success"] is True
        assert no_lyrics["delivered"] is False
        assert "没有歌词" in no_lyrics["message"]
        service.group.send_msg.assert_not_awaited()

        invalid = await service.get_song_url(
            user_id=7,
            group_id=123,
            song_id=42,
            mode="upload",
        )
        assert invalid["success"] is False
        assert invalid["parameter_error"] is True
        service.group.send_msg.assert_not_awaited()

    asyncio.run(run())


def test_multincm_upload_natural_route_stays_on_confirmation_command():
    from src.services.natural_commands import Request, interpret

    assert interpret("雪豹，帮我把这首歌上传到群文件") == Request("下载歌曲", "")
