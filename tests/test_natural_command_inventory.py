"""冻结的 192 项逐条检查。保留真实注册、权限、工具分发和参数，隔离对外业务。"""
import asyncio
import inspect
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment


DOCS = Path(__file__).resolve().parents[1] / "docs" / "planning-artifacts"
MATRIX = (DOCS / "natural-language-command-matrix-20261226.md").read_text(encoding="utf-8")
CASES = [[cell.strip() for cell in row.strip("|").split("|")]
         for row in MATRIX.splitlines() if re.match(r"\| \d+ \|", row)]


def test_frozen_inventory():
    source = (DOCS / "natural-language-interaction-decisions-20261224.md").read_text(encoding="utf-8")
    original = []
    for line in source.splitlines():
        if line.startswith("### "):
            service = line.split()[1]
        if match := re.match(r"\| \[([^\]]+)\].*? \| (可见|隐藏) \|", line):
            original.append((service, match[1], match[2]))
    assert len(CASES) == len(original) == 192
    assert [int(row[0]) for row in CASES] == list(range(1, 193))
    assert [(k, c, "隐藏" if mode == "隐藏" else "可见") for _, k, c, mode, *_ in CASES] == original
    assert [sum(row[3] == mode for row in CASES) for mode in ("通用", "隐藏", "受限")] == [139, 46, 7]


@pytest.fixture(scope="module")
def runtime():
    import bot  # noqa: F401
    from src.services.registry import service_manager
    return service_manager


def build_event(raw, media="", *, role="owner"):
    msg = Message(raw)
    if media == "图片":
        msg.append(MessageSegment.image("example.jpg"))
    if media.startswith("@"):
        msg.append(MessageSegment.at(media[1:]))
    event = GroupMessageEvent(time=0, self_id=99, post_type="message", message_type="group",
                              sub_type="normal", user_id=7, group_id=123, message_id=42,
                              message=msg, raw_message=raw, font=0,
                              sender={"user_id": 7, "nickname": "测试", "role": role})
    if media.startswith("引用"):
        segment = {"引用图片": MessageSegment.image("example.jpg"),
                   "引用音频": MessageSegment.record("example.amr"),
                   "引用卡片": MessageSegment.json("{}")}[media]
        object.__setattr__(event, "reply", SimpleNamespace(message_id=41, message=Message(segment)))
    return event


@pytest.fixture
def simulation(monkeypatch, runtime):
    from src.services import registry
    from src.services.operations import register_operations
    from src.support.core import tool_registry
    monkeypatch.setattr(tool_registry, "tools", {})
    register_operations()
    group = SimpleNamespace(get_group_member_info=AsyncMock(return_value={"role": "owner"}), send_msg=AsyncMock())
    service = SimpleNamespace(group=group, enabled=True, tools_enable=True, participation_mode="natural",
                              voice_enable=False, music_enable=True, thinking_enable=False, rate_limit_enable=True)
    monkeypatch.setattr(runtime, "get_group", lambda *a, **kw: group)
    monkeypatch.setattr(runtime, "get_service", AsyncMock(return_value=service))
    calls = []

    async def capture(*, group_id, service_enum, action, **kwargs):
        assert group_id == 123
        method = getattr(runtime._service_classes[service_enum], action)
        sig = inspect.signature(method)
        sig.bind(service, **{k: v for k, v in kwargs.items() if k in sig.parameters})
        calls.append((service_enum, action, kwargs))
        return {"success": True}

    monkeypatch.setattr(registry, "run_service", capture)
    return SimpleNamespace(manager=runtime, service=service, calls=calls, tools=tool_registry, group=group,
                           matcher=SimpleNamespace(stop_propagation=Mock()), bot=SimpleNamespace(self_id="99"))


