import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))


def test_group_context_factory_isolated_by_group_and_bot(monkeypatch):
    import src.support.group as group_module

    class DummyContext:
        def __init__(self, group_id, *, gateway=None, storage=None):
            self.group_id = group_id
            self.gateway = gateway

    monkeypatch.setattr(group_module, "GroupContext", DummyContext)
    factory = group_module.GroupContextFactory()
    first = factory.get_group(123, self_id=10001)
    second = factory.get_group(123, self_id=20002)
    unscoped = factory.get_group(123)

    assert first is not second and second is not unscoped
    assert first.gateway._preferred_self_id == "10001"
    assert second.gateway._preferred_self_id == "20002"
    assert unscoped.gateway._preferred_self_id is None
    assert factory.get_group(123, self_id=10001) is first
    # 创建另一个机器人、再取无作用域上下文，都不能改写已有 gateway。
    assert first.gateway._preferred_self_id == "10001"
    assert second.gateway._preferred_self_id == "20002"


def test_service_manager_instantiates_service_per_bot(monkeypatch):
    import src.services.registry as registry_module
    from src.support.core import Services

    class DummyService:
        def __init__(self, group):
            self.group = group

    manager = registry_module.ServiceManager.__new__(registry_module.ServiceManager)
    manager.groups = {}
    manager.services = {}
    manager.service_commands = {}
    manager._service_classes = {Services.AI: DummyService}
    contexts = {}

    def get_group(group_id, *, self_id=None):
        key = (group_id, str(self_id) if self_id is not None else None)
        return contexts.setdefault(
            key,
            SimpleNamespace(group_id=group_id, self_id=self_id),
        )

    monkeypatch.setattr(registry_module.group_context_factory, "get_group", get_group)
    import asyncio

    first = asyncio.run(manager.get_service(123, Services.AI, self_id=10001))
    second = asyncio.run(manager.get_service(123, Services.AI, self_id=20002))
    again = asyncio.run(manager.get_service(123, Services.AI, self_id=10001))
    unscoped = asyncio.run(manager.get_service(123, Services.AI))

    assert first is again
    assert first is not second and second is not unscoped
    assert first.group.self_id == 10001
    assert second.group.self_id == 20002
    assert unscoped.group.self_id is None
    assert len(manager.services[Services.AI]) == 3


def test_ai_assistant_manager_isolates_group_and_private_instances(monkeypatch, tmp_path):
    import src.services._ai.assistant as assistant_module

    class FakeGroup:
        def __init__(self, group_id, data_path, bot_self_id=None):
            self.server_id = group_id
            self.server_type = "group"
            self.bot_self_id = str(bot_self_id or "")
            self.msg_list = []

    class FakePrivate:
        def __init__(self, user_id, data_path, bot_self_id=None):
            self.server_id = user_id
            self.server_type = "private"
            self.bot_self_id = str(bot_self_id or "")
            self.msg_list = []

    monkeypatch.setattr(assistant_module, "GroupAIAssistant", FakeGroup)
    monkeypatch.setattr(assistant_module, "PrivateAIAssistant", FakePrivate)
    manager = assistant_module.AIAssistantManager.__new__(assistant_module.AIAssistantManager)
    manager._data_path = tmp_path
    manager.group_dict = {}
    manager.user_dict = {}

    g1 = manager.get_group_server(123, 10001)
    g2 = manager.get_group_server(123, 20002)
    p1 = manager.get_private_server(7, 10001)
    p2 = manager.get_private_server(7, 20002)

    assert g1 is manager.get_group_server(123, "10001")
    assert p1 is manager.get_private_server(7, 10001)
    assert g1 is not g2 and g1.bot_self_id == "10001" and g2.bot_self_id == "20002"
    assert p1 is not p2 and p1.bot_self_id == "10001" and p2.bot_self_id == "20002"
    g1.msg_list.append("bot-a")
    g2.msg_list.append("bot-b")
    assert g1.msg_list == ["bot-a"] and g2.msg_list == ["bot-b"]


def test_runtime_bot_lookup_prefers_assigned_self_id(monkeypatch):
    import nonebot
    from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
    from src.services._memory.runtime import assistant_bot_id

    class DummyAssistant(AIAssistantDialogRuntimeMixin):
        def __init__(self):
            self.bot_self_id = "20002"
            self._runtime_bot_self_id = "20002"
            self._runtime_bot = None

    bot_a = SimpleNamespace(self_id="10001")
    bot_b = SimpleNamespace(self_id="20002")
    monkeypatch.setattr(nonebot, "get_bots", lambda: {"10001": bot_a, "20002": bot_b})
    assistant = DummyAssistant()

    assert assistant._get_runtime_bot() is bot_b
    assert assistant_bot_id(assistant) == "20002"


