import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from operation_helpers import source
from src.support import authorization as auth
from src.support.interaction_cleanup import InteractionCleanup
from src.services.menu_navigation import menu_choice
from src.services.operations import category, discussion, normalize_command_result, unsafe_arguments


@pytest.fixture
def group(monkeypatch):
    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})
    return SimpleNamespace(group_id=123,
        send_msg=AsyncMock(side_effect=[{"message_id": n} for n in range(500, 540)]),
        delete_msg=AsyncMock(), get_group_member_info=AsyncMock(return_value={"role": "admin"}))


@pytest.mark.asyncio
async def test_bound_unique_confirmation(group):
    execute = AsyncMock(return_value=None)
    await auth.offer(group, source("修改", message_id=1), "头衔", "第一版", execute)
    assert not await auth.respond(source("确认", user_id=8))
    assert not await auth.respond(source("确认", reply=SimpleNamespace(message_id=77)))
    for key in ("self_id", "group_id"):
        other = source("好")
        setattr(other, key, 2)
        assert not await auth.respond(other)
    assert not await auth.respond(source("如果我确认呢"))
    assert await auth.respond(source("确认", message_id=1))
    execute.assert_not_awaited()
    await auth.offer(group, source("改成第二版", message_id=2), "头衔", "第二版", execute)
    assert not await auth.respond(source("确认", reply=SimpleNamespace(message_id=500)))
    other = AsyncMock(return_value=None)
    await auth.offer(group, source("删文件", message_id=3), "删除", "文件", other)
    assert await auth.respond(source("行", message_id=4))
    execute.assert_not_awaited()
    answer = source("就按这个来", message_id=5, reply=SimpleNamespace(message_id=501))
    await asyncio.gather(auth.respond(answer), auth.respond(answer))
    execute.assert_awaited_once()
    assert not await auth.respond(answer)
    assert await auth.respond(source("算了", message_id=6))
    other.assert_not_awaited()
    assert not auth._pending


@pytest.mark.asyncio
async def test_expired_or_cancelled_cannot_charge(group, monkeypatch):
    group.db = SimpleNamespace(get_balance=lambda **kw: 18)
    clock = [5]
    monkeypatch.setattr(auth, "monotonic", lambda: clock[0])
    waiting = asyncio.create_task(auth.payment(group, source("开局"), "游戏", 4, "9人局，7真人"))
    await asyncio.sleep(0)
    assert "18 → 14" in str(group.send_msg.await_args.args[0])
    assert not await auth.respond(source("还有多少钱", message_id=44))
    clock[0] += 301
    assert await auth.respond(source("确认", message_id=45))
    assert not await waiting
    assert not auth._pending


@pytest.mark.parametrize("text,purpose,remove", [
    ("/菜单", "entry", True), ("我想看看菜单", "entry", False),
    ("/点歌 晴天", "entry", False), ("6", "choice", True), ("6", "argument", False),
    ("确定", "control", True), ("就按这个来", "control", False),
    ("2help", "choice", True), ("扣2", "choice", True),
])
@pytest.mark.asyncio
async def test_cleanup_by_purpose(group, text, purpose, remove):
    event = source(text)
    await InteractionCleanup(group, event).consume(event, purpose=purpose)
    assert group.delete_msg.called == remove


@pytest.mark.asyncio
async def test_never_retract_media_or_business_reference(group):
    event = source("1", reply=SimpleNamespace(message_id=1))
    await InteractionCleanup(group, event).consume(event, purpose="choice")
    event.reply = None
    event.original_message = Message("1") + MessageSegment.image("file:///picture.jpg")
    await InteractionCleanup(group, event).consume(event, purpose="choice")
    group.delete_msg.assert_not_awaited()