@pytest.mark.parametrize("case", CASES, ids=[f"{row[0]}-{row[1]}" for row in CASES])
def test_natural_route(case, simulation):
    from src.services.local_interactions import group_request
    from src.services.natural_commands import request_for_event
    from src.support.core import Services
    number, service, command, mode, raw, argument, media = case
    sim = simulation
    kind = Services[service]
    cls = sim.manager._service_classes[kind]
    methods = [name for name in dir(cls) if getattr(getattr(cls, name), "__service_action__", {}).get("cmd") == command]
    assert len(methods) == 1, (command, methods)
    action = methods[0]
    action_id = f"{kind.value}.{action}"
    event = build_event(raw, media)
    context = dict(event=event, bot=sim.bot, matcher=sim.matcher, user_id=7, self_id=99, group_id=123,
                   service_manager=sim.manager, message=raw)

    def check_call():
        assert len(sim.calls) == 1, (command, sim.group.send_msg.call_args_list)
        target, method, kwargs = sim.calls.pop()
        assert (target, method) == (kind, action)
        assert kwargs["event"] is event
        assert kwargs["bot"] is sim.bot and kwargs["matcher"] is sim.matcher
        arg = kwargs.get("arg", Message())
        assert arg.extract_plain_text().strip() == argument
        if media == "图片" and "arg" in inspect.signature(getattr(cls, action)).parameters:
            assert any(seg.type == "image" for seg in arg)
        if media.startswith("@"):
            assert [str(seg.data["qq"]) for seg in arg if seg.type == "at"] == [media[1:]]

    async def run():
        discovery = await sim.tools.execute_tool("discover_operations", {"query": raw}, context)
        assert discovery["success"], discovery
        found = [row["action_id"] for row in discovery["data"]]
        request = request_for_event(event)
        if mode != "通用":
            exact = await sim.tools.execute_tool("discover_operations", {"query": command}, context)
            assert action_id not in [row["action_id"] for row in exact["data"]]
            assert action_id not in found
            assert request is None or request.command != command
            result = await sim.tools.execute_tool("perform_operation", {"action_id": action_id}, context)
            assert not result["success"] and not sim.calls
            return
        assert request and (request.command, request.argument) == (command, argument), (raw, request)
        assert found[:1] == [action_id], (command, found)
        result = await sim.tools.execute_tool("perform_operation", {"action_id": found[0]}, context)
        assert result["success"], (command, result)
        check_call()
        if command == "识别图片" and media == "引用图片":
            # 当前图片交给主模型原生理解，不能被本地指令拦截。
            assert not await group_request(sim.manager, sim.bot, event, sim.matcher)
            sim.matcher.stop_propagation.assert_not_called()
            from src.services._ai.native_media import native_content
            event.reply.message[0].data["url"] = "https://example.org/example.jpg"
            parts = await native_content(context, "deepseek-v4-flash", None)
            assert [p["image_url"]["url"] for p in parts if p["type"] == "image_url"] == ["https://example.org/example.jpg"]
            return
        assert await group_request(sim.manager, sim.bot, event, sim.matcher)
        sim.matcher.stop_propagation.assert_called_once()
        if number == "116":
            assert not sim.calls and "目标状态" in sim.group.send_msg.call_args.args[0]
        else:
            check_call()

    asyncio.run(run())


@pytest.mark.parametrize("case", [case for case in CASES if case[3] == "通用"],
                         ids=[f"{row[0]}-{row[1]}" for row in CASES if row[3] == "通用"])
