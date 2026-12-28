import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nonebot.adapters.onebot.v11 import Message

from src.services._ai.model_requests import ModelRun, task_scope
from src.services._ai import task_state
from src.support import authorization
from src.support.db import AIAssistantStateDatabase, GroupDatabase


def test_group_requirement_state_merges_attempt_steps_delivery_and_authorization(tmp_path):
    db = GroupDatabase(123, tmp_path)
    context = {
        "group_id": 123,
        "self_id": 99,
        "group_db": db,
        "_task_id": "chat:stable",
    }
    try:
        task_state.update_task_state_for_context(
            context,
            requirement="收菜并卖出",
            goal="收菜并卖出",
            status="planning",
        )
        task_state.update_task_state_for_context(
            context,
            steps=[{"name": "query_farm", "success": True}],
            rounds=1,
            tool_count=2,
            replans=1,
            recoveries={"parameter:plan_farm": 1},
            delivery={"complete": False, "sent": False},
            authorization={"state": "pending", "subject": "执行农场方案"},
        )
        state = task_state.get_task_state("chat:stable", group_db=db)
        assert state["requirement"] == "收菜并卖出"
        assert state["rounds"] == 1 and state["tool_count"] == 2
        assert state["replans"] == 1
        assert state["recoveries"] == {"parameter:plan_farm": 1}
        assert state["authorization"]["state"] == "pending"
        assert state["steps"][0]["name"] == "query_farm"

        run_state = SimpleNamespace(db=db, self_id=99, group_id=123, day=lambda: "2026-12-28")
        run = ModelRun(run_state, "normal", "收菜并卖出", task_id="chat:stable")
        run.user_id = 7
        run.requests = 1
        run.execution.rounds, run.execution.calls, run.execution.replans = 3, 4, 2
        run.finish(sent=True)
        final = task_state.get_task_state("chat:stable", group_db=db)
        assert final["status"] == "delivered"
        assert final["delivery"]["sent"] is True
        assert final["rounds"] == 3 and final["tool_count"] == 4 and final["replans"] == 2
    finally:
        db.conn.close()


def test_private_requirement_state_uses_assistant_state_database(tmp_path, monkeypatch):
    store = AIAssistantStateDatabase(tmp_path / "assistant_state.db")
    monkeypatch.setattr(task_state, "_private_store", store)
    context = {
        "_task_id": "private:stable",
        "_task_state_private": True,
        "self_id": 99,
        "group_id": 0,
    }
    task_state.update_task_state_for_context(
        context,
        requirement="私聊问题",
        goal="私聊问题",
        status="planning",
    )
    task_state.update_task_state_for_context(
        context,
        attempt_delta=1,
        steps=[{"name": "search_tools", "success": True}],
        delivery={"complete": False, "sent": False},
    )
    state = task_state.get_task_state("private:stable", private=True)
    assert state["attempts"] == 1
    assert state["steps"][0]["name"] == "search_tools"
    store.close()


def test_model_run_rebind_moves_attempts_and_defers_task_state(tmp_path):
    from src.support.model_cost import CostLedger

    ledger = CostLedger(tmp_path / "cost")
    db = GroupDatabase(123, tmp_path)
    run = ModelRun(
        SimpleNamespace(
            db=db,
            self_id=99,
            group_id=123,
            day=lambda: "2026-12-28",
        ),
        "normal",
        "改成两张",
        task_id="chat:classification",
    )
    run.user_id = 7
    run.ledger = ledger
    attempt = ledger.reserve(
        run,
        "deepseek-flash",
        "chat",
        (120, 20),
    )
    run._cost_attempt_ids.append(attempt)
    run.defer_task_state = True
    run.record_attempt_state(
        stage="chat",
        model="deepseek-flash",
        failed=False,
    )
    assert run._deferred_task_attempts == 1

    run.rebind_task_id("chat:original")
    run.defer_task_state = False
    run.finish(sent=True)
    with ledger.connection() as cost_db:
        row = cost_db.execute(
            "SELECT task, delivered FROM attempts WHERE id=?",
            (attempt,),
        ).fetchone()
    assert row["task"] == "chat:original"
    assert row["delivered"] == 1
    state = task_state.get_task_state("chat:original", group_db=db)
    assert state["attempts"] == 1
    assert state["status"] == "delivered"
    assert task_state.get_task_state("chat:classification", group_db=db) is None
    db.conn.close()


def test_authorization_confirmation_updates_requirement_state(tmp_path, monkeypatch):
    db = GroupDatabase(123, tmp_path)
    sent = []

    async def send_msg(message):
        sent.append(str(message))
        return {"message_id": 501}

    group = SimpleNamespace(
        db=db,
        send_msg=send_msg,
        delete_msg=lambda *args, **kwargs: asyncio.sleep(0),
        get_group_member_info=lambda *args, **kwargs: asyncio.sleep(0, result={"role": "admin"}),
    )
    event = SimpleNamespace(
        self_id=99,
        group_id=123,
        user_id=7,
        message_id=70,
        reply=None,
        get_message=lambda: Message("执行任务"),
    )
    execute_seen = []

    async def execute():
        execute_seen.append(task_state.get_task_state("chat:auth", group_db=db))
        return {"success": True, "delivered": True}

    try:
        with task_scope("chat:auth"):
            asyncio.run(authorization.offer(group, event, "执行任务", "待确认预览", execute))
        pending = task_state.get_task_state("chat:auth", group_db=db)
        assert pending["authorization"]["state"] == "pending"
        confirm = SimpleNamespace(
            self_id=99,
            group_id=123,
            user_id=7,
            message_id=71,
            reply=None,
            get_message=lambda: Message("确认"),
        )
        monkeypatch.setattr(authorization, "_seen", {})
        assert asyncio.run(authorization.respond(confirm, group=group))
        assert execute_seen and execute_seen[0]["status"] == "executing"
        done = task_state.get_task_state("chat:auth", group_db=db)
        assert done["status"] == "delivered"
        assert done["authorization"]["state"] == "confirmed"
        assert done["delivery"]["authorized"] is True
    finally:
        db.conn.close()


