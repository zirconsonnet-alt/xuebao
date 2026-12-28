"""架构重构补充回归：费用模拟质量、记忆生命周期、表情语境与狼人杀脱敏复盘。"""

import asyncio
import base64
import io
from datetime import datetime, timedelta
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment
from PIL import Image

from src.services._ai.model_requests import ModelRun, create_completion, model_run
from src.services._memory import runtime
from src.services._memory.sqlite_store import SQLiteLangGraphStore
from src.support.db import GroupDatabase
from src.support.model_cost import CostLedger
from src.support.timezone import BOT_TIMEZONE


def _png(color="red"):
    stream = io.BytesIO()
    Image.new("RGB", (24, 24), color).save(stream, format="PNG")
    return stream.getvalue()


def test_simulation_report_tracks_affected_saved_unknown_and_false_blocks(tmp_path, monkeypatch):
    monkeypatch.delenv("XUEBAO_BUDGET_ENFORCE", raising=False)
    monkeypatch.setenv("XUEBAO_BUDGET_UID", ".01")
    ledger = CostLedger(tmp_path)
    when = datetime(2026, 12, 26, 9, tzinfo=BOT_TIMEZONE)
    state = NS(self_id=9, group_id=2)

    def run_for():
        run = ModelRun(state, "normal")
        run.user_id = 7
        return run

    unknown_run = run_for()
    unknown = ledger.reserve(unknown_run, "external-model", "simple", (100, 10), when=when)
    ledger.settle(unknown, None)
    assert ledger.report(when)["mode"] == "模拟"

    first = ledger.reserve(run_for(), "deepseek-flash", "simple", (1000, 100), when=when)
    ledger.settle(first, NS(prompt_tokens=1000, completion_tokens=100, prompt_cache_hit_tokens=None))

    second_run = run_for()
    second = ledger.reserve(second_run, "deepseek-flash", "simple", (2000, 1000), when=when)
    assert second_run.budget_level == 0
    # 未知供应商调用也占保守预留，因此第二笔已知费用累计后进入 90% 档。
    assert second_run.budget_flags.get("uid") == 90
    ledger.settle(second, NS(prompt_tokens=2000, completion_tokens=1000, prompt_cache_hit_tokens=None))

    third_run = run_for()
    third = ledger.reserve(third_run, "deepseek-flash", "simple", (2000, 1000), when=when)
    assert third_run.budget_flags.get("uid") == 100
    ledger.settle(third, NS(prompt_tokens=2000, completion_tokens=1000, prompt_cache_hit_tokens=None))
    third_run.execution.calls = 2
    ledger.finish(third_run, True)

    same_day = ledger.report(when)
    simulation = same_day["simulation"]
    assert simulation["window"]["start"] == "2026-12-26"
    assert simulation["window"]["required_days"] == 7
    assert simulation["window"]["elapsed_days"] == 0
    assert simulation["window"]["complete"] is False
    totals = simulation["totals"]
    assert totals["calls"] == 4
    assert totals["affected_calls"] == 2
    assert totals["blocked_calls"] == 1
    assert totals["possible_false_blocks"] == 1
    assert totals["unknown_calls"] == 1
    assert totals["levels"]["70"] == 2 and totals["levels"]["90"] == 2
    assert totals["levels"]["100"] == 1
    assert totals["estimate_saved_cny"] == pytest.approx(0.006)
    assert totals["possible_false_block_cny"] == pytest.approx(0.006)
    assert simulation["cost_distribution"]["tasks"] == 4
    assert simulation["false_block_risk"]["calls"] == 1
    assert simulation["days"][0]["elapsed"] is False
    assert simulation["days"][0]["affected_calls"] == 2
    quality = same_day["quality"]["today"]
    assert quality["delivered_tasks"] == 1
    assert quality["unknown"] == 1
    assert quality["cost_per_delivered"] == pytest.approx(0.0134)
    next_day = ledger.report(when + timedelta(days=1))
    assert next_day["simulation"]["window"]["elapsed_days"] == 1
    assert next_day["simulation"]["days"][0]["elapsed"] is True
    complete = ledger.report(when + timedelta(days=8))["simulation"]["window"]
    assert complete["complete"] is True and complete["elapsed_days"] == 7