def test_native_dispatch_and_confirmation(case, runtime, monkeypatch):
    """运行原分发器、权限和预演。只替换最后的业务处理器、菜单展示和外部状态。"""
    from functools import wraps
    from src.services import menu_navigation, who_is_spy
    from src.services.natural_commands import SERVICE_PAGES
    from src.services.operations import invoke_command
    from src.support import achievements, authorization
    from src.support.core import Services

    number, service, command, _, raw, argument, media = case
    kind = Services[service]
    cls = runtime._service_classes[kind]
    target = next(item.handler_name for item in runtime.get_service_commands(kind) if item.cmd == command)
    instance = object.__new__(cls)
    instance._config = dict(cls.default_config)
    instance._config.update(enabled=True, tools_enable=False, voice_enable=False, music_enable=True,
                            rate_limit_enable=True, thinking_enable=False, participation_mode="natural")
    instance.allowed_governance_group_ids = {123}
    instance.duplicate_files = AsyncMock(return_value=[("f1", "群文件")])
    db = SimpleNamespace(get_service_config=lambda name: {"enabled": True}, get_balance=lambda **kw: 50)
    group = SimpleNamespace(db=db, group_id=123, self_id=99, send_msg=AsyncMock(return_value={"message_id": 88}),
                            get_group_member_info=AsyncMock(return_value={"role": "owner", "title": "成就一"}))
    instance.group = group
    monkeypatch.setattr(runtime, "get_service", AsyncMock(return_value=instance))
    monkeypatch.setattr(runtime, "get_group", lambda *a, **kw: group)
    monkeypatch.setattr(authorization, "_seen", {})
    monkeypatch.setattr(authorization, "_pending", {})
    monkeypatch.setattr(achievements, "achievement_by_title", lambda name: SimpleNamespace(title=name, achievement_id=1))
    monkeypatch.setattr(achievements, "has_achievement", lambda *args: True)
    room = SimpleNamespace(host_id=7)
    monkeypatch.setattr(who_is_spy, "get_spy_manager", lambda: SimpleNamespace(game_for=lambda gid: room))
    render = AsyncMock()
    monkeypatch.setattr(menu_navigation, "open_service_navigation", render)
    calls = []
    method = getattr(instance, target)

    @wraps(method)
    async def handle(**kwargs):
        inspect.signature(method).bind(**kwargs)
        calls.append(kwargs)
        return {"success": True}

    setattr(instance, target, handle)
    event = build_event(raw, media)
    context = dict(bot=SimpleNamespace(self_id="99"), matcher=Mock(), event=event, message=raw)

    async def run():
        result = await invoke_command(runtime, kind, target, {}, context)
        if command in SERVICE_PAGES or command == "农场":
            assert not calls
            render.assert_awaited_once_with(runtime, event, context["matcher"], kind, detach=True)
            return
        # 这些入口在收集最终业务参数前，分发层不能提前发出确认。
        deferred = {4, 6, 8, 11, 79, 81, 82, 91, 139, 151, 152, 153, 171, 176, 177, 178, 179, 182, 183, 184}
        preview = {2, 3, 7, 9, 10, 12, 13, 17, 27, 30, 32, 33, 70, 72, 73, 74, 75, 92, 96, 97,
                   111, 113, 114, 115, 116, 117, 118, 120, 121, 122, 133, 134, 143, 149, 155, 161, 189}
        if int(number) in preview:
            assert not calls and result.get("pending"), (command, result, group.send_msg.call_args_list)
            reply = build_event("确认")
            assert len(authorization.candidates(reply)) == 1
            if media.startswith("引用"):
                assert not authorization.candidates(event)
                object.__setattr__(reply, "reply", SimpleNamespace(message_id=88))
            reply.message_id = 43
            assert await authorization.respond(reply)
            assert not await authorization.respond(reply)
        elif int(number) in deferred:
            assert not authorization.candidates(event)
        assert len(calls) == 1, (command, result, group.send_msg.call_args_list)
        if argument:
            assert calls[0]["arg"].extract_plain_text() == argument

    asyncio.run(run())


@pytest.mark.parametrize("text", [
    "雪豹，先别替我买三包牧草种子", "他说想开一局狼人杀", "能不能解释一下开一局海龟汤要多少积分",
    "雪豹，假如我清空本群的点赞记录", "查看删除重名文件", "看看关闭每日词云", "帮我查看关闭语音", "帮我看看开一局狼人杀",
    "雪豹，我不想开启工具调用", "帮我画一张雪山，再画一张草原", "/开通农场", "我们今天去农场了",
])
def test_no_local_dispatch(text, simulation):
    from src.services.local_interactions import group_request
    sim = simulation
    assert not asyncio.run(group_request(sim.manager, sim.bot, build_event(text), sim.matcher))
    assert not sim.calls
    sim.matcher.stop_propagation.assert_not_called()


@pytest.mark.parametrize(("text", "tool", "args"), [
    ("雪豹，开一局海龟汤", "start_turtle_soup", {}),
    ("帮我开一局单人海龟汤，你来主持", "start_turtle_soup", {}),
    ("雪豹，看看这局海龟汤的线索", "play_turtle_soup", {"action": "records"}),
    ("给我看看海龟汤的汤面", "play_turtle_soup", {"action": "surface"}),
    ("帮我结束这局海龟汤", "play_turtle_soup", {"action": "end"}),
])
def test_turtle_soup_uses_public_tools(text, tool, args, simulation, monkeypatch):
    from src.services.local_interactions import group_request
    sim = simulation
    run = AsyncMock(return_value={"success": True, "terminal": True})
    monkeypatch.setattr(sim.tools, "execute_tool", run)
    event = build_event(text)
    assert asyncio.run(group_request(sim.manager, sim.bot, event, sim.matcher))
    assert not sim.calls
    assert run.await_args.args[:2] == (tool, args)
    assert run.await_args.args[2]["event"] is event


