import ast
import asyncio
from contextvars import ContextVar
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services import menu_navigation as menu, settings_navigation as settings
from src.support.core import Services
from src.support.interaction_cleanup import InteractionCleanup


def event(text="/群服务", mid=1, **changes):
    fields = dict(self_id=99, group_id=123, user_id=7, message_id=mid, sender=SimpleNamespace(role="admin"), get_message=lambda: Message(text))
    fields.update(changes)
    return SimpleNamespace(**fields)


class Group:
    def __init__(self, role="member", fail=False):
        self.role, self.fail = role, fail
        self.sent, self.deleted = {}, []
        self.group_id, self.self_id = 123, 99
        self.db = SimpleNamespace(get_service_state_entry=lambda *args: None, get_service_config=lambda *args: {"enabled": True})

    async def send_msg(self, value):
        mid = 100 + len(self.sent)
        self.sent[mid] = value
        return {"message_id": mid}

    async def get_group_member_info(self, uid):
        assert uid == 99  # 依据机器人自身权限，不能使用发起人的管理员身份。
        if self.fail: raise RuntimeError("lookup failed")
        return {"role": self.role}

    async def delete_msg(self, mid):
        self.deleted.append(mid)
        if self.fail: raise RuntimeError("expired")


@pytest.mark.parametrize("role", ["member", "admin", "owner"])
def test_only_scoped_steps_are_recalled_and_actual_results_are_kept(monkeypatch, role):
    import src.services.registry as registry
    group = Group(role)
    sequence = iter([event("3", 2), event("2", 3), event("1", 4)])
    async def wait(*args, **kwargs): return next(sequence, None)
    monkeypatch.setattr(menu, "wait_menu_event", wait)
    command = SimpleNamespace(
        cmd="抽牌",
        desc="",
        handler_name="draw",
        permission=None,
        need_arg=False,
        rule=None,
    )
    service = SimpleNamespace(enabled=True, draw=lambda: None)
    class Manager:
        _service_classes = {Services.Tarot: object}
        def get_group(self, *args, **kwargs): return group
        async def get_service(self, *args, **kwargs): return service
        def get_service_commands(self, *args, **kwargs): return [command]
    async def run_service(**kwargs): await group.send_msg("最终牌面图片")
    monkeypatch.setattr(registry, "run_service", run_service)
    asyncio.run(menu.open_service_navigation(Manager(), event(), object()))
    assert group.sent[103] == "最终牌面图片"
    assert 103 not in group.deleted
    assert {100, 101, 102}.issubset(group.deleted)
    assert set(group.deleted) == (
        {100, 101, 102}
        if role == "member"
        else {1, 2, 3, 4, 100, 101, 102}
    )


def test_cleanup_ignores_other_users_groups_and_bot_accounts():
    async def run():
        group = Group("owner")
        cleanup = InteractionCleanup(group, event())
        cleanup.track({"message_id": 100})
        for value in (event(user_id=8), event(group_id=456), event(self_id=88)):
            await cleanup.consume(value)
        assert not group.deleted
        await cleanup.consume(event(mid=2))
        assert group.deleted == [100, 2]
    asyncio.run(run())


def test_permission_lookup_or_recall_failure_does_not_abort_cleanup():
    async def run():
        group = Group("owner", fail=True)
        cleanup = InteractionCleanup(group, event())
        cleanup.track(SimpleNamespace(msg_ids=[{"message_id": 100}, 101]))
        await cleanup.consume(event(mid=2))
        assert group.deleted == [100, 101]
        assert not cleanup.pending
    asyncio.run(run())


@pytest.mark.parametrize("cancel", [False, True])
def test_menu_timeout_or_cancellation_clears_own_menu(monkeypatch, cancel):
    group = Group()
    async def wait(*args, **kwargs):
        if cancel: raise asyncio.CancelledError()
        return None
    monkeypatch.setattr(menu, "wait_menu_event", wait)
    manager = SimpleNamespace(get_group=lambda *args, **kwargs: group, _service_classes={})
    if cancel:
        with pytest.raises(asyncio.CancelledError): asyncio.run(menu.open_service_navigation(manager, event(), object()))
    else:
        asyncio.run(menu.open_service_navigation(manager, event(), object()))
    assert group.deleted == [100]