@pytest.mark.parametrize("text,expected", [
    ("第二个吧", "2"), ("倒数第二个", "3"), ("最后一个", "4"),
    ("第二个是干什么的", "2help"), ("给我看看游戏菜单", "2"),
    ("还有吗", "下一页"), ("回到最开始", "首页"), ("我在路上了", ""),
])
def test_current_page_choices(text, expected):
    assert menu_choice(text, ["语音", "游戏娱乐", "音乐", "更多"]) == expected


def test_dynamic_risk_and_reserved_fields():
    assert category("今日词云") == 1
    assert category("签到") == 2
    assert category("汉字Wordle", arg="开始") == 3
    assert category("汉字Wordle", arg="放弃") == 6
    assert category("设置头衔") == 4
    assert category("生成图片") == 5
    assert category("设置Bison代理") == category("未知") == 7
    assert all(discussion(t) for t in ("他说要关", "先别关", "怎么关闭词云"))
    delivery = [{"kind": "message", "message_id": 1, "has_text": True}]
    assert normalize_command_result(None, delivery)["success"] is True
    status_ok = normalize_command_result({"status": True, "message": "matcher_flow_finished"}, delivery)
    assert status_ok["success"] is True and status_ok["delivered"] is True
    status_failed = normalize_command_result({"status": False, "error": "feature_disabled"}, delivery)
    assert status_failed["success"] is False and status_failed["delivered"] is True
    assert normalize_command_result(None, [])["success"] is False
    assert not unsafe_arguments("inspect_message_media", {"message_id": 55})
    assert not unsafe_arguments("get_image_generation_progress", {"message_id": 55})
    assert not unsafe_arguments("save_meme", {"target_message_id": 55})
    assert all(unsafe_arguments("perform_operation", {key: 1}) for key in
               ("user_id", "group_id", "message", "reply_message_id", "bot", "_approved", "confirm"))


def test_schedule_allowlist_and_budget():
    from src.services._schedule.capabilities import get_tool_schedule_capability, reserve_run
    for name in ("plan_farm", "start_who_is_spy", "sign_in", "bison_subscribe", "unknown", "perform_operation"):
        assert not get_tool_schedule_capability(name)["enabled"]
    assert get_tool_schedule_capability("wordcloud_wordcloud_today")["enabled"]
    states = {}
    db = SimpleNamespace(get_service_state_entry=lambda *args: states.get(args),
                         upsert_service_state_entry=lambda *args: states.update({args[:-1]: args[-1]}))
    auth_data = dict(price=1, max_runs=2, budget=1, expires="2099-01-01 08:00")
    job = dict(job_id="abc", context_snapshot={"authorization": auth_data})
    context = {"_scheduled_run_key": "run1"}
    assert reserve_run(db, job, context)
    assert not reserve_run(db, job, context)
    assert not reserve_run(db, job, {"_scheduled_run_key": "run2"})
    auth_data.update(expires="2020-01-01 00:00", budget=10)
    assert not reserve_run(db, job, {"_scheduled_run_key": "run3"})


@pytest.mark.asyncio
async def test_legacy_schedule_requires_manager(group):
    from src.services.schedule import ScheduleService
    service = ScheduleService.__new__(ScheduleService)
    service.group = group
    group.get_group_member_info.return_value = {"role": "member"}
    assert not await service.can_manage({}, 7)
    assert not await service.can_manage({"creator_user_id": 8}, 7)
    assert await service.can_manage({"creator_user_id": 7}, 7)
    group.get_group_member_info.return_value = {"role": "owner"}
    assert await service.can_manage({}, 7)