@pytest.mark.parametrize(("text", "expected"), [
    ("帮我把他禁言2小时，刷屏", "12345678 2小时 刷屏"),
    ("雪豹，放逐成员，连续刷屏", "12345678 连续刷屏"),
    ("帮我把他的好感度调到80", "80"),
    ("帮我拉黑成员", ""),
    ("帮我解除拉黑成员", ""),
    ("帮我把学习提醒绑定给", ""),
])
def test_real_at_target(text, expected, simulation):
    from src.services.local_interactions import group_request
    sim = simulation
    event = build_event(text, "@12345678")
    assert asyncio.run(group_request(sim.manager, sim.bot, event, sim.matcher))
    assert len(sim.calls) == 1
    arg = sim.calls[0][2]["arg"]
    assert arg.extract_plain_text() == expected
    if not expected.startswith("12345678"):
        assert [str(seg.data["qq"]) for seg in arg if seg.type == "at"] == ["12345678"]


@pytest.mark.parametrize(("text", "media"), [
    ("帮我拉黑成员12345678", "@12345679"), ("帮我把他的好感度调到110", "@12345678"),
    ("帮我把他的好感度调到80", ""), ("帮我把成员12345678禁言2小时", "@12345679"),
])
def test_ambiguous_or_invalid_target_stops(text, media, simulation):
    from src.services.local_interactions import group_request
    sim = simulation
    event = build_event(text, media)
    assert asyncio.run(group_request(sim.manager, sim.bot, event, sim.matcher))
    assert not sim.calls
    sim.group.send_msg.assert_awaited_once()


@pytest.mark.parametrize(("command", "argument", "media"), [
    ("设置好感度", "80", "@12345678"), ("拉黑", "", "@12345678"), ("绑定提醒用户", "", "@12345678"),
    ("表情库添加", "", "引用图片"), ("表情库添加", "猫猫", "图片"), ("下载歌曲", "", "引用卡片"),
    ("扒谱", "", "引用音频"), ("塔罗牌", "", ""), ("谁是卧底", "", ""),
])
def test_native_argument_preserves_context(command, argument, media, runtime):
    from src.services.command_arguments import prepare_argument
    event = build_event(argument, media)
    group = SimpleNamespace(send_msg=AsyncMock())
    service = SimpleNamespace(_should_prompt_for_arg=Mock(side_effect=AssertionError("已有参数，不应再次追问")))
    item = next(c for kind in runtime._service_classes for c in runtime.get_service_commands(kind) if c.cmd == command)
    result = asyncio.run(prepare_argument(runtime, group, event, service, item, event.get_message(), None))
    assert result is not None
    assert result.extract_plain_text() == argument
    assert [seg for seg in result if seg.type != "text"] == [seg for seg in event.get_message() if seg.type != "text"]
    group.send_msg.assert_not_awaited()


@pytest.mark.parametrize("media", ["图片", "引用图片"])
def test_image_uses_original_or_reply(media, runtime, monkeypatch):
    from src.services._vision import commands
    event = build_event("描述一下这张照片", media)
    service = SimpleNamespace(group=SimpleNamespace(send_msg=AsyncMock()), _describe_image_api=AsyncMock(return_value="雪山"))
    monkeypatch.setattr(commands, "wait_for_event", AsyncMock(side_effect=AssertionError("不能要求重发图片")))
    monkeypatch.setattr(commands, "wait_for", AsyncMock(return_value="跳过"))
    asyncio.run(commands.VisionCommandMixin.describe_image_cmd(service, event))
    service._describe_image_api.assert_awaited_once_with("example.jpg", None)