@pytest.mark.asyncio
async def test_two_bots_process_same_group_concurrently_without_crossing(
    tmp_path, monkeypatch,
):
    import asyncio

    import nonebot
    from nonebot.adapters.onebot.v11 import (
        GroupMessageEvent,
        Message,
        PrivateMessageEvent,
    )

    from src.services._ai import assistant as assistant_module
    from src.services._ai import conversation_state as conversation_state_module
    from src.services._memory import runtime as memory_runtime
    from src.support import group as group_module

    monkeypatch.setattr(
        assistant_module.AIAssistant,
        "_load_config",
        lambda self: {
            "current_character": "雪豹",
            "custom_characters": [],
            "black_list": [],
        },
    )
    monkeypatch.setattr(assistant_module.AIAssistant, "_init_client", lambda self: None)
    monkeypatch.setattr(
        assistant_module.AIAssistant, "_update_speech_generator", lambda self: None,
    )

    manager = assistant_module.AIAssistantManager.__new__(assistant_module.AIAssistantManager)
    manager._data_path = tmp_path / "ai_assistant"
    manager._data_path.mkdir(parents=True, exist_ok=True)
    manager.group_dict = {}
    manager.user_dict = {}
    monkeypatch.setattr(assistant_module, "_shared_ai_manager", manager)

    memory_db = memory_runtime.MemoryDatabase(tmp_path / "memory.db")
    monkeypatch.setattr(memory_runtime, "_memory_db", memory_db)
    monkeypatch.setattr(conversation_state_module, "_states", {})

    real_group_database = group_module.GroupDatabase
    real_group_storage = group_module.GroupStorage
    monkeypatch.setattr(
        group_module,
        "GroupDatabase",
        lambda group_id: real_group_database(group_id, data_root=tmp_path / "groups"),
    )
    monkeypatch.setattr(
        group_module,
        "GroupStorage",
        lambda: real_group_storage(tmp_path / "group_storage"),
    )
    factory = group_module.GroupContextFactory()

    bots = {}
    send_barrier = asyncio.Barrier(2)

    class FakeBot:
        def __init__(self, self_id):
            self.self_id = self_id
            self.sent = []

        async def send_group_msg(self, *, group_id, message):
            self.sent.append((group_id, message.extract_plain_text()))
            await send_barrier.wait()
            return {"message_id": self.self_id}

    bots = {10001: FakeBot(10001), 20002: FakeBot(20002)}
    monkeypatch.setattr(
        nonebot,
        "get_bots",
        lambda: {str(key): value for key, value in bots.items()},
    )

    contexts = {}
    try:
        start_barrier = asyncio.Barrier(2)

        def group_event(self_id, text):
            return GroupMessageEvent(
                time=0,
                self_id=self_id,
                post_type="message",
                message_type="group",
                sub_type="normal",
                user_id=7,
                group_id=123,
                message_id=501,
                message=Message(text),
                raw_message=text,
                font=0,
                sender={"user_id": 7, "nickname": "群友", "card": "成员"},
            )

        def private_event(self_id, text):
            return PrivateMessageEvent(
                time=0,
                self_id=self_id,
                post_type="message",
                message_type="private",
                sub_type="friend",
                user_id=7,
                message_id=701,
                message=Message(text),
                raw_message=text,
                font=0,
                sender={"user_id": 7, "nickname": "私聊用户"},
            )

        async def handle(self_id, group_text, private_text):
            context = factory.get_group(123, self_id=self_id)
            contexts[self_id] = context
            incoming = group_event(self_id, group_text)
            assistant = manager.get_client(incoming)
            private = manager.get_client(private_event(self_id, private_text))
            state = conversation_state_module.get_conversation_state(
                context.group, self_id,
            )
            assistant._bind_runtime_bot(bots[self_id])
            assistant.add_message({
                "role": "user",
                "content": f"请求-{self_id}",
            })

            await start_barrier.wait()
            record = state.observe(incoming)
            receipt = await context.send_msg(f"回复-{self_id}")
            await asyncio.to_thread(
                private._persist_private_turn,
                "user",
                private_text,
                701,
            )
            return record, receipt

        records = await asyncio.gather(
            handle(10001, "群消息-10001", "私聊-10001"),
            handle(20002, "群消息-20002", "私聊-20002"),
        )

        assert [record["text"] for record, _ in records] == [
            "群消息-10001",
            "群消息-20002",
        ]
        assert bots[10001].sent == [(123, "回复-10001")]
        assert bots[20002].sent == [(123, "回复-20002")]
        assert contexts[10001].group.self_id == 10001
        assert contexts[20002].group.self_id == 20002

        group_a = manager.get_group_server(123, 10001)
        group_b = manager.get_group_server(123, 20002)
        content_a = [str(item.get("content") or "") for item in group_a.msg_list]
        content_b = [str(item.get("content") or "") for item in group_b.msg_list]
        assert any("请求-10001" in text for text in content_a)
        assert any("回复-10001" in text for text in content_a)
        assert any("请求-20002" in text for text in content_b)
        assert any("回复-20002" in text for text in content_b)
        assert all("20002" not in text for text in content_a)
        assert all("10001" not in text for text in content_b)

        state_a = conversation_state_module.get_conversation_state(
            contexts[10001].group, 10001,
        )
        state_b = conversation_state_module.get_conversation_state(
            contexts[20002].group, 20002,
        )
        assert [item["text"] for item in state_a.recent] == ["群消息-10001"]
        assert [item["text"] for item in state_b.recent] == ["群消息-20002"]
        assert [
            item["text"] for item in contexts[10001].db.get_service_state_entry(
                "ai", "conversation", "10001:recent",
            )
        ] == ["群消息-10001"]
        assert [
            item["text"] for item in contexts[20002].db.get_service_state_entry(
                "ai", "conversation", "20002:recent",
            )
        ] == ["群消息-20002"]

        private_a = manager.get_private_server(7, 10001)
        private_b = manager.get_private_server(7, 20002)
        await asyncio.gather(
            asyncio.to_thread(private_a._restore_private_history),
            asyncio.to_thread(private_b._restore_private_history),
        )
        assert [item["content"] for item in private_a.msg_list if item["role"] == "user"] == [
            "私聊-10001",
        ]
        assert [item["content"] for item in private_b.msg_list if item["role"] == "user"] == [
            "私聊-20002",
        ]
        private_a.clear_private_history()
        assert memory_db.recent_turns("10001", "private", "7") == []
        assert [
            item["text"]
            for item in memory_db.recent_turns("20002", "private", "7")
            if item["role"] == "user"
        ] == ["私聊-20002"]
    finally:
        for context in contexts.values():
            context.db.conn.close()
        memory_db.close()