@pytest.mark.asyncio
async def test_vision_reserve_counts_image_input_and_keeps_it_without_usage(tmp_path, monkeypatch):
    from src.services._vision import describe_api as module
    from src.services._vision.describe_api import VisionDescribeApiMixin
    from src.support.model_cost import flash_cost

    monkeypatch.setenv(
        "XUEBAO_PRICE_HOLIDAYS",
        datetime.now(BOT_TIMEZONE).date().isoformat(),
    )
    monkeypatch.delenv("XUEBAO_BUDGET_ENFORCE", raising=False)
    response = NS(
        status=200,
        json=AsyncMock(return_value={
            "choices": [{"message": {"content": "图里是雪"}}],
        }),
    )

    class ResponseContext:
        async def __aenter__(self):
            return response

        async def __aexit__(self, *_args):
            return None

    class Session:
        posted = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def post(self, *_args, **_kwargs):
            self.posted += 1
            return ResponseContext()

    session = Session()
    monkeypatch.setattr(module.aiohttp, "ClientSession", lambda: session)
    async def candidates(*_args, **_kwargs):
        return ["deepseek-flash"]

    monkeypatch.setattr(module, "ensure_candidates", candidates)
    monkeypatch.setattr(module, "has_upstream_for_model", lambda _model: True)
    monkeypatch.setattr(
        module,
        "get_upstream_context",
        lambda _model: NS(base_url="https://vision.invalid", headers={}),
    )
    monkeypatch.setattr(
        module,
        "estimate_call",
        lambda *_args, **_kwargs: {"timeout": 5},
    )
    monkeypatch.setattr(module, "record_call", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(module, "mark_model_result", lambda *_args, **_kwargs: None)

    content = [
        {"type": "text", "text": "描述这张图"},
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64," + "A" * 4096},
        },
    ]
    expected_input, media_count = VisionDescribeApiMixin._estimate_vision_input_tokens(content)
    assert media_count == 1
    assert 1024 <= expected_input < 1500

    ledger = CostLedger(tmp_path)
    run = ModelRun(None, "image_understanding", task_id="vision:stable")
    run.bot_id, run.group_id, run.user_id = "99", "123", "7"
    run.ledger = ledger
    with model_run(run):
        result = await VisionDescribeApiMixin()._request_vision(
            task_type="image_understanding",
            content=content,
            max_tokens=300,
            cold_start=10,
            maximum=30,
            error_prefix="图片识别失败",
        )
    assert result == "图里是雪" and session.posted == 1
    with ledger.connection() as db:
        row = db.execute(
            "SELECT reserve,amount,status,flow,bot,gid,uid,task FROM attempts"
        ).fetchone()
    assert row["reserve"] == flash_cost(expected_input, 300, 0, 1)
    assert row["amount"] is None and row["status"] == "returned"
    assert tuple(row)[3:] == (
        "image_understanding", "99", "123", "7", "vision:stable",
    )


@pytest.mark.asyncio
async def test_vision_budget_blocks_before_post_with_conservative_input_reserve(
    tmp_path,
    monkeypatch,
):
    from src.services._vision import describe_api as module
    from src.services._vision.describe_api import VisionDescribeApiMixin
    from src.support.model_cost import BudgetExceeded

    monkeypatch.setenv(
        "XUEBAO_PRICE_HOLIDAYS",
        datetime.now(BOT_TIMEZONE).date().isoformat(),
    )
    monkeypatch.setenv("XUEBAO_BUDGET_ENFORCE", "1")
    monkeypatch.setenv("XUEBAO_BUDGET_IMAGE_UNDERSTANDING", ".0015")
    posted = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def post(self, *_args, **_kwargs):
            posted.append(True)
            raise AssertionError("预算不足时不应发出视觉请求")

    monkeypatch.setattr(module.aiohttp, "ClientSession", Session)
    async def candidates(*_args, **_kwargs):
        return ["deepseek-flash"]

    monkeypatch.setattr(module, "ensure_candidates", candidates)
    monkeypatch.setattr(module, "has_upstream_for_model", lambda _model: True)
    monkeypatch.setattr(
        module,
        "get_upstream_context",
        lambda _model: NS(base_url="https://vision.invalid", headers={}),
    )
    monkeypatch.setattr(
        module,
        "estimate_call",
        lambda *_args, **_kwargs: {"timeout": 5},
    )
    monkeypatch.setattr(module, "record_call", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(module, "mark_model_result", lambda *_args, **_kwargs: None)

    ledger = CostLedger(tmp_path)
    run = ModelRun(None, "image_understanding", task_id="vision:blocked")
    run.bot_id, run.group_id, run.user_id = "99", "123", "7"
    run.ledger = ledger
    with model_run(run):
        with pytest.raises(BudgetExceeded):
            await VisionDescribeApiMixin()._request_vision(
                task_type="image_understanding",
                content=[
                    {"type": "text", "text": "描述"},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64," + "A" * 4096},
                    },
                ],
                max_tokens=300,
                cold_start=10,
                maximum=30,
                error_prefix="图片识别失败",
            )
    assert posted == []