@pytest.mark.parametrize(("approve", "role", "saved"), [
    (False, "owner", False), (True, "member", False), (True, "owner", True),
])
def test_file_background_checks_image_and_permission(approve, role, saved, runtime, monkeypatch, tmp_path):
    from src.services import file
    from src.support import authorization
    event = build_event("更换群文件背景图", "引用图片")
    event.reply.message[0].data["url"] = "https://example.invalid/new.jpg"
    group = SimpleNamespace(custom_path=tmp_path, send_msg=AsyncMock(),
                            get_group_member_info=AsyncMock(return_value={"role": role}))
    service = SimpleNamespace(group=group, enabled=True, is_feature_enabled=lambda action: True, background="before")
    save = AsyncMock()
    monkeypatch.setattr(file, "download_image", save)

    async def confirm(group, origin, subject, detail):
        assert origin is event and "41" in detail and "123" in detail
        save.assert_not_awaited()
        return approve

    monkeypatch.setattr(authorization, "confirm", confirm)
    asyncio.run(file.FileService.change_background(service, event))
    assert save.await_count == int(saved)
    assert (service.background != "before") == saved


def test_switch_already_at_target_and_permission_change(runtime, monkeypatch):
    from src.services.operations import invoke_command
    from src.support import authorization
    from src.support.core import Services
    cls = runtime._service_classes[Services.AI]
    instance = object.__new__(cls)
    instance._config = dict(cls.default_config, enabled=True, voice_enable=True)
    group = SimpleNamespace(group_id=123, self_id=99, send_msg=AsyncMock(return_value={"message_id": 51}),
                            get_group_member_info=AsyncMock(return_value={"role": "owner"}))
    instance.group = group
    monkeypatch.setattr(runtime, "get_service", AsyncMock(return_value=instance))
    monkeypatch.setattr(authorization, "_seen", {})
    monkeypatch.setattr(authorization, "_pending", {})

    async def run():
        event = build_event("帮我开启语音回复")
        result = await invoke_command(runtime, Services.AI, "toggle_voice", {}, {"event": event})
        assert result.get("message") == "unchanged"
        assert not authorization.candidates(event)
        event = build_event("帮我关闭语音回复")
        result = await invoke_command(runtime, Services.AI, "toggle_voice", {}, {"event": event})
        assert result.get("pending") and instance.voice_enable
        group.get_group_member_info.return_value = {"role": "member"}
        reply = build_event("确认")
        reply.message_id = 43
        await authorization.respond(reply)
        assert instance.voice_enable

    asyncio.run(run())

def test_member_catalog_and_governance_availability(simulation):
    from src.services.operations import catalog
    sim = simulation
    sim.group.get_group_member_info.return_value = {"role": "member"}
    event = build_event("看看可用功能", role="member")
    context = dict(service_manager=sim.manager, event=event, bot=sim.bot)
    admin_only = {2, 3, 4, 6, 7, 9, 11, 12, 32, 33, 74, 75, 91, 92, 95, 96, 97, 111, 113, 114,
                  115, 116, 117, 118, 120, 121, 122, 133, 134, 143, 149, 150}

    async def run():
        available = {(kind.name, cmd.cmd) async for kind, cmd, *_ in catalog(context)}
        for number, kind, command, mode, *_ in CASES:
            assert ((kind, command) in available) == (mode == "通用" and int(number) not in admin_only), command
        sim.service.check_service_availability = AsyncMock(return_value=(False, "未获授权"))
        assert not [cmd async for kind, cmd, *_ in catalog(context) if kind.name == "Vote"]

    asyncio.run(run())


@pytest.mark.parametrize(("raw", "cmd", "arg", "target"), [
    ("雪豹，请把背景音乐关掉", "BGM开关", "", False),
    ("帮我把语音回复设置为开启", "语音开关", "", True),
    ("帮我把聊天模式设置为安静模式", "聊天模式", "", False),
    ("帮我念一下：走吧！", "说", "走吧！", None),
    ("看看今天的运势", "今日运势", "", None),
    ("帮我查看签到", "个人中心", "", None),
    ("看看2026-07-01到2026-07-03的词云", "历史词云", "2026-07-01~2026-07-03", None),
])
def test_natural_variants(raw, cmd, arg, target):
    from src.services.natural_commands import interpret, Request
    assert interpret(raw) == Request(cmd, arg, target)


