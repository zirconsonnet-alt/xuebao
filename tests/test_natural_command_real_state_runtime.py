import asyncio
import io
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment
from PIL import Image

from src.services import registry, schedule as schedule_module
from src.services._ai.config_runtime import AIAssistantConfigRuntimeMixin
from src.services._ai.dialog_runtime import AIAssistantDialogRuntimeMixin
from src.services._meme_library import MemeLibraryStore
from src.services.activity import ActivityService
from src.services.ai import AIService
from src.services.bison import BisonService
from src.services.farm import FarmService, Runtime as FarmRuntime
from src.services.operations import invoke_command, register_operations
from src.services.vision import VisionService
from src.services.vote import VoteService
from src.services.who_is_spy import WhoIsSpyService, get_spy_manager
from src.support import authorization
from src.support.core import Services, tool_registry
from src.support.db import GroupDatabase, add_activity, add_activity_application
from src.vendors.nonebot_plugin_farm._vendor.farm_core import Identity


GROUP_ID = 123
SELF_ID = 99
HOST_ID = 7
OTHER_ID = 8
MEMBER_ID = 9


@pytest.fixture(scope="module", autouse=True)
def ensure_plugin_runtime():
    import nonebot

    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.services.meme import MemeService

    if Services.Meme not in registry.service_manager._service_classes:
        registry.service_manager._service_classes[Services.Meme] = MemeService
        registry.service_manager._collect_service_commands(MemeService)


def make_event(
    text,
    *,
    user_id=HOST_ID,
    role="owner",
    message_id=100,
    group_id=GROUP_ID,
    self_id=SELF_ID,
):
    message = Message(text)
    return GroupMessageEvent(
        time=0,
        self_id=self_id,
        post_type="message",
        message_type="group",
        sub_type="normal",
        user_id=user_id,
        group_id=group_id,
        message_id=message_id,
        message=message,
        raw_message=text,
        font=0,
        sender={
            "user_id": user_id,
            "nickname": f"用户{user_id}",
            "card": f"群友{user_id}",
            "role": role,
        },
    )


class StateGroup:
    def __init__(self, tmp_path):
        self.group_id = GROUP_ID
        self.self_id = SELF_ID
        self.group_path = tmp_path / "group_management" / str(GROUP_ID)
        self.group_path.mkdir(parents=True, exist_ok=True)
        self.db = GroupDatabase(group_id=GROUP_ID, data_root=tmp_path)
        self.roles = {
            SELF_ID: "owner",
            HOST_ID: "owner",
            OTHER_ID: "admin",
            MEMBER_ID: "member",
            12345678: "member",
        }
        self.sent = []
        self.forwarded = []
        self.notices = []
        self.folders = []
        self.actions = []
        self.voting = False
        for service_name in ("activity", "meme", "ai", "vision", "farm"):
            self.db.upsert_service_config(service_name, {"enabled": True})

    async def send_msg(self, message, **kwargs):
        self.sent.append((message, kwargs))
        return {"message_id": 500 + len(self.sent)}

    async def delete_msg(self, message_id):
        return None

    async def send_forward_msg(self, nodes):
        self.forwarded.append(nodes)
        return {"message_id": 700 + len(self.forwarded)}

    async def send_notice(self, content):
        self.notices.append(str(content))

    async def get_folder(self, *args, **kwargs):
        self.folders.append((args, kwargs))
        return {"folder_id": "f-1"}

    async def get_group_member_info(self, user_id):
        role = self.roles.get(int(user_id))
        if role is None:
            raise RuntimeError("member not found")
        return {"user_id": int(user_id), "role": role, "card": f"群友{user_id}"}

    async def set_msg(self, message_id):
        self.actions.append(("set_msg", int(message_id)))

    async def ban(self, user_id, duration):
        self.actions.append(("ban", int(user_id), int(duration)))

    async def kick(self, user_id):
        self.actions.append(("kick", int(user_id)))

    async def set_group_admin(self, user_id, enabled):
        self.actions.append(("set_group_admin", int(user_id), bool(enabled)))

    async def set_special_title(self, user_id, title):
        self.actions.append(("set_special_title", int(user_id), str(title)))

    @property
    def is_voting(self):
        return self.voting

    def set_voting(self, value):
        self.voting = bool(value)


@pytest.fixture(autouse=True)
def reset_authorization(monkeypatch):
    monkeypatch.setattr(authorization, "_seen", {})
    monkeypatch.setattr(authorization, "_pending", {})