@pytest.mark.asyncio
async def test_private_continuations_reuse_task_id_across_restart_and_new_does_not(
    tmp_path,
    monkeypatch,
):
    from src.services._ai.assistant import PrivateAIAssistant
    from src.services._ai import task_context
    from src.services._ai.model_requests import task_id_for_event
    from src.services._memory import runtime as memory_runtime
    from src.services._memory.sqlite_store import SQLiteLangGraphStore

    memory_db = memory_runtime.MemoryDatabase(tmp_path / "memory.db")
    memory_store = SQLiteLangGraphStore(tmp_path / "store.db")
    private_store = AIAssistantStateDatabase(tmp_path / "assistant_state.db")
    monkeypatch.setattr(memory_runtime, "_memory_db", memory_db)
    monkeypatch.setattr(memory_runtime, "_memory_store", memory_store)
    monkeypatch.setattr(memory_runtime, "assistant_bot_id", lambda _assistant: "99")
    monkeypatch.setattr(task_state, "_private_store", private_store)

    merge_calls = []

    async def merge(_assistant, _history, text):
        merge_calls.append(text)
        if "改成两张" in text:
            return {
                "source": 101,
                "request": "把雪山图改成两张",
                "songs": [],
                "query": "",
            }
        return {}

    monkeypatch.setattr(task_context, "merge_task", merge)

    def make_assistant():
        assistant = object.__new__(PrivateAIAssistant)
        assistant.server_id = 7
        assistant.server_type = "private"
        assistant.msg_list = [{"role": "system", "content": "系统"}]
        assistant._get_runtime_bot = lambda: None
        assistant._get_service_manager = lambda: object()
        return assistant

    def private_event(message_id, text, reply=None):
        return SimpleNamespace(
            self_id=99,
            group_id=None,
            user_id=7,
            message_id=message_id,
            message_type="private",
            sender=SimpleNamespace(user_id=7, nickname="用户7", card=""),
            get_message=lambda: Message(text),
            reply=reply,
            is_tome=lambda: True,
        )

    contexts = []
    sent = []
    receipts = iter([{"message_id": value} for value in range(1001, 1011)])

    async def call_api(context):
        contexts.append(dict(context))
        return f"回复 {context['_task_id']}"

    async def send(text):
        receipt = next(receipts)
        sent.append((str(text), receipt["message_id"]))
        return receipt

    first = make_assistant()
    first.call_api = call_api
    first.send = send
    first_event = private_event(101, "画一张雪山")
    try:
        await first.reply(first_event)
        original_task_id = task_id_for_event("private", first_event)
        assert contexts[-1]["_task_id"] == original_task_id
        legacy_state = dict(task_state.get_task_state(original_task_id, private=True))
        for field in (
            "source_message_id",
            "original_requirement",
            "response_id",
            "response_ids",
        ):
            legacy_state.pop(field, None)
        private_store.upsert_requirement_state(
            original_task_id,
            legacy_state,
            1_800_000_000.0,
        )

        restarted = make_assistant()
        restarted.call_api = call_api
        restarted.send = send
        await restarted.reply(private_event(102, "改成两张"))
        assert contexts[-1]["_task_id"] == original_task_id
        assert merge_calls == ["改成两张"]
        second_response_id = [
            message_id for text, message_id in sent
            if text.startswith("回复 ")
        ][-1]
        assert task_state.get_task_state(
            original_task_id,
            private=True,
        )["response_ids"] == [second_response_id]

        quoted = private_event(
            103,
            "再来一版",
            reply=SimpleNamespace(
                message_id=second_response_id,
                message=Message("回复 原任务"),
            ),
        )
        quoted_restart = make_assistant()
        quoted_restart.call_api = call_api
        quoted_restart.send = send
        await quoted_restart.reply(quoted)
        assert contexts[-1]["_task_id"] == original_task_id
        assert merge_calls == ["改成两张"]

        new_event = private_event(104, "查一下明天天气")
        await quoted_restart.reply(new_event)
        assert contexts[-1]["_task_id"] == task_id_for_event("private", new_event)
        assert contexts[-1]["_task_id"] != original_task_id

        state = task_state.get_task_state(original_task_id, private=True)
        assert state["source_message_id"] == 101
        assert state["original_requirement"] == "画一张雪山"
        third_response_id = [
            message_id for text, message_id in sent
            if text.startswith("回复 ")
        ][2]
        assert state["response_ids"] == [second_response_id, third_response_id]
        assert task_state.get_task_state(
            task_id_for_event("private", private_event(102, "改成两张")),
            private=True,
        ) is None
    finally:
        memory_db.close()
        memory_store.close()
        private_store.close()