@pytest.mark.parametrize(("command", "answer", "media", "expected"), [
    ("购买种子", "买三包牧草种子", "", "牧草 3"),
    ("购买种子", "看看我的积分", "", None),
    ("购买种子", "我在路上", "", None),
    ("设置限频", "把聊天限频设为每小时20次", "", "20"),
    ("拉黑", "", "@12345678", ""),
    ("表情库添加", "", "图片", ""),
    ("表情库添加", "把这张图保存到群表情库，标签是猫猫", "引用图片", "猫猫"),
    ("生成图片", "画一幅雪山日出", "", "雪山日出"),
])
def test_followup_uses_current_command(command, answer, media, expected, runtime):
    from src.services.command_arguments import followup_argument
    event = build_event(answer, media)
    argument = followup_argument(command, event)
    if expected is None:
        assert argument is None
    else:
        assert argument.extract_plain_text() == expected
        assert [seg for seg in argument if seg.type != "text"] == [seg for seg in event.get_message() if seg.type != "text"]


def test_native_followup_keeps_reply_source(runtime, monkeypatch):
    from src.services import menu_navigation
    from src.services.command_arguments import prepare_argument
    from src.support.core import Services
    origin = build_event("/表情库添加")
    selected = build_event("把这张图保存到群表情库，标签是猫猫", "引用图片")
    selected.message_id = 43
    group = SimpleNamespace(send_msg=AsyncMock())
    service = SimpleNamespace(_should_prompt_for_arg=lambda command: True)
    item = next(c for c in runtime.get_service_commands(Services.Meme) if c.cmd == "表情库添加")
    monkeypatch.setattr(menu_navigation, "wait_menu_event", AsyncMock(return_value=selected))
    kwargs = {"event": origin}
    result = asyncio.run(prepare_argument(runtime, group, origin, service, item, Message(), Services.Meme,
                                          call_kwargs=kwargs))
    assert kwargs["event"] is selected and selected.reply.message_id == 41
    assert result.extract_plain_text() == "猫猫"


def test_native_media_delivery_relays_through_model_not_fixed_template(monkeypatch):
    from src.services._ai import model_requests
    from src.services.natural_commands import _relay_native_result

    class Assistant:
        model = "deepseek-flash"
        _conversation_state = None

        @staticmethod
        def _get_client_for_model(model):
            return object()

    assistant = Assistant()
    manager = SimpleNamespace(
        get_service=AsyncMock(return_value=SimpleNamespace(
            enabled=True,
            get_ai_assistant=lambda event: assistant,
        ))
    )
    captured = []

    async def create(client, **kwargs):
        captured.append(kwargs)
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="图片已经发给你了，其他内容暂时核实不到。")
        )])

    monkeypatch.setattr(model_requests, "create_completion", create)
    event = build_event("来张图")
    result = {
        "success": True,
        "delivered": True,
        "delivery": [{"kind": "message", "media": ["image"], "has_text": False}],
    }
    reply = asyncio.run(_relay_native_result(manager, event, result))
    assert reply.startswith("图片已经发给你了")
    assert captured and "只能陈述事实" in captured[0]["messages"][0]["content"]
    assert "暂时没有可核实的更多信息" not in reply

    async def fail(*args, **kwargs):
        raise RuntimeError("upstream down")

    monkeypatch.setattr(model_requests, "create_completion", fail)
    assert asyncio.run(_relay_native_result(manager, event, result)) == ""


@pytest.mark.parametrize("text", ["帮我买两包牧草种子", "把背景音乐关掉"])
def test_functional_uses_shared_request_parser(text):
    from src.services.natural_commands import interpret
    from src.services.operations import functional

    assert interpret(text, addressed=True)
    assert functional(text)


def test_group_request_parses_once_and_reuses_request(simulation, monkeypatch):
    from src.services import natural_commands, operations
    from src.services.local_interactions import group_request

    natural_commands._classify_text.cache_clear()
    original = natural_commands._interpret_text
    calls = []

    def counted(raw, *, addressed=False):
        calls.append((raw, addressed))
        return original(raw, addressed=addressed)

    def duplicate(*args, **kwargs):
        raise AssertionError("dispatch 后不应再次解析原话")

    monkeypatch.setattr(natural_commands, "_interpret_text", counted)
    monkeypatch.setattr(operations, "interpret", duplicate)
    event = build_event("帮我买两包苜蓿种子")

    assert asyncio.run(group_request(simulation.manager, simulation.bot, event, simulation.matcher))
    assert calls == [("帮我买两包苜蓿种子", False)]
    assert len(simulation.calls) == 1