@pytest.fixture
def group(tmp_path):
    value = StateGroup(tmp_path)
    yield value
    value.db.conn.close()


def command_context(event, *, bot=None):
    return {
        "event": event,
        "message": event.get_message().extract_plain_text(),
        "message_id": event.message_id,
        "user_id": event.user_id,
        "group_id": event.group_id,
        "self_id": event.self_id,
        "bot": bot or SimpleNamespace(self_id=str(SELF_ID)),
        "matcher": SimpleNamespace(stop_propagation=Mock()),
    }


def bind_service(monkeypatch, service):
    async def get_service(*args, **kwargs):
        return service

    monkeypatch.setattr(registry.service_manager, "get_service", get_service)
    monkeypatch.setattr(registry.service_manager, "get_group", lambda *args, **kwargs: service.group)


async def start_pending_invocation(monkeypatch, service, service_type, action, event, arguments=None):
    bind_service(monkeypatch, service)
    task = asyncio.create_task(
        invoke_command(
            registry.service_manager,
            service_type,
            action,
            arguments or {},
            command_context(event),
        )
    )
    for _ in range(30):
        await asyncio.sleep(0)
        if authorization._pending or task.done():
            break
    return task


async def confirm_task(group, event, task, *, message_id, approve=True):
    assert authorization._pending, group.sent
    reply = make_event(
        "确认" if approve else "取消",
        user_id=event.user_id,
        role=event.sender.role if event.sender else "owner",
        message_id=message_id,
    )
    assert await authorization.respond(reply, group=group)
    return await asyncio.wait_for(task, timeout=2)