def test_settings_keep_one_final_confirmation_and_remove_selection_steps(monkeypatch):
    from unittest.mock import AsyncMock
    monkeypatch.setattr("src.support.authorization.confirm", AsyncMock(return_value=True))
    group = Group("owner")
    group.get_group_member_info = AsyncMock(return_value={"role": "owner"})
    saved = {}
    group.db.upsert_service_state_entry = lambda *args: saved.__setitem__(args[:-1], args[-1])
    choices = iter([event("3", 2), event("4", 3), event("1", 4), event("0", 5), event("0", 6), event("0", 7)])
    async def wait(*args, **kwargs): return next(choices, None)
    monkeypatch.setattr(settings, "wait_menu_event", wait)
    manager = SimpleNamespace(get_group=lambda *args, **kwargs: group)
    asyncio.run(menu.open_service_navigation(manager, event("/设置"), object(), settings=True))
    assert group.sent[106] == "⚙️ 设置已保存\n已切换为文字。"
    assert 106 not in group.deleted
    assert set(group.deleted) == {1, 2, 3, 4, 5, 6, 7, 100, 101, 102, 103, 104, 105}
    assert saved


@pytest.mark.parametrize("role", ["member", "admin", "owner"])
def test_real_music_selection_handler_retracts_steps_but_keeps_song(role, monkeypatch):
    # 使用生产函数本体，替换网络与 QQ 传输，不向真实群发消息。
    source = ast.parse(Path("src/vendors/nonebot_plugin_multincm/interaction/commands/search.py").read_text(encoding="utf-8"))
    function = next(node for node in source.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "handle_song_or_list")
    function.returns = None
    for arg in function.args.args: arg.annotation = None
    group = Group(role)
    origin = event("点歌", 1)
    bot = SimpleNamespace(delete_msg=lambda **kwargs: group.delete_msg(kwargs["message_id"]), get_group_member_info=lambda **kwargs: group.get_group_member_info(kwargs["user_id"]))
    current_event, current_bot = ContextVar("event"), ContextVar("bot")
    class Song: pass
    class Page: pass
    class SongList:
        async def get_page(self): return Page()
        def index_valid(self, index): return index == 0
        async def select(self, index): return Song()
    class Finished(Exception): pass
    class Matcher:
        async def finish(self, *args): raise Finished()
    class Uni:
        def __init__(self, value): self.value = value
        @classmethod
        def image(cls, **kwargs): return "搜索结果菜单"
        async def send(self): return SimpleNamespace(msg_ids=[await group.send_msg(self.value)])
    async def render(*args): return b"image"
    async def send_song(*args): await group.send_msg("最终歌曲卡片")
    async def wait(self, **kwargs):
        selected = event("1", 2)
        return selected
    monkeypatch.setattr(InteractionCleanup, "wait_event", wait)
    namespace = dict(InteractionCleanup=InteractionCleanup, current_event=current_event, current_bot=current_bot, RecallContext=lambda **kwargs: object(), config=SimpleNamespace(delete_msg_delay=(0, 0), delete_msg=True), GeneralSongOrList=object, GeneralSongList=object, GeneralSongListPage=object, GeneralGetPageReturn=object, BaseSong=Song, BaseSongListPage=Page, BasePlaylist=type("Playlist", (), {}), UniMessage=Uni, render_list_resp=render, send_song=send_song, EXIT_COMMAND=("0",), PREVIOUS_COMMAND=("p",), NEXT_COMMAND=("n",), JUMP_PAGE_PREFIX=("page",))
    exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])), "music_selection", "exec"), namespace)
    async def run():
        current_event.set(origin); current_bot.set(bot)
        with pytest.raises(Finished): await namespace["handle_song_or_list"](SongList(), Matcher())
    asyncio.run(run())
    assert group.sent[101] == "最终歌曲卡片" and 101 not in group.deleted
    assert set(group.deleted) == ({100} if role == "member" else {1, 2, 100})