@pytest.mark.asyncio
async def test_reminder_one_plan_revise_then_delete(group, monkeypatch):
    from src.services.local_interactions import group_request
    from src.support.core import ToolRegistry, ToolDefinition
    from src.services import local_interactions, registry as service_registry
    from src.support import core
    monkeypatch.setattr(local_interactions, "_drafts", {})
    monkeypatch.setattr(local_interactions, "_recent", {})
    task = {"description": "交作业", "schedule": "16:00"}
    schedule = SimpleNamespace(enabled=True, tools_enable=True, _list_scheduler_tasks=lambda: {"a": task},
                               can_manage=AsyncMock(return_value=True))
    manager = SimpleNamespace(get_service=AsyncMock(return_value=schedule), get_group=lambda *a, **kw: group)
    registry = ToolRegistry()
    monkeypatch.setattr(core, "tool_registry", registry)
    created = AsyncMock(return_value={"success": True, "data": {"task_id": "a"}, "message": "已创建"})
    deleted = AsyncMock(return_value={"success": True, "message": "已删除"})
    for name, handler in (("create_reminder", created), ("manage_reminder", deleted)):
        registry.register(ToolDefinition(name=name, handler=handler, parameters={}, description=name))

    async def submit(text, mid):
        return await group_request(manager, None, source(text, message_id=mid), SimpleNamespace(stop_propagation=lambda: None))

    assert await submit("提醒我交作业", 1)
    assert not await submit("今天的天气真好", 2)
    assert await submit("明天下午三点", 3)
    assert await submit("改四点", 4)
    assert not await auth.respond(source("确认", message_id=5, reply=SimpleNamespace(message_id=501)))
    created.assert_not_awaited()
    assert await auth.respond(source("就按这个来", message_id=6))
    assert created.await_count == 1, group.send_msg.await_args_list
    assert created.await_args.args[0]["time"].endswith("16:00")
    assert created.await_args.args[0]["message"] == "交作业"
    assert await submit("取消刚才那个", 7)
    deleted.assert_not_awaited()
    assert await auth.respond(source("确定删掉", message_id=8))
    deleted.assert_awaited_once()


@pytest.mark.asyncio
async def test_disable_then_recover_only_after_real_admin_approval(group, monkeypatch):
    from src.services.local_interactions import group_request
    from src.services import registry
    from src.support.core import Services
    service = SimpleNamespace(enabled=False, tools_enable=False, group=group)
    manager = SimpleNamespace(get_service=AsyncMock(return_value=service), get_group=lambda *a, **kw: group)
    matcher = SimpleNamespace(stop_propagation=lambda: None)
    invoke = AsyncMock()
    monkeypatch.setattr(registry, "run_service", invoke)
    assert not await group_request(manager, None, source("帮我签到"), matcher)
    assert not await group_request(manager, None, source("先别恢复AI"), matcher)
    assert await group_request(manager, None, source("雪豹，恢复AI"), matcher)
    assert invoke.await_args.kwargs["service_enum"] == Services.AI
    assert invoke.await_args.kwargs["action"] == "enable_service"
    assert "_approved" not in invoke.await_args.kwargs


@pytest.mark.asyncio
async def test_private_scope_requires_verified_group(group):
    from src.services.local_interactions import private_request
    bot = SimpleNamespace(get_group_list=AsyncMock(return_value=[{"group_id": 12345}, {"group_id": 67890}]),
                          get_group_member_info=AsyncMock(return_value={"user_id": 456}),
                          send_private_msg=AsyncMock())
    manager = SimpleNamespace(get_service=AsyncMock())
    assert await private_request(manager, bot, source("帮我签到"))
    manager.get_service.assert_not_called()
    assert "指定群号" in bot.send_private_msg.await_args.kwargs["message"]
    bot.get_group_member_info.side_effect = RuntimeError("not a member")
    assert not await private_request(manager, bot, source("12345", user_id=7))
    assert await private_request(manager, bot, source("12345"))
    manager.get_service.assert_not_called()
    assert bot.get_group_member_info.await_args.kwargs["group_id"] == 12345
    assert await private_request(manager, bot, source("群 12345 我的农场"))
    manager.get_service.assert_not_called()
    assert "成员资格" in bot.send_private_msg.await_args.kwargs["message"]


@pytest.mark.parametrize("text,expected", [
    ("雪豹，查看签到", "个人中心"), ("我想看看签到状态", "个人中心"),
    ("雪豹帮我签到吧", "签到"), ("/签到", ""), ("帮我看看我的余额", "我的余额"),
])
def test_lookup_does_not_claim_signin(text, expected):
    from src.services.local_interactions import plain
    assert plain(source(text)) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("change_price", [False, True])