def _png_bytes(color="red"):
    buffer = io.BytesIO()
    Image.new("RGB", (24, 24), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _seed_count(snapshot):
    return sum(int(item.seeds) for item in snapshot.inventory)


def _crop_count(snapshot):
    return sum(int(item.crops) for item in snapshot.inventory)


@pytest.fixture
def farm_runtime(tmp_path, monkeypatch, group):
    runtime = FarmRuntime(tmp_path, deployment="xuebao", framework="nonebot")
    asyncio.run(runtime.store.initialize())
    runtime.started = True
    monkeypatch.setattr("src.services.farm.get_farm_runtime", AsyncMock(return_value=runtime))
    monkeypatch.setattr("src.services.farm._sessions", {})
    monkeypatch.setattr("src.services.farm.current_matcher", Mock())
    monkeypatch.setattr("src.services.farm.award_farm_harvest", Mock(return_value={"awarded": 0}))

    service = object.__new__(FarmService)
    service.group = group
    service._config = {"enabled": True}
    service._allowed = lambda _name: True
    service._run = AsyncMock(return_value=b"farm-panel")
    who = Identity("xuebao", f"{SELF_ID}:{GROUP_ID}", "qq", str(HOST_ID))
    asyncio.run(runtime.service.register(who, "农场主", "seed-registration"))
    yield service, runtime.service, who
    asyncio.run(runtime.store.close())


@pytest.mark.asyncio
async def test_farm_buy_requires_confirmation_and_delivers_panel(monkeypatch, farm_runtime, group):
    service, engine, who = farm_runtime
    before = await engine.snapshot(who)

    origin = make_event("/购买种子 牧草 3", message_id=110)
    await service.buy_seed(origin, Message("牧草 3"))
    assert len(group.sent) == 1
    assert "农场方案（尚未执行）" in str(group.sent[0][0])
    assert await engine.snapshot(who) == before

    await service.farm_dialogue(make_event("确认", message_id=111))
    after = await engine.snapshot(who)
    assert _seed_count(after) - _seed_count(before) == 3
    assert after.account.point < before.account.point
    assert len(group.forwarded) == 1
    assert group.sent[-1][0].type == "image"
    assert len(group.sent) == 3


@pytest.mark.asyncio
async def test_farm_harvest_sell_and_reclaim_precondition_use_real_engine(farm_runtime, group):
    service, engine, who = farm_runtime
    now = 100_000
    engine.clock = lambda: now

    before_reclaim = await engine.snapshot(who)
    await service.reclaim(make_event("/开垦农场", message_id=118), Message())
    assert "未执行" in str(group.sent[-1][0])
    assert not group.forwarded
    assert await engine.snapshot(who) == before_reclaim

    await service.buy_seed(make_event("/购买种子 牧草 3", message_id=120), Message("牧草 3"))
    await service.farm_dialogue(make_event("确认", message_id=121))
    await service.sow(make_event("/播种 牧草 3", message_id=122), Message("牧草 3"))
    await service.farm_dialogue(make_event("确认", message_id=123))
    now += 30_000

    before_harvest = await engine.snapshot(who)
    await service.harvest(make_event("/收获", message_id=124))
    await service.farm_dialogue(make_event("确认", message_id=125))
    after_harvest = await engine.snapshot(who)
    assert _crop_count(after_harvest) > _crop_count(before_harvest)

    before_sale = after_harvest.account.point
    await service.sell(make_event("/出售作物 牧草 1", message_id=126), Message("牧草 1"))
    await service.farm_dialogue(make_event("确认", message_id=127))
    after_sale = await engine.snapshot(who)
    assert _crop_count(after_sale) == _crop_count(after_harvest) - 1
    assert after_sale.account.point > before_sale
    assert len(group.forwarded) == 4
    assert sum(getattr(message, "type", None) == "image" for message, _kwargs in group.sent) == 4


def _activity_service(group):
    service = object.__new__(ActivityService)
    service.group = group
    service._config = {"enabled": True}
    service.applications = service._load_applications()
    service.activities = service._load_activities()
    return service


@pytest.mark.asyncio
async def test_activity_create_confirm_cancel_and_invalid_duration(monkeypatch, group):
    service = _activity_service(group)
    fields = {
        "活动名称": "晨读打卡",
        "参与要求": "每日十分钟",
        "活动内容": "连续七天",
        "活动时长": "1h",
        "活动奖励": "群声望",
    }

    invalid_event = make_event("帮我申请举办一场群活动", user_id=MEMBER_ID, role="member", message_id=130)
    invalid = await start_pending_invocation(
        monkeypatch,
        service,
        Services.Activity,
        "create_application",
        invalid_event,
        {"activity": {**fields, "活动时长": "两周"}},
    )
    invalid_result = await asyncio.wait_for(invalid, timeout=2)
    assert not invalid_result.get("success")
    assert "无效的时长格式" in str(group.sent[-1][0])
    assert group.db.get_all_applications() == []

    cancel_event = make_event("帮我申请举办一场群活动", user_id=MEMBER_ID, role="member", message_id=132)
    cancel_task = await start_pending_invocation(
        monkeypatch, service, Services.Activity, "create_application", cancel_event, {"activity": fields}
    )
    await confirm_task(group, cancel_event, cancel_task, message_id=133, approve=False)
    assert group.db.get_all_applications() == []

    event = make_event("帮我申请举办一场群活动", user_id=MEMBER_ID, role="member", message_id=134)
    task = await start_pending_invocation(
        monkeypatch, service, Services.Activity, "create_application", event, {"activity": fields}
    )
    assert group.db.get_all_applications() == []
    await confirm_task(group, event, task, message_id=135)
    assert len(group.db.get_all_applications()) == 1
    assert "活动申请已提交" in str(group.sent[-1][0])


@pytest.mark.asyncio
async def test_activity_approval_checks_admin_and_persists_once(monkeypatch, group):
    application_id = add_activity_application(
        group.db,
        {
            "creator_id": MEMBER_ID,
            "activity_name": "晚间听曲",
            "requirement": "分享一首作品",
            "content": "互相点评",
            "reward": "感谢",
            "duration": 3600,
        },
    )
    service = _activity_service(group)

    denied_event = make_event(
        f"审核{application_id}号活动申请", user_id=MEMBER_ID, role="member", message_id=140
    )
    denied = await start_pending_invocation(
        monkeypatch, service, Services.Activity, "handle_approval", denied_event, {"arg_text": str(application_id)}
    )
    denied_result = await asyncio.wait_for(denied, timeout=2)
    assert not denied_result["success"]
    assert group.db.get_application(application_id)["status"] == 0
    assert group.db.get_all_activities() == []

    event = make_event(f"审核{application_id}号活动申请", user_id=HOST_ID, role="owner", message_id=142)
    task = await start_pending_invocation(
        monkeypatch, service, Services.Activity, "handle_approval", event, {"arg_text": str(application_id)}
    )
    assert group.db.get_application(application_id)["status"] == 0
    assert group.db.get_all_activities() == []
    await confirm_task(group, event, task, message_id=143)

    assert group.db.get_application(application_id)["status"] == 1
    activity_rows = group.db.conn.execute(
        "SELECT activity_id FROM activities"
    ).fetchall()
    assert len(activity_rows) == 1
    activity_id = int(activity_rows[0][0])
    assert len(group.notices) == 1
    assert len(group.folders) == 1
    assert group.db.get_participants_by_activity_id(activity_id) == [MEMBER_ID]
    assert not await authorization.respond(make_event("确认", message_id=144), group=group)
    assert group.db.conn.execute("SELECT COUNT(*) FROM activities").fetchone()[0] == 1


@pytest.mark.asyncio
async def test_activity_join_aliases_add_each_participant_once(monkeypatch, group):
    now = datetime.now() - timedelta(seconds=1)
    activity_id = add_activity(
        group.db,
        creator_id=HOST_ID,
        activity_name="周末合奏",
        requirement="报名即可",
        content="一起排练",
        reward="纪念",
        start=now,
        end=now + timedelta(hours=2),
        status="active",
    )
    service = _activity_service(group)
    for index, (action, user_id, command_verb) in enumerate(
        (("join_activity", MEMBER_ID, "参加"), ("enroll_activity", OTHER_ID, "报名参加"))
    ):
        event = make_event(
            f"{command_verb}{activity_id}号活动",
            user_id=user_id,
            role="member" if user_id == MEMBER_ID else "admin",
            message_id=150 + index * 2,
        )
        task = await start_pending_invocation(
            monkeypatch,
            service,
            Services.Activity,
            action,
            event,
            {"arg_text": str(activity_id)},
        )
        assert user_id not in group.db.get_participants_by_activity_id(activity_id)
        await confirm_task(group, event, task, message_id=151 + index * 2)
        assert group.db.get_participants_by_activity_id(activity_id).count(user_id) == 1
    assert sorted(group.db.get_participants_by_activity_id(activity_id)) == [HOST_ID, OTHER_ID, MEMBER_ID]


class FakeTaskManager:
    def __init__(self):
        self.tasks = {}

    def upsert(self, **kwargs):
        task_id = kwargs["task_id"]
        payload = dict(kwargs)
        payload.pop("task_id", None)
        self.tasks[task_id] = payload

    def remove(self, task_id):
        return self.tasks.pop(task_id, None) is not None

    def by_group(self, group_id):
        return {
            task_id: task
            for task_id, task in self.tasks.items()
            if int(task.get("group_id") or 0) == int(group_id)
        }


def _build_schedule_service(monkeypatch, group):
    from src.services._schedule import store as schedule_store

    task_manager = FakeTaskManager()
    monkeypatch.setattr(schedule_store, "upsert_runtime_task", task_manager.upsert)
    monkeypatch.setattr(schedule_store, "remove_runtime_task", task_manager.remove)
    monkeypatch.setattr(schedule_store, "list_runtime_tasks_by_group", task_manager.by_group)
    monkeypatch.setattr(schedule_store, "register_runtime_callback", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        schedule_store, "register_scheduled_tool_runtime_callback", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        schedule_store, "remove_scheduled_tool_runtime_callback", lambda *args, **kwargs: None
    )
    service = schedule_module.ScheduleService(group)
    service._config = {"enabled": True}
    return service, task_manager


@pytest.mark.asyncio
async def test_schedule_add_confirmation_list_and_task_persistence(monkeypatch, group):
    service, task_manager = _build_schedule_service(monkeypatch, group)
    answers = iter(["1", "08:30", "记得喝水", "喝水提醒"])

    async def wait_for(_timeout):
        return next(answers)

    monkeypatch.setattr(schedule_module, "wait_for", wait_for)
    event = make_event("/添加定时消息", message_id=160)
    task = asyncio.create_task(service.add_scheduled_message(event))
    for _ in range(20):
        await asyncio.sleep(0)
        if authorization._pending:
            break
    assert len(group.sent) == 5
    assert service.get_state_entry("scheduler", "schedule_msg_123_喝水提醒") is None
    await confirm_task(group, event, task, message_id=161)
    assert "已创建每天提醒：08:30 - 记得喝水" in [str(message) for message, _kwargs in group.sent]
    stored = service.get_state_entry("scheduler", "schedule_msg_123_喝水提醒")
    assert stored["message"] == "记得喝水"
    assert stored["creator_user_id"] == HOST_ID
    assert task_manager.tasks["schedule_msg_123_喝水提醒"]["schedule"] == "08:30"
    assert len(group.sent) == 6

    group.sent.clear()
    tasks = await service.list_scheduled_tasks()
    assert "schedule_msg_123_喝水提醒" in tasks
    assert len(group.sent) == 1
    assert "喝水提醒" in str(group.sent[0][0])


@pytest.mark.asyncio
async def test_schedule_toggle_delete_requires_confirmation_and_owner(monkeypatch, group):
    service, task_manager = _build_schedule_service(monkeypatch, group)
    task_id = "schedule_msg_123_喝水提醒"
    service._task_store.upsert_task(
        creator_user_id=HOST_ID,
        task_name="喝水提醒",
        task_id=task_id,
        task_type="daily",
        schedule="08:30",
        callback_id="schedule_msg_callback_123_喝水提醒",
        enabled=True,
        description="喝水提醒: 记得喝水...",
        message="记得喝水",
    )

    async def choose_first(_timeout):
        return "1"

    monkeypatch.setattr(schedule_module, "wait_for", choose_first)
    toggle_event = make_event("/切换定时任务", message_id=170)
    toggle = asyncio.create_task(service.toggle_scheduled_task(toggle_event))
    for _ in range(20):
        await asyncio.sleep(0)
        if authorization._pending:
            break
    assert service.get_state_entry("scheduler", task_id)["enabled"] is True
    await confirm_task(group, toggle_event, toggle, message_id=171)
    assert service.get_state_entry("scheduler", task_id)["enabled"] is False

    group.sent.clear()
    denied_event = make_event("/删除定时任务", user_id=MEMBER_ID, role="member", message_id=172)
    await service.remove_scheduled_task(denied_event)
    assert task_id in task_manager.tasks
    assert "仅创建者或管理员" in str(group.sent[-1][0])
    assert not authorization._pending

    owner_event = make_event("/删除定时任务", message_id=174)
    delete_task = asyncio.create_task(service.remove_scheduled_task(owner_event))
    for _ in range(20):
        await asyncio.sleep(0)
        if authorization._pending:
            break
    assert task_id in task_manager.tasks
    await confirm_task(group, owner_event, delete_task, message_id=175)
    assert "已删除任务。" in [str(message) for message, _kwargs in group.sent]
    assert task_id not in task_manager.tasks
    assert service.get_state_entry("scheduler", task_id) is None


class MemoryAssistant(AIAssistantConfigRuntimeMixin):
    def __init__(self):
        self._config = {
            "black_list": [],
            "rate_limit_enable": True,
            "rate_limit_per_hour": 20,
        }
        self.rate_limit_enabled = True
        self.rate_limit_per_hour = 20
        self.save_count = 0

    def _save_config(self, cfg=None):
        if cfg is not None:
            self._config = cfg
        self.save_count += 1


def _ai_service(group, assistant):
    service = object.__new__(AIService)
    service.group = group
    service._config = dict(
        AIService.default_config,
        enabled=True,
        tools_enable=True,
        rate_limit_enable=True,
        rate_limit_per_hour=20,
        participation_mode="natural",
        thinking_enable="auto",
    )
    service.get_ai_assistant = lambda _event: assistant
    return service


@pytest.mark.asyncio
async def test_ai_rate_limit_toggle_confirms_and_rechecks_admin(monkeypatch, group):
    assistant = MemoryAssistant()
    service = _ai_service(group, assistant)
    event = make_event("帮我关闭聊天限频", message_id=180)
    task = await start_pending_invocation(
        monkeypatch, service, Services.AI, "toggle_rate_limit", event, {}
    )
    assert service.rate_limit_enable is True
    assert group.sent
    await confirm_task(group, event, task, message_id=181)
    assert service.rate_limit_enable is False
    assert assistant.rate_limit_enabled is False
    assert assistant.rate_limit_per_hour == 20
    assert not await authorization.respond(make_event("确认", message_id=182), group=group)

    service.rate_limit_enable = True
    retry = make_event("帮我关闭聊天限频", message_id=184)
    second = await start_pending_invocation(
        monkeypatch, service, Services.AI, "toggle_rate_limit", retry, {}
    )
    group.roles[HOST_ID] = "member"
    await confirm_task(group, retry, second, message_id=185)
    assert service.rate_limit_enable is True

    group.roles[HOST_ID] = "owner"
    set_event = make_event("把聊天限频设为每小时25次", message_id=186)
    set_task = await start_pending_invocation(
        monkeypatch,
        service,
        Services.AI,
        "set_rate_limit",
        set_event,
        {"arg_text": "25"},
    )
    await confirm_task(group, set_event, set_task, message_id=187)
    assert service.rate_limit_per_hour == 25
    assert assistant.rate_limit_per_hour == 25


@pytest.mark.asyncio
async def test_ai_blacklist_and_context_reset_require_confirmation(monkeypatch, group):
    assistant = MemoryAssistant()
    service = _ai_service(group, assistant)

    denied_event = make_event("帮我拉黑成员12345678", user_id=MEMBER_ID, role="member", message_id=190)
    denied = await start_pending_invocation(
        monkeypatch, service, Services.AI, "add_blacklist", denied_event, {"arg_text": "12345678"}
    )
    denied_result = await asyncio.wait_for(denied, timeout=2)
    assert not denied_result["success"]
    assert assistant.black_list == []

    add_event = make_event("帮我拉黑成员12345678", message_id=192)
    add_task = await start_pending_invocation(
        monkeypatch, service, Services.AI, "add_blacklist", add_event, {"arg_text": "12345678"}
    )
    assert assistant.black_list == []
    await confirm_task(group, add_event, add_task, message_id=193)
    assert assistant.black_list == [12345678]

    remove_event = make_event("解除拉黑成员12345678", message_id=194)
    remove_task = await start_pending_invocation(
        monkeypatch, service, Services.AI, "remove_blacklist", remove_event, {"arg_text": "12345678"}
    )
    await confirm_task(group, remove_event, remove_task, message_id=195)
    assert assistant.black_list == []

    class DialogAssistant(AIAssistantDialogRuntimeMixin):
        def __init__(self):
            self.msg_list = [
                {"role": "system", "content": "雪豹"},
                {"role": "user", "content": "保留的旧对话"},
            ]
            self.replies = []

        async def send(self, message, *args, **kwargs):
            self.replies.append(str(message))

    dialog = DialogAssistant()
    service.get_ai_assistant = lambda _event: dialog
    reset_event = make_event("清空这段对话", message_id=196)
    reset_task = await start_pending_invocation(
        monkeypatch, service, Services.AI, "reset_conversation", reset_event, {}
    )
    assert len(dialog.msg_list) == 2
    await confirm_task(group, reset_event, reset_task, message_id=197)
    assert len(dialog.msg_list) == 1
    assert dialog.msg_list[0]["role"] == "system"
    assert len(dialog.replies) == 1


def _vision_service(group, group_db, initial_points=3):
    group_db.insert_ledger(
        user_id=HOST_ID,
        currency="points",
        delta=initial_points,
        reason="seed",
        idempotency_key=f"vision-seed:{initial_points}",
    )
    service = object.__new__(VisionService)
    service.group = group
    service._config = {"enabled": True}
    service.is_feature_enabled = lambda *args, **kwargs: True
    return service


@pytest.mark.asyncio
async def test_generate_image_confirmation_charges_once(monkeypatch, group):
    service = _vision_service(group, group.db, 3)
    submitted = []

    async def submit(_group, **kwargs):
        submitted.append(kwargs)
        return {"success": True, "delivered": True, "message": "已提交"}

    monkeypatch.setattr("src.services._vision.image_jobs.submit_image_job", submit)
    event = make_event("画一幅雪山日出", message_id=200)
    task = await start_pending_invocation(
        monkeypatch,
        service,
        Services.Vision,
        "generate_image_cmd",
        event,
        {"arg_text": "雪山日出"},
    )
    assert group.db.get_balance(user_id=HOST_ID, currency="points") == 3
    assert not submitted
    assert len(group.sent) == 1
    result = await confirm_task(group, event, task, message_id=201)
    assert result["success"]
    assert group.db.get_balance(user_id=HOST_ID, currency="points") == 2
    assert len(submitted) == 1
    assert submitted[0]["prompt"] == "雪山日出"
    assert submitted[0]["user_id"] == HOST_ID
    assert group.db.conn.execute(
        "SELECT COUNT(*) FROM points_ledger WHERE reason='vision_generate_image'"
    ).fetchone()[0] == 1


@pytest.mark.asyncio
async def test_generate_image_failure_refunds_once(monkeypatch, group):
    service = _vision_service(group, group.db, 2)

    async def fail(_group, **_kwargs):
        raise RuntimeError("upstream down")

    monkeypatch.setattr("src.services._vision.image_jobs.submit_image_job", fail)
    event = make_event("画一幅雪山日出", message_id=210)
    task = await start_pending_invocation(
        monkeypatch,
        service,
        Services.Vision,
        "generate_image_cmd",
        event,
        {"arg_text": "雪山日出"},
    )
    result = await confirm_task(group, event, task, message_id=211)
    assert not result["success"]
    assert group.db.get_balance(user_id=HOST_ID, currency="points") == 2
    assert group.db.conn.execute(
        "SELECT COUNT(*) FROM points_ledger WHERE ref_type='points_refund'"
    ).fetchone()[0] == 1
    assert "积分已退回" in str(group.sent[-1][0])


@pytest.mark.asyncio
async def test_meme_library_confirm_save_send_and_delete(monkeypatch, group):
    import src.services.meme as meme_module
    from src.services._ai import message_bridge

    MemeService = meme_module.MemeService
    service = object.__new__(MemeService)
    service.group = group
    service._config = {"enabled": True}
    service._library = MemeLibraryStore(group.group_path, GROUP_ID)
    service._describe_library_item = AsyncMock(return_value=("猫咪疑惑", ["猫猫", "疑惑"]))
    image_path = group.group_path / "source.png"
    image_bytes = _png_bytes("green")
    image_path.write_bytes(image_bytes)

    event = make_event("把这张图保存到群表情库，标签是猫猫", message_id=220)
    event.message = Message("猫猫") + MessageSegment.image(image_path.as_uri())
    event.raw_message = "把这张图保存到群表情库，标签是猫猫"
    task = await start_pending_invocation(
        monkeypatch, service, Services.Meme, "add_stored_meme", event, {"arg_text": "猫猫"}
    )
    assert service.library.stats()["items"] == 0
    await confirm_task(group, event, task, message_id=221)
    assert service.library.stats()["items"] == 1
    item = service.library.search("猫猫")[0][0]
    assert item.tags == ("猫猫", "疑惑")
    stored_path = service.library.path_for(item)
    assert stored_path.read_bytes() == image_bytes

    sent_media = []

    class FakeUniImage:
        def __init__(self, raw):
            self.raw = raw

        async def send(self):
            sent_media.append(self.raw)
            return {"message_id": 900}

    monkeypatch.setattr(meme_module.UniMessage, "image", staticmethod(lambda raw: FakeUniImage(raw)))
    monkeypatch.setattr(message_bridge, "record_group_media_output", Mock())
    group.sent.clear()
    from src.support.tool_delivery import capture_delivery

    with capture_delivery() as deliveries:
        send_result = await invoke_command(
            registry.service_manager,
            Services.Meme,
            "send_stored_meme",
            {"arg_text": str(item.id)},
            command_context(make_event(str(item.id), message_id=222)),
        )
    assert send_result["success"], send_result
    assert deliveries == [{
        "kind": "image",
        "message_id": 900,
        "has_text": False,
        "progress": False,
        "media": ["image"],
    }]
    assert sent_media == [image_bytes]
    assert group.sent == []

    delete_event = make_event(f"删除表情库里的第{item.id}个表情", message_id=224)
    delete_task = await start_pending_invocation(
        monkeypatch, service, Services.Meme, "delete_stored_meme", delete_event, {"arg_text": str(item.id)}
    )
    assert stored_path.exists()
    delete_result = await confirm_task(group, delete_event, delete_task, message_id=225)
    assert delete_result["pending"] is True
    assert not delete_result["success"]
    assert not stored_path.exists()
    assert service.library.get(item.id) is None
    assert service._state_entry("blocked_digest", item.sha256) is True


@pytest.mark.asyncio
async def test_who_is_spy_flow_confirms_charges_and_delivers_private_words(monkeypatch, group):
    import src.services.who_is_spy as spy_module

    manager = get_spy_manager()
    manager.lobbies.pop(GROUP_ID, None)
    manager.active.pop(GROUP_ID, None)
    group.db.insert_ledger(
        user_id=HOST_ID,
        currency="points",
        delta=10,
        reason="seed",
        idempotency_key="spy-seed",
    )
    service = object.__new__(WhoIsSpyService)
    service.group = group
    service._config = {"enabled": True}
    private_messages = []
    bot = SimpleNamespace(
        send_private_msg=AsyncMock(
            side_effect=lambda **kwargs: private_messages.append(kwargs)
        )
    )
    monkeypatch.setattr(spy_module.nonebot, "get_bot", lambda: bot)

    async def send_group(game, message):
        await group.send_msg(message)

    monkeypatch.setattr(spy_module, "send_group", send_group)

    await service.start_who_is_spy(make_event("谁是卧底 4 AI", message_id=230), Message("4 AI"))
    lobby = manager.lobby_for(GROUP_ID)
    assert lobby and lobby.target_count == 4 and lobby.ai_enabled is True
    await service.join_spy(make_event("报名卧底", message_id=231))
    assert HOST_ID in lobby.players
    assert len(private_messages) == 1

    begin_event = make_event("开始卧底", message_id=232)
    begin = asyncio.create_task(service.begin_spy(begin_event))
    for _ in range(20):
        await asyncio.sleep(0)
        if authorization._pending:
            break
    assert manager.game_for(GROUP_ID) is None
    assert group.db.get_balance(user_id=HOST_ID, currency="points") == 10
    await confirm_task(group, begin_event, begin, message_id=233)

    game = manager.game_for(GROUP_ID)
    assert game is not None
    assert len(game.ai_players) == 3
    assert group.db.get_balance(user_id=HOST_ID, currency="points") == 4
    assert len(private_messages) == 2
    assert "你的词是" in private_messages[-1]["message"]
    assert sum("谁是卧底开始" in str(message) for message, _kwargs in group.sent) == 1

    await service.stop_spy(make_event("结束卧底", message_id=234))
    if game.task:
        await asyncio.sleep(0)
        if not game.task.done():
            game.task.cancel()
        await asyncio.gather(game.task, return_exceptions=True)
    assert manager.game_for(GROUP_ID) is None


@pytest.mark.asyncio
async def test_hidden_governance_entries_do_not_mutate_real_database(monkeypatch, group):
    monkeypatch.setattr(tool_registry, "tools", {})
    register_operations()
    service = object.__new__(VoteService)
    service.group = group
    service._config = {"enabled": True}
    bind_service(monkeypatch, service)
    cases = [
        ("initialize_governance", "治理初始化", "雪豹，帮我治理初始化"),
        ("create_emergency_protection", "发起紧急防护", "雪豹，帮我发起紧急防护"),
        ("governance_ban", "治理禁言", "雪豹，帮我治理禁言"),
        ("governance_kick", "治理放逐", "雪豹，帮我治理放逐"),
    ]
    for index, (action, command, raw) in enumerate(cases):
        event = make_event(raw, message_id=240 + index)
        context = {**command_context(event), "service_manager": registry.service_manager}
        found = await tool_registry.execute_tool(
            "discover_operations", {"query": command}, context
        )
        action_id = f"{Services.Vote.value}.{action}"
        assert action_id not in [row["action_id"] for row in found["data"]]
        denied = await tool_registry.execute_tool(
            "perform_operation", {"action_id": action_id}, context
        )
        assert not denied["success"]
    for table in ("governance_cases", "governance_roles", "audit_events"):
        count = group.db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        assert count == 0
    assert group.actions == []
    assert group.sent == []


@pytest.mark.asyncio
async def test_restricted_bison_proxy_cannot_mutate_real_config(monkeypatch, tmp_path, group):
    import src.services.bison as bison_module

    config_path = tmp_path / "bison_proxy.json"
    apply_proxy = Mock(side_effect=AssertionError("受限入口不应应用代理"))
    monkeypatch.setattr(bison_module, "BISON_RUNTIME_CONFIG_PATH", config_path)
    monkeypatch.setattr(bison_module, "_apply_bison_proxy", apply_proxy)
    monkeypatch.setattr(tool_registry, "tools", {})
    register_operations()

    service = object.__new__(BisonService)
    service.group = group
    service._config = {"enabled": True}
    bind_service(monkeypatch, service)
    event = make_event("雪豹，帮我设置Bison代理 http://127.0.0.1:7890", message_id=250)
    context = {**command_context(event), "service_manager": registry.service_manager}
    found = await tool_registry.execute_tool("discover_operations", {"query": "设置Bison代理"}, context)
    action_id = f"{Services.Bison.value}.set_bison_proxy"
    assert action_id not in [row["action_id"] for row in found["data"]]
    denied = await tool_registry.execute_tool(
        "perform_operation",
        {"action_id": action_id, "arg_text": "http://127.0.0.1:7890"},
        context,
    )
    assert not denied["success"]
    assert not config_path.exists()
    apply_proxy.assert_not_called()
    assert group.sent == []
