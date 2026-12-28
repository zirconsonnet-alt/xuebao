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
def test_poke_always_uses_image_menu_and_numeric_navigation(monkeypatch, mode):
    import src.services.registry as registry
    import src.services._ai.ai_service_handlers as handlers
    from src.services import SERVICE_CLASS_IMPORTS
    from src.support.core import tool_registry
    from src.services.feature_catalog import register_menu_tool
    monkeypatch.setattr(tool_registry, 'tools', dict(tool_registry.tools))
    register_menu_tool()

    sent, rendered, windows = [], [], []
    async def send(value): sent.append(value)
    group = SimpleNamespace(db=SimpleNamespace(get_service_config=lambda _: {"enabled": True}, get_service_state_entry=lambda *args: mode if args == menu._MODE_STATE else None), send_msg=send)
    manager = SimpleNamespace(_service_classes={stype: SimpleNamespace(default_config={"enabled": True}) for stype in SERVICE_CLASS_IMPORTS}, get_group=lambda *args, **kwargs: group)
    monkeypatch.setattr(registry, "service_manager", manager)
    async def identity(*args): return {"role_code": "admin"}
    monkeypatch.setattr(handlers, "get_group_member_identity", identity)
    choices = iter(["1", "0", "退出"])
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
    monkeypatch.setattr(
        menu,
        "summon_menu_window",
        lambda group, event: windows.append((group, event)),
    )
    # 不提供旧 AI 助手对象，确保不会再走旧菜单，也不会调用模型。
    service = SimpleNamespace(enabled=True)
    asyncio.run(AIServiceHandlerMixin.handle_poke(service, poke(), matcher=object()))
    assert len(sent) == 3
    assert len(rendered[0]["items"]) == 6
    assert [card["title"] for card in rendered] == ["功能菜单", "音乐创作", "功能菜单"]
    assert all(item.type == "image" for item in sent)
    assert len(windows) == 1


@pytest.mark.parametrize("event", [poke(target_id=99), poke(group_id=None), poke(user_id=346241182)])
def test_other_pokes_do_not_open_group_menu(monkeypatch, event):
    async def forbidden(*args, **kwargs): pytest.fail("不能响应无关戳一戳")
    monkeypatch.setattr(menu, "open_service_navigation", forbidden)
    asyncio.run(AIServiceHandlerMixin.handle_poke(SimpleNamespace(enabled=True), event))


def test_poke_and_followup_message_have_identical_session_ids():
    notification = poke()
    reply = GroupMessageEvent(time=2, self_id=346241182, post_type="message", sub_type="normal", message_type="group", group_id=1034063784, user_id=7, message_id=123, message=Message("1"), original_message=Message("1"), raw_message="1", font=0, sender={"user_id": 7, "role": "member"})
    assert notification.get_session_id() == reply.get_session_id()


@pytest.mark.asyncio
async def test_poke_greeting_uses_stable_task_scope_and_finishes(monkeypatch, tmp_path):
    from src.services._ai import ai_service_handlers as handlers
    from src.services._ai import assistant as assistant_module
    from src.services._ai import model_requests
    from src.services import feature_catalog
    from src.services import game_records
    from src.services._memory import runtime as memory_runtime
    from src.support.model_cost import CostLedger

    notification = poke()
    task_id = handlers._stable_poke_task_id(notification)
    assert task_id == handlers._stable_poke_task_id(poke())
    assert task_id != handlers._stable_poke_task_id(
        poke(group_id=1034063785),
    )

    ledger = CostLedger(tmp_path)
    seen = []
    sent = []
    usage = SimpleNamespace(
        prompt_tokens=10,
        completion_tokens=5,
        prompt_cache_hit_tokens=None,
    )

    class Client:
        def with_options(self, **_kwargs):
            return self

    class Assistant:
        model = "deepseek-flash"
        temperature = 0.7

        def _bind_runtime_bot(self, _bot):
            return None

        def _get_client_for_model(self, _model):
            return Client()

        async def send_text(self, text, **_kwargs):
            sent.append(text)
            return {"message_id": 50}

    fake_assistant = Assistant()
    monkeypatch.setattr(
        assistant_module,
        "get_ai_assistant_manager",
        lambda: SimpleNamespace(
            get_group_server=lambda *_args, **_kwargs: fake_assistant,
        ),
    )
    monkeypatch.setattr(feature_catalog, "FEATURES", ())
    monkeypatch.setattr(feature_catalog, "feature_enabled", lambda *_args: False)
    monkeypatch.setattr(game_records, "build_recent_game_context", lambda **_kwargs: [])
    monkeypatch.setattr(
        memory_runtime,
        "build_memory_context",
        lambda *_args, **_kwargs: {"summary": "", "memories": []},
    )

    async def completion(_client, **kwargs):
        run = model_requests.current_model_run()
        assert run is not None
        run.ledger = ledger
        run.before()
        attempt = ledger.reserve(run, kwargs["model"], "poke", (10, 5))
        ledger.settle(attempt, usage)
        run.record(SimpleNamespace(usage=usage))
        seen.append((run.task_id, run.bot_id, run.group_id, run.user_id))
        return SimpleNamespace(choices=[
            SimpleNamespace(
                message=SimpleNamespace(content='{"greeting":"晚上好"}'),
            ),
        ])

    monkeypatch.setattr(model_requests, "create_completion", completion)
    service = SimpleNamespace(
        group=SimpleNamespace(
            db=SimpleNamespace(get_affinity_score=lambda **_kwargs: 0),
        ),
    )
    await handlers.AIServiceHandlerMixin._send_poke_greeting(
        service,
        notification,
        {"nickname": "群友"},
    )
    await handlers.AIServiceHandlerMixin._send_poke_greeting(
        service,
        notification,
        {"nickname": "群友"},
    )

    assert sent == ["晚上好", "晚上好"]
    assert seen == [
        (task_id, str(notification.self_id), str(notification.group_id), str(notification.user_id)),
        (task_id, str(notification.self_id), str(notification.group_id), str(notification.user_id)),
    ]
    with ledger.connection() as db:
        rows = db.execute(
            "SELECT task,bot,gid,uid,delivered FROM attempts ORDER BY at"
        ).fetchall()
    assert len(rows) == 2
    assert {tuple(row) for row in rows} == {
        (
            task_id,
            str(notification.self_id),
            str(notification.group_id),
            str(notification.user_id),
            1,
        ),
    }