async def test_change_image_count_replaces_authorization(group, monkeypatch, change_price):
    from src.support.core import ToolRegistry, ToolDefinition
    registry = ToolRegistry()
    handler = AsyncMock(return_value={"success": True, "message": "已受理"})
    group.db = SimpleNamespace(get_balance=lambda **kw: 5, get_points_refund=lambda **kw: None,
                               apply_points_cost=lambda **kw: (True, 4, False))
    manager = SimpleNamespace(get_group=lambda *a, **kw: group)
    tool = ToolDefinition(name="generate_image", handler=handler, description="绘画", parameters={}, points_cost=1)
    registry.register(tool)
    context = dict(group_id=123, self_id=99, user_id=456, event=source("画两张"), message="画两张",
                   service_manager=manager, group_db=group.db, _image_count=2,
                   _image_variants=[{"prompt": "春天"}, {"prompt": "冬天"}])
    result = await registry.execute_tool(tool.name, {"prompt": "春天"}, context)
    assert result["pending"]
    old = auth.candidates(context["event"])[0][1]
    assert "冬天" in old.preview and "2 张" in old.preview
    result = await old.revise(source("只画一张", message_id=11), "只画一张")
    assert result["pending"]
    new = auth.candidates(context["event"])[0][1]
    assert "冬天" not in new.preview and "1 张" in new.preview
    assert not await auth.respond(source("确认", message_id=12, reply=SimpleNamespace(message_id=500)))
    handler.assert_not_awaited()
    if change_price:
        tool.points_cost = 2
    assert await auth.respond(source("确认", message_id=13))
    assert not await auth.respond(source("确认", message_id=14))
    if change_price:
        handler.assert_not_awaited()
    else:
        handler.assert_awaited_once()
        assert handler.await_args.args[0] == {"prompt": "春天"}


@pytest.mark.asyncio
async def test_bison_admin_must_still_be_authorized_after_preview(group, monkeypatch):
    from src.support.core import ToolRegistry, ToolDefinition
    import nonebot
    monkeypatch.setattr(nonebot, "get_driver", lambda: SimpleNamespace(config=SimpleNamespace(superusers=set())))
    manager = SimpleNamespace(get_group=lambda *a, **kw: group)
    registry = ToolRegistry()
    handler = AsyncMock()
    registry.register(ToolDefinition(name="bison_subscribe", handler=handler, parameters={}, description="订阅"))
    context = dict(group_id=123, self_id=99, user_id=456, event=source("添加订阅"), message="添加订阅",
                   service_manager=manager)
    result = await registry.execute_tool("bison_subscribe", {"platform": "bilibili", "target": "42"}, context)
    assert result["pending"]
    group.get_group_member_info.return_value = {"role": "member"}
    assert await auth.respond(source("确认", message_id=11))
    handler.assert_not_awaited()
    assert "权限" in str(group.send_msg.await_args)


@pytest.mark.asyncio
async def test_discovery_and_execution_use_native_service(group, monkeypatch):
    from src.services.sign_in import SignInService
    from src.services.operations import register_operations
    from src.support.core import tool_registry
    from operation_helpers import command_context
    service = SignInService.__new__(SignInService)
    service.group = group
    service._config = {"enabled": True}
    monkeypatch.setattr(tool_registry, "tools", {})
    bridge = SimpleNamespace(set_service_manager=lambda manager: None)
    context = command_context(bridge, service, "帮我签到")
    group.get_group_member_info.return_value = {"role": "member"}
    register_operations()
    found = await tool_registry.execute_tool("discover_operations", {"query": "签到"}, context)
    assert found["success"], found
    action = next(item for item in found["data"] if item["name"] == "签到")
    assert action["category"] == 2 and not action["schedule_tool"]
    called = AsyncMock(return_value={"success": True, "message": "收到"})
    monkeypatch.setattr(service, "sign_in", called)
    args = {"action_id": action["action_id"]}
    denied = await tool_registry.execute_tool("perform_operation", dict(args, user_id=123), context)
    assert not denied["success"]
    called.assert_not_awaited()
    result = await tool_registry.execute_tool("perform_operation", args, context)
    assert result["success"], result
    assert called.await_args.kwargs["event"] is context["event"]


