import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment, PokeNotifyEvent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai.ai_service_handlers import AIServiceHandlerMixin
from src.services import menu_navigation as menu


def poke(group_id=1034063784, target_id=346241182, user_id=7):
    return PokeNotifyEvent(time=1, self_id=346241182, post_type="notice", notice_type="notify", sub_type="poke", group_id=group_id, user_id=user_id, target_id=target_id)


@pytest.mark.parametrize("mode", ["text", "image"])
def test_poke_uses_same_menu_and_numeric_navigation(monkeypatch, mode):
    import src.services.registry as registry
    import src.services._ai.ai_service_handlers as handlers
    from src.services import SERVICE_CLASS_IMPORTS
    from src.support.core import tool_registry
    from src.services.feature_catalog import register_menu_tool
    monkeypatch.setattr(tool_registry, 'tools', dict(tool_registry.tools))
    register_menu_tool()

    sent, rendered = [], []
    async def send(value): sent.append(value)
    group = SimpleNamespace(db=SimpleNamespace(get_service_config=lambda _: {"enabled": True}, get_service_state_entry=lambda *args: mode if args == menu._MODE_STATE else None), send_msg=send)
    manager = SimpleNamespace(_service_classes={stype: SimpleNamespace(default_config={"enabled": True}) for stype in SERVICE_CLASS_IMPORTS}, get_group=lambda *args, **kwargs: group)
    monkeypatch.setattr(registry, "service_manager", manager)
    async def identity(*args): return {"role_code": "admin"}
    monkeypatch.setattr(handlers, "get_group_member_identity", identity)
    choices = iter(["4", "0", "0"])
    async def wait(origin, **kwargs):
        assert origin.group_id == 1034063784 and origin.user_id == 7
        value = next(choices, None)
        if value is None: return None
        return SimpleNamespace(sender=SimpleNamespace(role="admin"), get_message=lambda: Message(value))
    monkeypatch.setattr(menu, "wait_menu_event", wait)
    async def render(card):
        rendered.append(card)
        return MessageSegment.image("base64://test")
    monkeypatch.setattr(menu, "render_card_message", render)
    # 不提供旧 AI 助手对象，确保不会再走旧菜单，也不会调用模型。
    service = SimpleNamespace(enabled=True)
    asyncio.run(AIServiceHandlerMixin.handle_poke(service, poke(), matcher=object()))
    assert len(sent) == 3
    if mode == "text":
        assert sent[0].startswith("🐾 功能菜单")
        assert "1. 🎵 点歌" in sent[0]
        assert "音乐创作" in sent[1]
        assert all("AI助手菜单" not in text and "菜单显示" not in text for text in sent)
        assert not rendered
    else:
        assert len(rendered[0]["items"]) == 4
        assert [card["title"] for card in rendered] == ["功能菜单", "更多功能", "功能菜单"]
        assert all(item.type == "image" for item in sent)


@pytest.mark.parametrize("event", [poke(target_id=99), poke(group_id=None), poke(user_id=346241182)])
def test_other_pokes_do_not_open_group_menu(monkeypatch, event):
    async def forbidden(*args, **kwargs): pytest.fail("不能响应无关戳一戳")
    monkeypatch.setattr(menu, "open_service_navigation", forbidden)
    asyncio.run(AIServiceHandlerMixin.handle_poke(SimpleNamespace(enabled=True), event))


def test_poke_and_followup_message_have_identical_session_ids():
    notification = poke()
    reply = GroupMessageEvent(time=2, self_id=346241182, post_type="message", sub_type="normal", message_type="group", group_id=1034063784, user_id=7, message_id=123, message=Message("1"), original_message=Message("1"), raw_message="1", font=0, sender={"user_id": 7, "role": "member"})
    assert notification.get_session_id() == reply.get_session_id()