@pytest.mark.asyncio
@pytest.mark.parametrize(("level", "expected"), [(0, 512), (70, 320), (90, 256)])
async def test_budget_level_caps_completion_tokens(level, expected, tmp_path):
    ledger = CostLedger(tmp_path)
    run = ModelRun(None, "normal")
    run.ledger = ledger

    def fake_reserve(*args, **kwargs):
        run.budget_level = level
        return None

    ledger.reserve = fake_reserve
    captured = {}

    def create(**kwargs):
        captured.update(kwargs)
        return NS(usage=None, id="x")

    client = NS(chat=NS(completions=NS(create=create)))
    with model_run(run):
        await create_completion(client, model="deepseek-flash")
    assert captured["max_tokens"] == expected


def test_memory_summary_lifecycle_expiry_and_extension(tmp_path, monkeypatch):
    database = runtime.MemoryDatabase(tmp_path / "memory.db")
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    monkeypatch.setattr(runtime, "_memory_db", database)
    monkeypatch.setattr(runtime, "_memory_store", store)
    now = datetime(2026, 12, 27, 12, tzinfo=BOT_TIMEZONE)
    try:
        database.save_summary("99", "group", "123:7", "临时话题：周末计划还没定，回头再聊", "10", now=now)
        stored = database.get_summary("99", "group", "123:7", now=now + timedelta(days=6))
        assert stored["importance"] == "temporary"
        assert database.get_summary("99", "group", "123:7", now=now + timedelta(days=8)) == {}
        database.save_summary("99", "group", "123:7", "临时话题：周末计划还没定，回头再聊", "10",
                              now=now + timedelta(days=3))
        assert database.get_summary("99", "group", "123:7", now=now + timedelta(days=9))

        database.save_summary("99", "group", "123:8", "一起讨论过钢琴练习方法", "10", now=now)
        assert database.get_summary("99", "group", "123:8", now=now + timedelta(days=89))
        assert database.get_summary("99", "group", "123:8", now=now + timedelta(days=91)) == {}

        database.save_summary("99", "group", "123:9", "重要约定：每年纪念日一起听音乐会", "10", now=now)
        important = database.get_summary("99", "group", "123:9", now=now + timedelta(days=500))
        assert important["importance"] == "important" and important["expires_at"] == ""
        database.save_summary("99", "group", "123:9", "", "", now=now)
        assert database.get_summary("99", "group", "123:9", now=now + timedelta(days=1)) == {}
    finally:
        database.close()
        store.close()


@pytest.mark.asyncio
async def test_memory_correction_forget_block_and_quality(tmp_path, monkeypatch):
    database = runtime.MemoryDatabase(tmp_path / "memory.db")
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    monkeypatch.setattr(runtime, "_memory_db", database)
    monkeypatch.setattr(runtime, "_memory_store", store)
    db = GroupDatabase(123, tmp_path)
    context = dict(group_id=123, user_id=7, self_id=99, message_id=100, group_db=db)
    try:
        remembered = await runtime.remember_memory("我喜欢晚上听钢琴", "preference", 7, context)
        assert remembered["success"] and remembered["data"]["confidence"] == "explicit"
        key = remembered["data"]["memory_id"]
        updated = await runtime.update_memory(key, "我喜欢晚上听弦乐", context)
        assert updated["success"] and updated["data"]["corrected"] is True
        assert "我喜欢晚上听钢琴" in updated["data"]["previous_contents"]
        searched = await runtime.search_memories("弦乐", 5, context)
        contents = [row["content"] for row in searched["data"]["results"]]
        assert any("弦乐" in content for content in contents)
        assert all("钢琴" not in content for content in contents)
        forgotten = await runtime.forget_memory(key, context)
        assert forgotten["success"]
        assert not (await runtime.search_memories("弦乐", 5, context))["data"]["results"]
        again = await runtime.remember_memory("我喜欢晚上听弦乐", "preference", 7, context)
        assert not again["success"] and "禁止" in again["message"]
        marker = runtime.block_key(99, 7, "我喜欢晚上听弦乐")
        assert db.get_service_state_entry("ai", "do_not_learn", marker) is True
        totals = database.quality_report(days=3650)["totals"]
        assert totals["formation"] == 1
        assert totals["correction"] == 1
        assert totals["forget"] == 1
        assert totals["retrieval"] >= 2
        assert totals["retrieval_hit"] >= 1
        assert totals["rejection"] >= 1
    finally:
        db.conn.close()
        database.close()
        store.close()