@pytest.mark.asyncio
async def test_wear_second_is_bound_to_delivered_page(group, monkeypatch):
    from src.services import local_interactions as local, registry
    monkeypatch.setattr(local, "_achievements", {})
    manager = SimpleNamespace(get_group=lambda *a, **kw: group,
        get_service=AsyncMock(return_value=SimpleNamespace(enabled=True, tools_enable=True)))
    run = AsyncMock()
    monkeypatch.setattr(registry, "run_service", run)
    local.remember_achievements(source("我的成就"), ["甲", "乙"], {"message_id": 200})
    async def submit(event):
        return await local.group_request(manager, None, event, SimpleNamespace(stop_propagation=lambda: None))

    assert not await submit(source("戴上第二个", user_id=123))
    assert not await submit(source("戴上第二个", reply=SimpleNamespace(message_id=250)))
    assert await submit(source("戴上第二个"))
    assert run.await_args.kwargs["action"] == "equip_achievement"
    assert str(run.await_args.kwargs["arg"]) == "乙"


@pytest.mark.parametrize("text,allowed", [("1", False), ("我说扣1", False), ("扣1", True), ("雪豹，我要继承积分", True)])
def test_legacy_claim_only_while_pending(text, allowed):
    from src.services.member_legacy import should_handle_legacy_claim
    db = SimpleNamespace(has_pending_member_legacy=lambda: True)
    manager = SimpleNamespace(get_group=lambda *a, **kw: SimpleNamespace(db=db))
    assert should_handle_legacy_claim(manager, source(text)) == allowed
    db.has_pending_member_legacy = lambda: False
    assert not should_handle_legacy_claim(manager, source(text))


def test_law_original_is_distinct_from_search():
    from src.services.local_interactions import law_document, plain
    assert law_document(plain(source("帮我看看群规全文"))) == "laws"
    assert law_document("发一份简明群规") == "brief"
    assert law_document("群规FAQ原文") == "faq"
    assert law_document("群规里怎么说的") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("allow", [False, True])
async def test_learning_screenshots_wait_for_final_approval(tmp_path, monkeypatch, allow):
    from datetime import date
    from src.vendors.nonebot_plugin_reminder import reviewer, tools
    viewer = reviewer.Viewer.__new__(reviewer.Viewer)
    viewer.today, viewer.data = date.today(), tmp_path
    viewer._refresh_tasks = lambda: None
    viewer.send = AsyncMock()
    def media(mid):
        image = source("", message_id=mid)
        image.get_message = lambda: Message(MessageSegment.image(f"mock-{mid}"))
        return image
    viewer.handle_input = AsyncMock(side_effect=[
        media(100), media(101), media(102), source("发完了", message_id=103), source("复习完成", message_id=104)])
    viewer.download_image_from_segment = AsyncMock(return_value=True)
    async def approve(action, subject, detail, *, event):
        assert event.message_id == 104 and "复习完成" in detail and "101, 102" in detail
        assert not list(tmp_path.iterdir())
        viewer.download_image_from_segment.assert_not_awaited()
        return allow
    monkeypatch.setattr(tools, "confirm_learning_write", approve)
    await viewer.collect_question_and_screenshots(2)
    if allow:
        assert [call.args[1].name for call in viewer.download_image_from_segment.await_args_list] == [
            "question.jpg", "screenshot_0.jpg", "screenshot_1.jpg"]
        assert next(tmp_path.rglob("progress.txt")).read_text(encoding="utf-8") == "复习完成"
    else:
        assert not list(tmp_path.iterdir())
        viewer.download_image_from_segment.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("change_owner", [False, True])
