from src.services._ai.context_retrieval import (
    build_private_retrieval_manifest,
    build_retrieval_manifest,
)
from src.services._ai import task_state
from src.support.db import AIAssistantStateDatabase, GroupDatabase


def test_group_requirement_states_are_scoped_read_only_and_hide_terminal(tmp_path):
    db = GroupDatabase(123, tmp_path)
    try:
        task_state.update_task_state(
            "task-live",
            context={"group_db": db},
            bot_id="99",
            group_id=123,
            user_id=7,
            requirement="画一幅雪山日出",
            goal="生成图片",
            status="executing",
            authorization={"state": "confirmed"},
        )
        task_state.update_task_state(
            "task-other-user",
            context={"group_db": db},
            bot_id="99",
            group_id=123,
            user_id=8,
            requirement="别人的需求",
            status="executing",
        )
        task_state.update_task_state(
            "task-done",
            context={"group_db": db},
            bot_id="99",
            group_id=123,
            user_id=7,
            requirement="已经完成",
            status="delivered",
            delivery={"complete": True},
        )

        states = task_state.recent_task_states(
            group_db=db,
            bot_id=99,
            group_id=123,
            user_id=7,
        )
        assert [item["task_id"] for item in states] == ["task-live"]
        assert states[0]["status"] == "executing"
        assert states[0]["requirement"] == "画一幅雪山日出"
        assert states[0]["authorization"] == "confirmed"
        assert states[0]["delivery_complete"] is False

        manifest = build_retrieval_manifest(
            None,
            requirement_states=states,
        )
        assert manifest["requirement_states"] == states
        assert task_state.get_task_state("task-live", group_db=db)["status"] == "executing"
    finally:
        db.conn.close()


def test_private_requirement_states_are_isolated_by_bot_and_user(tmp_path, monkeypatch):
    store = AIAssistantStateDatabase(tmp_path / "assistant_state.db")
    monkeypatch.setattr(task_state, "_private_store", store)
    try:
        task_state.update_task_state(
            "private-live",
            private=True,
            bot_id="99",
            group_id=0,
            user_id=7,
            requirement="继续刚才的事",
            status="waiting_input",
        )
        task_state.update_task_state(
            "private-other",
            private=True,
            bot_id="99",
            group_id=0,
            user_id=8,
            requirement="别人的私聊",
            status="waiting_input",
        )

        states = task_state.recent_task_states(
            private=True,
            bot_id=99,
            user_id=7,
        )
        assert [item["task_id"] for item in states] == ["private-live"]
        manifest = build_private_retrieval_manifest(
            [],
            requirement_states=states,
        )
        assert manifest["requirement_states"] == states
    finally:
        store.close()