@pytest.mark.asyncio
async def test_shared_preference_is_explicit_scoped_and_revocable(tmp_path, monkeypatch):
    from src.services._memory import controls
    groups = {
        gid: NS(db=GroupDatabase(gid, tmp_path),
                gateway=NS(get_group_member_info=AsyncMock(return_value={"role": "member", "user_id": 7})),
                send_msg=AsyncMock())
        for gid in (21, 22, 23)
    }
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    summaries = runtime.MemoryDatabase(tmp_path / "memory.db")
    monkeypatch.setattr(runtime, "_memory_store", store)
    monkeypatch.setattr(runtime, "_memory_db", summaries)
    manager = NS(get_group=lambda gid, **kw: groups[gid])
    event = NS(self_id=9, group_id=21, user_id=7)
    approvals, details = [], []

    async def capture(group, ev, subject, detail, execute):
        approvals.append(execute)
        details.append(detail)

    monkeypatch.setattr(controls, "offer", capture)

    def read(gid, uid=7):
        state = NS(db=groups[gid].db, group_id=gid)
        assistant = NS(self_id=9, server_type="group", server_id=gid, _conversation_state=state)
        return runtime.build_memory_context(assistant, "随便聊聊", user_id=uid)["memories"]

    try:
        assert await controls.control(manager, event, Mock(), "本群和群22共用偏好 喜欢安静一点的音乐")
        assert not read(22)
        assert "不共享其他记忆" in details[-1]
        await approvals.pop()()
        assert any("喜欢安静一点的音乐" in str(item) for item in read(21))
        assert any("喜欢安静一点的音乐" in str(item) for item in read(22))
        assert not read(23) and not read(21, 8)
        count = len(approvals)
        assert await controls.control(manager, event, Mock(), "本群和群22共用偏好 我的手机号是13800138000")
        assert len(approvals) == count
        assert "敏感" in groups[21].send_msg.await_args.args[0]
        event.group_id = 22
        assert await controls.control(manager, event, Mock(), "撤销本群和群21的共用偏好")
        await approvals.pop()()
        assert not read(21) and not read(22)
    finally:
        summaries.close()
        store.close()
        for group in groups.values():
            group.db.conn.close()