async def test_learning_edit_checks_current_binding(monkeypatch, group, change_owner):
    from src.services import registry
    from src.vendors.nonebot_plugin_reminder import tools
    service = SimpleNamespace(group=group, enabled=True, target_user_id=456, is_feature_enabled=lambda action: True)
    monkeypatch.setattr(registry.service_manager, "get_service", AsyncMock(return_value=service))
    async def approve(*args):
        if change_owner:
            service.target_user_id = 123
        return True
    monkeypatch.setattr(auth, "confirm", approve)
    assert await tools.confirm_learning_write("edit_reminder_tasks", "删除任务", "写作业",
                                              event=source("第二个")) is (not change_owner)


@pytest.mark.asyncio
@pytest.mark.parametrize("text,action,arg", [
    ("每天晚上八点发词云", "daily_schedule_enable", "20:00"),
    ("帮我查看第二个学习周期的任务", "view_task", "二"),
    ("收集第三个学习周期的记录", "collect_task", "三"),
    ("切换到安静模式", "toggle_group_mode", ""),
])
async def test_local_requests_enter_native_handler(text, action, arg, group, monkeypatch):
    from src.services import local_interactions as local, registry
    ai = SimpleNamespace(enabled=True, tools_enable=True, participation_mode="natural")
    manager = SimpleNamespace(get_group=lambda *a, **kw: group, get_service=AsyncMock(return_value=ai))
    run = AsyncMock()
    monkeypatch.setattr(registry, "run_service", run)
    assert await local.group_request(manager, None, source(text), SimpleNamespace(stop_propagation=lambda: None))
    assert run.await_args.kwargs["action"] == action
    assert str(run.await_args.kwargs.get("arg", "")) == arg


@pytest.mark.asyncio
async def test_no_automatic_learning_binding_from_query(group, monkeypatch):
    from src.services.reminder import ReminderService
    service = ReminderService.__new__(ReminderService)
    service._config = {"enabled": True, "target_user_id": None}
    service.group = group
    monkeypatch.setattr(auth, "confirm", AsyncMock(return_value=False))
    assert not await service.ensure_bound_target_user(source("查看学习任务"))
    assert service.target_user_id is None
    auth.confirm.assert_awaited_once()


@pytest.mark.asyncio
async def test_group_authorization_directory_reports_stale_after_restart(group, tmp_path, monkeypatch):
    from src.support.db import GroupDatabase

    db = GroupDatabase(123, tmp_path)
    group.db = db
    execute = AsyncMock(return_value={"success": True})
    offered = await auth.offer(
        group,
        source("生成一张图", message_id=71),
        "生成图片",
        "画面预览",
        execute,
    )
    assert offered["pending"] and offered["delivered"]
    assert len(db.list_service_state_entries("authorization", "pending")) == 1

    # 模拟进程重启：可执行闭包和内存索引都不存在，但最小目录还在。
    monkeypatch.setattr(auth, "_pending", {})
    monkeypatch.setattr(auth, "_seen", {})
    from src.support import group as group_module

    monkeypatch.setattr(
        group_module.group_context_factory,
        "get_group",
        lambda *_args, **_kwargs: SimpleNamespace(db=db),
    )
    view = auth.pending_for_scope(source("刚才那个方案呢", message_id=72), limit=6)
    assert len(view) == 1
    assert view[0]["subject"] == "生成图片"
    assert view[0]["state"] == "stale"
    assert view[0]["stale"] is True
    assert view[0]["actionable"] is False
    assert len(db.list_service_state_entries("authorization", "pending")) == 1

    confirm = source("确认", message_id=72)
    assert auth.has_pending_notice(confirm, group=group)
    assert await auth.respond(confirm, group=group)
    execute.assert_not_awaited()
    assert "已失效" in str(group.send_msg.await_args.args[0])
    assert db.list_service_state_entries("authorization", "pending") == []
    db.conn.close()