@pytest.mark.asyncio
async def test_meme_context_semantics_pure_policy_and_refusals(tmp_path, monkeypatch):
    from src.services._meme_library import automatic
    from src.services._meme_library.store import MemeLibraryStore
    from src.support import authorization
    from src.support.core import Services

    library = MemeLibraryStore(tmp_path, 123)
    data = {}
    group = NS(group_id=123, db=GroupDatabase(123, tmp_path), send_msg=AsyncMock(),
               get_group_member_info=AsyncMock(return_value={"role": "admin", "user_id": 8}))
    service = NS(
        library=library,
        group=NS(group_id=123),
        enabled=True,
        get_state_entry=lambda scope, key: data.get((scope, key)),
        put_state_entry=lambda scope, key, value: data.update({(scope, key): value}),
        _send_library_item=AsyncMock(return_value={"message_id": 5}),
    )
    monkeypatch.setattr(automatic, "classify", AsyncMock(return_value={"caption": "开心大笑", "reaction": "大笑"}))
    data["automation", "collect"] = True
    url = "data:image/png;base64," + base64.b64encode(_png()).decode()
    try:
        await automatic.collect(service, None, 7, url)
        item = library.get(1)
        assert item.usage_context["emotions"] == ["大笑"]
        assert item.usage_context["confidence"] == "low"
        assert "视觉分类" in item.usage_context["sources"]
        updated = library.update_usage_context(item.id, {
            "avoid": ["严肃场合"],
            "group_meaning": [{"label": "本群专属调侃", "source": "成员说明", "confidence": "low"}],
        })
        assert "严肃场合" in updated.usage_context["avoid"]
        assert any(entry["label"] == "本群专属调侃" for entry in updated.usage_context["group_meaning"])
        assert "大笑" in updated.usage_context["emotions"]

        event = NS(group_id=123, user_id=8, self_id=9,
                   original_message=Message(MessageSegment.image(url)),
                   get_message=lambda m=Message(MessageSegment.image(url)): m)
        manager = NS(_service_classes={Services.Meme: object()},
                     get_group=lambda gid, **kw: group,
                     get_service=AsyncMock(return_value=service))
        context = dict(event=event, group_db=group.db, message="哈哈哈哈", service_manager=manager)
        assert automatic.can_send_only(context, "哈哈，真逗")
        assert not automatic.can_send_only(dict(context, message="帮我查一下农场"), "正在处理")
        assert not automatic.can_send_only(dict(context, message="给我来张表情"), "好的")
        assert not automatic.can_send_only(context, "当然可以？")
        plan = await automatic.choose(context, "哈哈，真逗")
        assert plan is not None and plan[1].id == item.id and plan[2] == "大笑"
        data[("automation", "previous")] = False
        data.pop(("last_sent", item.sha256), None)
        avoiding = dict(context, message="哈哈哈哈，严肃场合不适用")
        assert await automatic.choose(avoiding, "哈哈") is None
        data[("automation", "previous")] = False
        data.pop(("last_sent", item.sha256), None)
        data[("automation", f"refuse:8:{item.sha256}")] = True
        assert await automatic.choose(context, "哈哈") is None
        other = dict(context, event=NS(group_id=123, user_id=10, self_id=9))
        assert await automatic.choose(other, "哈哈") is not None
        data.pop(("automation", f"refuse:8:{item.sha256}"), None)
        data[("automation", "previous")] = False
        data.pop(("last_sent", item.sha256), None)
        receipt = await automatic.send_chosen(context, *plan, only=True)
        assert receipt == {"message_id": 5}
        assert data[("automation", "previous")] is True
        assert ("automation", "last_item") not in data
        assert ("automation", "last_item:8") not in data
        assert ("last_sent", item.sha256) in data
        assert library.get(item.id).usage_context["last_used_at"] > 0
        assert await automatic.choose(other, "哈哈") is None

        approvals = []

        async def capture(group_obj, ev, subject, detail, execute):
            approvals.append((detail, execute))

        monkeypatch.setattr(authorization, "offer", capture)
        assert await automatic.control(manager, event, Mock(), "别给我发这张表情")
        detail, execute = approvals.pop()
        assert "以后不再自动给你发这张表情" in detail
        assert data.get(("automation", f"refuse:8:{item.sha256}")) is not True
        result = await execute()
        assert "已设置" in result["message"]
        assert data[("automation", f"refuse:8:{item.sha256}")] is True
        assert library.get(item.id) is not None

        command_event = NS(group_id=123, user_id=10, self_id=9,
                           original_message=Message(MessageSegment.image(url)),
                           get_message=lambda m=Message(MessageSegment.image(url)): m)
        assert await automatic.control(manager, command_event, Mock(), "本群禁用这张表情")
        detail, execute = approvals.pop()
        assert "禁用" in detail
        result = await execute()
        assert "禁用" in result["message"]
        assert data[("blocked_digest", item.sha256)] is True
        data[("automation", "previous")] = False
        data.pop(("last_sent", item.sha256), None)
        assert await automatic.choose(dict(context, event=NS(group_id=123, user_id=11, self_id=9),
                                           message="哈哈"), "哈哈") is None
    finally:
        group.db.conn.close()
        library.conn.close()


def test_partial_media_delivery_only_supplements_missing_text():
    from src.support.tool_delivery import capture_delivery, outstanding_answer, record_delivery

    with capture_delivery() as deliveries:
        record_delivery({"message_id": 1}, message=Message(MessageSegment.image("tmp.png")))
        failed = {"success": False, "message": "文字发送失败", "delivery": deliveries}
    text = outstanding_answer(failed)
    assert "图片已发出" in text and "但文字发送失败" in text
    assert not hasattr(__import__("src.services._ai.tool_backends", fromlist=["ToolBackendMixin"]).ToolBackendMixin, "_outstanding_answers")

    with capture_delivery() as media_only:
        record_delivery({"message_id": 2}, message=Message(MessageSegment.image("tmp.png")))
        ok = {"success": True, "message": "执行成功", "delivery": media_only}
    assert "没有可核实" in outstanding_answer(ok)


def test_werewolf_replay_is_desensitized_isolated_and_audited():
    from src.vendors.nonebot_plugin_werewolf.enum import Kind, Phase, Role
    from src.vendors.nonebot_plugin_werewolf.game_context import GameContext
    from src.vendors.nonebot_plugin_werewolf.replay import build_replay, public_report

    definitions = [("张三", Role.VILLAGER), ("李四", Role.SEER), ("王五", Role.WEREWOLF), ("赵六", Role.WEREWOLF)]
    players = [
        NS(id=index + 1, seat=index + 1, name=name, role=role, dead=False, is_ai=index >= 2,
           kind=Kind.WEREWOLF if role == Role.WEREWOLF else Kind.VILLAGER)
        for index, (name, role) in enumerate(definitions)
    ]
    manager = NS(all_players=players)
    context = GameContext()
    for player in players:
        context.register(player, "角色规则")
    context.observe_public("------🙀🙀🙀第1天🙀🙀🙀------\n新一轮", phase=Phase.MORNING, manager=manager)
    context.observe_public("张三：我是雪豹村民，今天投3号。", phase=Phase.MORNING, manager=manager)
    context.observe_private(players[1].id, "🔮 王五是狼人", phase=Phase.NIGHT)
    context.observe_private(players[2].id, "队友：今晚刀张三 QQ 123456789", kind="wolf_chat", phase=Phase.NIGHT)
    context.observe_private(players[3].id, "队友：今晚刀张三 QQ 123456789", kind="wolf_chat", phase=Phase.NIGHT)
    context.record_action(players[0].id, Phase.DAY, "我投3", "executed",
                          outcome="目标=玩家3;目标已出局=True", target_name="王五")
    context.record_action(players[2].id, Phase.DAY, "建议投1", "suggested", visibility="wolf_team")

    replay = build_replay(context, manager)
    assert replay["audit"]["ok"] is True, replay["audit"]["issues"]
    public = public_report(replay)
    serialized = str(public)
    assert "张三" not in serialized and "李四" not in serialized and "王五" not in serialized
    assert "123456789" not in serialized
    assert "🔮" not in serialized and "今晚刀" not in serialized
    assert "玩家1" in serialized and "玩家3" in serialized
    assert "123456789" not in str(replay["views"])
    assert "号码已脱敏" in str(replay["views"]["玩家3"]["private_events"])
    assert all(entry.get("visibility") != "wolf_team" for entry in public["public"]["actions"])

    view2 = replay["views"]["玩家2"]
    assert any("🔮" in entry["text"] for entry in view2["private_events"])
    assert not any("今晚刀" in entry["text"] for entry in view2["private_events"])
    assert not any("🔮" in text for text in view2["public_safe_messages"])
    view3 = replay["views"]["玩家3"]
    assert any("今晚刀" in entry["text"] for entry in view3["private_events"])
    assert not any("🔮" in entry["text"] for entry in view3["private_events"])
    assert all("张三" not in entry["text"] for entry in replay["views"]["玩家1"]["private_events"])

    context.record_action(players[0].id, Phase.DAY, "我投2", "executed", target_name="王五")
    bad = build_replay(context, manager)
    assert bad["audit"]["ok"] is False
    assert any(issue["type"] == "target_mismatch" for issue in bad["audit"]["issues"])


def test_local_video_audio_evidence_reports_signal_features(tmp_path):
    import shutil
    import subprocess
    from src.services._vision.describe_api import VisionDescribeApiMixin

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("未安装 ffmpeg 或 ffprobe")
    path, preview = tmp_path / "tone.mkv", tmp_path / "preview.jpg"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=blue:s=64x48:d=4",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
        "-c:v", "ffv1", "-c:a", "pcm_s16le", str(path),
    ], check=True, timeout=20)
    evidence = VisionDescribeApiMixin._sample_video(path, "听一下声音", preview)
    assert "均方根电平" in evidence and "dBFS" in evidence
    assert "静音帧占比" in evidence
    assert "未核实语义" in evidence