@pytest.mark.asyncio
async def test_private_confirmation_uses_persistent_consumed_and_stale_directory(tmp_path, monkeypatch):
    from src.support.db import AIAssistantStateDatabase

    store = AIAssistantStateDatabase(tmp_path / "assistant_state.db")
    monkeypatch.setattr(auth, "_private_store", store)
    monkeypatch.setattr(auth, "_pending", {})
    monkeypatch.setattr(auth, "_seen", {})
    bot = SimpleNamespace(
        send_private_msg=AsyncMock(return_value={"message_id": 700}),
        delete_msg=AsyncMock(),
    )

    def private_event(text, message_id):
        return SimpleNamespace(
            self_id=99,
            group_id=None,
            user_id=7,
            message_id=message_id,
            message_type="private",
            reply=None,
            get_message=lambda: Message(text),
        )

    execute = AsyncMock(return_value={"success": True})
    source_event = private_event("开一局", 81)
    await auth.offer(bot, source_event, "开局", "积分预览", execute)
    assert store.list_authorization_pending("99:0:7")
    assert await auth.respond(private_event("确认", 82), group=bot)
    execute.assert_awaited_once()
    assert not store.list_authorization_pending("99:0:7")

    # 同一请求跨重启再次提交时，已消费标记仍会阻止新的可执行方案。
    monkeypatch.setattr(auth, "_pending", {})
    monkeypatch.setattr(auth, "_seen", {})
    replay = await auth.offer(bot, source_event, "开局", "积分预览", execute)
    assert not replay["success"] and "已确认过" in replay["message"]
    execute.assert_awaited_once()

    other = private_event("删掉它", 83)
    await auth.offer(bot, other, "删除", "删除预览", execute)
    monkeypatch.setattr(auth, "_pending", {})
    monkeypatch.setattr(auth, "_seen", {})
    view = auth.pending_for_scope(private_event("刚才的删除呢", 84), limit=6)
    assert len(view) == 1
    assert view[0]["subject"] == "删除"
    assert view[0]["state"] == "stale"
    assert view[0]["actionable"] is False
    assert store.list_authorization_pending("99:0:7")

    assert await auth.respond(private_event("确认", 84), group=bot)
    assert "已失效" in str(bot.send_private_msg.await_args.kwargs["message"])
    execute.assert_awaited_once()
    store.close()


@pytest.mark.asyncio
async def test_confirmation_and_schedule_snapshot_preserve_original_task_id(group, tmp_path, monkeypatch):
    from src.services._ai.model_requests import (
        ModelRun,
        current_task_id,
        task_id_for_event,
        task_scope,
    )
    from src.services._schedule.executor import build_schedule_context_snapshot
    from src.support.db import GroupDatabase

    db = GroupDatabase(123, tmp_path)
    group.db = db
    original = source("生成本周计划", message_id=91)
    stable = task_id_for_event("chat", original)
    assert stable and stable == task_id_for_event("chat", original)
    assert stable != task_id_for_event("chat", source("生成本周计划", message_id=92))
    assert ModelRun(None, "normal", "a", task_id=stable).task_id == stable
    assert ModelRun(None, "normal", "b", task_id=stable).task_id == stable

    seen = []

    async def execute():
        seen.append(current_task_id())
        return {"success": True}

    with task_scope(stable):
        snapshot = build_schedule_context_snapshot({"self_id": 99, "message_id": 91})
        assert snapshot["task_id"] == stable
        await auth.offer(group, original, "生成计划", "预览", execute)
    stored = db.get_service_state_entry(
        "authorization", "pending", auth._authorization_key(original, "生成计划"),
    )
    assert stored["task_id"] == stable
    monkeypatch.setattr(auth, "_seen", {})
    assert await auth.respond(source("确认", message_id=92), group=group)
    assert seen == [stable]
    db.conn.close()
