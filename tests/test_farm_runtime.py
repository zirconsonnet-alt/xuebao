import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services import farm
from src.vendors.nonebot_plugin_farm._vendor.farm_core import (
    Catalogue,
    FarmService as VendorFarmService,
    Identity,
    SQLiteStore,
)
from src.vendors.nonebot_plugin_farm._vendor.farm_core.domain import Plot, Receipt
from src.vendors.nonebot_plugin_farm._vendor.farm_core.pests import advance_plot


class FarmFailure(Exception):
    code = "nothing_to_harvest"


def event(message_id=10):
    return GroupMessageEvent(
        time=0,
        self_id=99,
        post_type="message",
        message_type="group",
        sub_type="normal",
        user_id=7,
        group_id=123,
        message_id=message_id,
        message=Message("收获"),
        raw_message="收获",
        font=0,
        sender={"user_id": 7, "nickname": "群友", "card": "农场主"},
    )


def service():
    value = object.__new__(farm.FarmService)
    value._config = {"enabled": True}
    value.group = SimpleNamespace(send_msg=AsyncMock(), send_forward_msg=AsyncMock())
    return value


def test_farm_identity_and_operation_scope_include_group():
    current = event()
    assert farm.FarmService._bot_scope(current) == "99:123"
    assert farm.FarmService._bot_scope(SimpleNamespace(self_id=99, group_id=456)) == "99:456"


def test_farm_service_has_no_steal_or_pest_commands():
    commands = {
        meta["cmd"]
        for attr in dir(farm.FarmService)
        if (method := getattr(farm.FarmService, attr, None))
        and (meta := getattr(method, "__service_action__", None))
    }
    assert "偷菜" not in commands
    assert "除虫" not in commands
    assert "收获" in commands
    tool = getattr(farm.FarmService.query_farm_core, "__ai_tool__")
    assert "不得购买" in tool["desc"]


def test_harvest_awards_once_for_positive_mature_quantity(monkeypatch):
    current = service()
    receipt = Receipt("op", "harvest", {"quantity": 3, "experience": 18,
        "account": {"point": 10, "vip_point": 0}, "level": 0,
        "harvested": [{"slot": 1, "name": "胡萝卜", "quantity": 3}]})
    engine = SimpleNamespace(harvest=AsyncMock(return_value=receipt))
    current._engine = AsyncMock(return_value=(engine, Identity("xuebao", "99:123", "qq", "7")))
    current._run = AsyncMock(return_value=b"farm")
    monkeypatch.setattr(farm, "_sessions", {})
    award = Mock(return_value={"awarded": 3})
    monkeypatch.setattr(farm, "award_farm_harvest", award)
    async def settle():
        engine, who = await current._engine(event())
        await current._execute(event(), engine, who, (farm.Step("harvest"),), farm._Session())
    asyncio.run(settle())
    nodes = current.group.send_forward_msg.await_args.args[0]
    assert "经营奖励 +3 积分" in nodes[0]["data"]["content"]
    assert "胡萝卜 ×3" in nodes[0]["data"]["content"]
    assert current.group.send_msg.await_args.args[0].type == "image"
    award.assert_called_once()
    assert award.call_args.kwargs["group_id"] == 123
    assert award.call_args.kwargs["user_id"] == 7


def test_harvest_without_mature_crop_does_not_award(monkeypatch):
    current = service()
    failing = AsyncMock(side_effect=FarmFailure())
    current._engine = AsyncMock(return_value=(
        SimpleNamespace(harvest=failing), Identity("xuebao", "99:123", "qq", "7")
    ))
    award = Mock()
    monkeypatch.setattr(farm, "award_farm_harvest", award)
    async def settle():
        engine, who = await current._engine(event())
        await current._execute(event(), engine, who, (farm.Step("harvest"),), farm._Session())
    asyncio.run(settle())
    current.group.send_msg.assert_awaited_once_with("当前没有成熟作物。")
    award.assert_not_called()


def test_farm_growth_engine_clears_pests_and_has_no_pest_loss():
    plant = SimpleNamespace(
        growth_seconds=100,
        regrowth_seconds=50,
        crop=3,
    )
    plot = Plot(
        slot=1,
        plant=plant,
        growth_remaining=10000,
        growth_updated_at=100,
        pest_count=3,
        pest_spawned=3,
        next_pest_at=150,
    )
    advanced = advance_plot(plot, 150)
    assert advanced.pest_count == 0
    assert advanced.pest_spawned == 0
    assert advanced.next_pest_at is None
    assert advanced.growth_remaining == 5000


def test_farm_growth_completion_clamps_elapsed_work_to_zero():
    plant = SimpleNamespace(
        growth_seconds=100,
        regrowth_seconds=50,
        crop=3,
    )
    plot = Plot(
        slot=1,
        plant=plant,
        growth_remaining=10000,
        growth_updated_at=100,
    )

    advanced = advance_plot(plot, 250)

    assert advanced.growth_remaining == 0
    assert advanced.mature_at == 200


def test_vendored_farm_core_keeps_same_qq_independent_between_groups(tmp_path):
    async def run():
        store = SQLiteStore(tmp_path / "farm.sqlite3")
        catalogue = Catalogue.bundled()
        await store.initialize(catalogue=catalogue)
        service_impl = VendorFarmService(store, catalogue, clock=lambda: 1_000_000)
        group_a = Identity("xuebao", "99:123", "qq", "7")
        group_b = Identity("xuebao", "99:456", "qq", "7")
        try:
            await service_impl.register(group_a, "甲群农场", "reg-a")
            await service_impl.register(group_b, "乙群农场", "reg-b")
            snapshot_a = await service_impl.snapshot(group_a)
            snapshot_b = await service_impl.snapshot(group_b)
            assert len(snapshot_a.plots) >= 3
            assert len(snapshot_b.plots) >= 3
            assert all(plot.pest_count == 0 for plot in snapshot_a.plots)
        finally:
            await store.close()

    asyncio.run(run())


def chat(text, mid=10):
    current = event(mid)
    current.raw_message = text
    current.message = current.original_message = Message(text)
    return current


async def setup_farm(monkeypatch, tmp_path, *, registered=True):
    runtime = farm.Runtime(tmp_path, deployment="xuebao", framework="nonebot")
    await runtime.store.initialize()
    runtime.started = True
    monkeypatch.setattr(farm, "get_farm_runtime", AsyncMock(return_value=runtime))
    monkeypatch.setattr(farm, "_sessions", {})
    monkeypatch.setattr(farm, "current_matcher", Mock())
    player = service()
    player._run = AsyncMock(return_value=b"image")
    who = Identity("xuebao", "99:123", "qq", "7")
    if registered:
        await runtime.service.register(who, "农场主", "reg")
    return player, runtime.service, who


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", ["好啊", "开通农场", "确认"])
async def test_first_visit_offers_only_registration_offline(monkeypatch, tmp_path, reply):
    player, engine, who = await setup_farm(monkeypatch, tmp_path, registered=False)
    del player._run
    player._interpret = AsyncMock(side_effect=AssertionError("开通确认不应依赖模型"))
    await player.my_farm(chat("/我的农场"))
    prompt = player.group.send_msg.await_args.args[0]
    assert all(word in prompt for word in ("6 块地", "500 农场币", "好啊", "/开通农场"))
    assert farm._session(event()).pending.steps == (farm.Step("register"),)
    with pytest.raises(ValueError, match="not_registered"):
        await engine.snapshot(who)
    other = chat(reply, 11)
    other.user_id += 1
    assert not farm._farm_message(other)
    assert farm._farm_message(chat(reply, 12))
    await player.farm_dialogue(chat(reply, 12))
    snap = await engine.snapshot(who)
    assert snap.account.point == 500 and len(snap.plots) == 6 and not snap.inventory
    player._interpret.assert_not_awaited()
    player.group.send_forward_msg.assert_awaited_once()
    assert farm._session(event()).pending is None
    assert farm._farm_message(chat("我要种胡萝卜", 13))
    await engine.store.close()


@pytest.mark.asyncio
async def test_registration_cancel_expire_disabled_and_query_tool(monkeypatch, tmp_path):
    player, engine, who = await setup_farm(monkeypatch, tmp_path, registered=False)
    del player._run
    await player.buy_seed(chat("/购买种子 胡萝卜 1"), Message("胡萝卜 1"))
    assert farm._session(event()).pending.steps == (farm.Step("register"),)
    await player.farm_dialogue(chat("取消", 11))
    assert not farm._farm_message(chat("好啊", 12))
    result = await player.query_farm_core("seeds", 7, 123, 99, 12, {"event": chat("雪豹看看种子", 12)})
    assert result["delivered"] and result["terminal"]
    session = farm._session(event())
    deadline = session.pending_until
    await player.farm_help(chat("/农场帮助", 13))
    assert session.expires >= deadline == session.pending_until
    session.pending_until = 0
    assert not farm._farm_message(chat("确认", 14))
    player._interpret = AsyncMock(return_value={"steps": [{"action": "buy", "name": "胡萝卜", "count": 1}]})
    await player.farm_dialogue(chat("雪豹给我买一颗胡萝卜", 15))
    assert farm._session(event()).pending.steps == (farm.Step("register"),)
    player._allowed = lambda name: name != "register_farm"
    await player.farm_dialogue(chat("好啊", 16))
    await player.my_farm(chat("/我的农场", 17))
    assert "关闭" in player.group.send_msg.await_args.args[0]
    with pytest.raises(ValueError, match="not_registered"):
        await engine.snapshot(who)
    await engine.store.close()


@pytest.mark.asyncio
async def test_offline_views_forward_pages_and_enable_followups(monkeypatch, tmp_path):
    from src.services.command_arguments import prepare_argument
    from src.services.registry import service_manager
    player, engine, _ = await setup_farm(monkeypatch, tmp_path)
    assert "地块编号" in player.farm_plots.__service_action__["aliases"]
    for handler, view in (("farm_shop", "shop"), ("farm_details", "details"), ("seeds", "seeds"), ("crops", "crops")):
        command = next(c for c in service_manager.get_service_commands(farm.Services.Farm) if c.handler_name == handler)
        assert command.need_arg and not player._should_prompt_for_arg(command)
        for page in ("", "2"):
            farm._sessions.clear()
            origin = chat(f"/{command.cmd} {page}")
            arg = await prepare_argument(service_manager, player.group, origin, player, command, Message(page), farm.Services.Farm)
            await getattr(player, handler)(origin, arg)
            player._run.assert_awaited_with(origin, view, page)
            assert farm._farm_message(chat("再看看下一页", 11))
            assert view in farm._session(origin).context
            assert not farm._farm_message(chat("确认", 12))
    await engine.store.close()


@pytest.mark.asyncio
async def test_farm_argument_prompts_allow_exit_and_recovery(monkeypatch, tmp_path):
    from src.services import help_navigation, menu_navigation
    from src.services.command_arguments import prepare_argument
    from src.services.registry import service_manager
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    command = next(c for c in service_manager.get_service_commands(farm.Services.Farm) if c.cmd == "出售作物")
    monkeypatch.setattr(menu_navigation, "wait_menu_event", AsyncMock(return_value=chat("退出", 11)))
    monkeypatch.setattr(help_navigation, "send_feature_help_record", AsyncMock())
    async def prepare(value):
        return await prepare_argument(service_manager, player.group, chat("/出售作物 " + value),
                                      player, command, Message(value), farm.Services.Farm)
    assert await prepare("") is None
    assert "已取消" in player.group.send_msg.await_args.args[0]
    assert await prepare("胡萝卜 -1") is None
    help_navigation.send_feature_help_record.assert_awaited_once()
    assert farm._farm_message(chat("只卖一半行吗", 12))
    assert not farm._farm_message(chat("确认", 13))
    assert str(await prepare("胡萝卜 1")) == "胡萝卜 1"
    assert (await engine.snapshot(who)).account.point == 500
    await engine.store.close()


@pytest.mark.asyncio
async def test_offline_guidance_matches_real_commands(monkeypatch, tmp_path):
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    del player._run
    before = await engine.snapshot(who)
    await player.reclaim(chat("/开垦农场 条件"), Message("条件"))
    assert "/开垦农场" in player.group.send_msg.await_args.args[0]
    await player.reclaim(chat("/开垦农场 查一下"), Message("查一下"))
    await player.upgrade(chat("/土地升级 1 条件"), Message("1 条件"))
    assert "/土地升级 1" in player.group.send_msg.await_args.args[0]
    assert await engine.snapshot(who) == before
    for handler, expected in ((player.farm_shop, "/购买种子"), (player.seeds, "/种子商店"),
                              (player.crops, "/收获"), (player.farm_plots, "/农场详述")):
        await handler(event())
        result = player.group.send_msg.await_args.args[0]
        assert expected in result and "作物加锁" not in result
    for handler in (player.farm_shop, player.seeds, player.crops, player.farm_details):
        await handler(event(), Message("0"))
        assert "/" + handler.__service_action__["cmd"] + " 1" in player.group.send_msg.await_args.args[0]
    await engine.store.close()


def test_farm_dialogue_followup_offline_confirmation_and_scope(monkeypatch, tmp_path):
    async def run():
        player, engine, who = await setup_farm(monkeypatch, tmp_path)
        from src.services.registry import service_manager
        assistant = Mock(black_list=[])
        ai = SimpleNamespace(enabled=True, tools_enable=True, get_ai_assistant=lambda event: assistant)
        monkeypatch.setattr(service_manager, "get_service", AsyncMock(return_value=ai))
        monkeypatch.setattr(farm, "is_farm_turn", AsyncMock(side_effect=[True, False, True, True]))
        monkeypatch.setattr(farm, "model_request", AsyncMock(side_effect=[
            {"steps": [{"action": "buy", "name": "胡萝卜", "count": 2}]},
            {"steps": [{"action": "sow", "name": "胡萝卜", "count": 2}]},
            TimeoutError(),
        ]))
        await player.buy_seed(event(1), Message("胡萝卜 1"))
        assert farm._session(event()).pending
        await player.farm_dialogue(chat("确认", 2))
        player.group.send_forward_msg.reset_mock()
        player.group.send_msg.reset_mock()
        player._run.reset_mock()
        question = chat("雪豹，你给我买两个胡萝卜")
        assert farm._farm_message(question)
        await player.farm_dialogue(question)
        assert "326" in player.group.send_msg.await_args.args[0]
        assert (await engine.snapshot(who)).inventory[0].seeds == 1
        for field in ("self_id", "group_id", "user_id"):
            other = chat("确认", 11)
            setattr(other, field, 555)
            assert not farm._farm_message(other)
        await player.farm_dialogue(chat("今天去哪里吃饭", 11))
        assert player.group.send_msg.await_count == 1
        assert not farm._farm_message(chat("/收获"))
        assert farm._farm_message(chat("1"))
        await asyncio.gather(player.farm_dialogue(chat("1", 12)), player.farm_dialogue(chat("确认", 13)))
        assert (await engine.snapshot(who)).inventory[0].seeds == 3
        assert player.group.send_forward_msg.await_count == player._run.await_count == 1
        assert farm._farm_message(chat("把它种了"))
        await player.farm_dialogue(chat("雪豹，你给我把它种了", 14))
        assert "播种 胡萝卜 ×2" in player.group.send_msg.await_args.args[0]
        await player.farm_dialogue(chat("好", 15))
        snap = await engine.snapshot(who)
        assert sum(bool(p.plant) for p in snap.plots) == 2
        assert snap.inventory[0].seeds == 1
        assert farm.model_request.await_count == 2
        assert "最近实际购买" in farm.model_request.await_args.args[-1]
        await player.farm_dialogue(chat("雪豹，帮我规划农场", 16))
        assert "/农场帮助" in str(player.group.send_msg.await_args.args[0])
        await engine.store.close()
    asyncio.run(run())


def test_farm_adjust_cancel_expiry_and_stale_plan(monkeypatch, tmp_path):
    async def run():
        player, engine, who = await setup_farm(monkeypatch, tmp_path)
        player._interpret = AsyncMock(return_value={"steps": [{"action": "buy", "name": "胡萝卜", "count": 2}]})
        await player.farm_dialogue(chat("雪豹，买两个胡萝卜"))
        player._interpret.return_value = {"steps": [{"action": "buy", "name": "胡萝卜", "count": 1}]}
        await player.farm_dialogue(chat("改成一个", 11))
        assert "×1" in player.group.send_msg.await_args.args[0]
        context = farm._session(event()).context
        assert "买两个胡萝卜" in context and "改成一个" in context
        assert (await engine.snapshot(who)).account.point == 500
        await player.farm_dialogue(chat("2", 12))
        assert not farm._farm_message(chat("好"))
        await player.farm_dialogue(chat("雪豹，买一个胡萝卜", 13))
        session = farm._session(event())
        assert 299 < session.expires - farm.time.monotonic() <= 300
        session.expires -= 301
        assert not farm._farm_message(chat("确认"))
        assert not farm._farm_message(chat("再买三个"))
        assert (await engine.snapshot(who)).account.point == 500
        await player.farm_dialogue(chat("雪豹，买一个胡萝卜", 14))
        await engine.buy(who, "胡萝卜", 1, "outside")
        await player.farm_dialogue(chat("确认", 15))
        assert "变化" in player.group.send_msg.await_args.args[0]
        assert (await engine.snapshot(who)).account.point == 337
        player.group.send_forward_msg.assert_not_awaited()
        await engine.store.close()
    asyncio.run(run())


def test_farm_partial_failure_stops_and_sends_final_image(monkeypatch, tmp_path):
    async def run():
        player, engine, who = await setup_farm(monkeypatch, tmp_path)
        player._interpret = AsyncMock(return_value={"steps": [
            {"action": "buy", "name": "胡萝卜", "count": 1},
            {"action": "sow", "name": "胡萝卜", "count": 1},
            {"action": "buy", "name": "胡萝卜", "count": 2},
        ]})
        await player.farm_dialogue(chat("雪豹，买种子播下再补货"))
        original = VendorFarmService.sow

        async def fail_real(self, *args):
            if self.store is engine.store:
                raise FarmFailure()
            return await original(self, *args)

        monkeypatch.setattr(VendorFarmService, "sow", fail_real)
        await player.farm_dialogue(chat("执行", 11))
        nodes = player.group.send_forward_msg.await_args.args[0]
        assert [node["data"]["content"][:2] for node in nodes[:3]] == ["完成", "失败", "未执"]
        assert "1/3" in nodes[3]["data"]["content"]
        assert (await engine.snapshot(who)).inventory[0].seeds == 1
        assert player.group.send_forward_msg.await_count == player._run.await_count == 1
        assert player.group.send_msg.await_args.args[0].type == "image"
        await engine.store.close()
    asyncio.run(run())


def test_farm_harvest_sell_fill_only_withered_and_new_crops(monkeypatch, tmp_path):
    async def run():
        player, engine, who = await setup_farm(monkeypatch, tmp_path)
        now = 100000
        engine.clock = lambda: now
        await engine.buy(who, "胡萝卜", 3, "buy")
        await engine.sow(who, "胡萝卜", 1, "sow")
        now += 50000
        old = await engine.harvest(who, "old")
        await player.eradicate(event(2))
        await player.farm_dialogue(chat("确认", 3))
        await engine.sow(who, "胡萝卜", 2, "sow2")
        now += 50000
        player._interpret = AsyncMock(return_value={"steps": [
            {"action": "harvest"}, {"action": "sell_harvest"}, {"action": "fill", "name": "胡萝卜"},
        ]})
        award = Mock(return_value={"awarded": 3})
        monkeypatch.setattr(farm, "award_farm_harvest", award)
        await player.farm_dialogue(chat("雪豹，收菜卖掉再种满"))
        assert "余额不足" in player.group.send_msg.await_args.args[0]
        await engine.sell(who, "胡萝卜", 14, "extra")
        await player.farm_dialogue(chat("雪豹，收菜卖掉再种满", 11))
        assert "清理枯株，地块 1、2" in player.group.send_msg.await_args.args[0]
        award.assert_not_called()
        await player.farm_dialogue(chat("确认", 12))
        award.assert_called_once()
        assert len(player.group.send_forward_msg.await_args.args[0]) == 6
        assert player._run.await_count == 2
        snap = await engine.snapshot(who)
        assert all(p.plant and not p.withered for p in snap.plots)
        assert snap.inventory[0].crops == old.data["quantity"] - 14
        await engine.store.close()
    asyncio.run(run())


def test_model_plan_is_advisory_and_never_selects_another_account(monkeypatch, tmp_path):
    async def run():
        from src.services._ai import model_requests
        from src.services.registry import service_manager
        player, engine, who = await setup_farm(monkeypatch, tmp_path)
        assistant = Mock(black_list=[], model="test")
        ai = SimpleNamespace(enabled=True, tools_enable=True, get_ai_assistant=lambda event: assistant)
        monkeypatch.setattr(service_manager, "get_service", AsyncMock(return_value=ai))
        monkeypatch.setattr(farm, "is_farm_turn", AsyncMock(return_value=True))
        message = SimpleNamespace(content='{"view":"farm"}')
        request = AsyncMock(return_value=SimpleNamespace(choices=[SimpleNamespace(message=message)]))
        monkeypatch.setattr(model_requests, "create_completion", request)
        await player.farm_dialogue(chat("雪豹，我的菜怎么样"))
        player._run.assert_awaited_once()
        assert farm._session(event()).pending is None
        data = json.loads(request.await_args.kwargs["messages"][1]["content"])
        assert data["农场币"] == 500
        assert len(data["土地(编号,等级,作物,剩余秒或枯株,剩余季)"]) == 6
        for invalid in (
            {"action": "steal"}, {"action": "sell", "user_id": 123},
            {"action": "buy", "name": "胡萝卜", "count": True},
        ):
            message.content = json.dumps({"steps": [invalid]})
            await player.farm_dialogue(chat("雪豹，打理农场", 11))
            assert farm._session(event()).pending is None
        message.content = '{"steps":[{"action":"buy","name":"胡萝卜","count":2},{"action":"sow","name":"胡萝卜","count":2}]}'
        await player.farm_dialogue(chat("雪豹，帮我经营农场", 12))
        assert farm._farm_message(chat("行"))
        assert (await engine.snapshot(who)).account.point == 500
        player._allowed = lambda handler: handler != "sow"
        await player.farm_dialogue(chat("行", 13))
        assert "已关闭" in player.group.send_msg.await_args.args[0]
        assert (await engine.snapshot(who)).account.point == 500
        await engine.store.close()
    asyncio.run(run())


def test_farm_multi_success_delivery_failure_never_reexecutes(monkeypatch, tmp_path):
    async def run():
        player, engine, who = await setup_farm(monkeypatch, tmp_path)
        player._interpret = AsyncMock(return_value={"steps": [
            {"action": "buy", "name": "胡萝卜", "count": 2},
            {"action": "sow", "name": "胡萝卜", "count": 2},
        ]})
        player.group.send_forward_msg.side_effect = RuntimeError("delivery failed")
        await player.farm_dialogue(chat("雪豹，帮我买两个胡萝卜再种下"))
        await player.farm_dialogue(chat("确认", 11))
        assert (await engine.snapshot(who)).account.point == 174
        assert "完成 2/2" in str(player.group.send_msg.await_args_list[-2].args[0])
        assert player.group.send_msg.await_args.args[0].type == "image"
        player._run.assert_awaited_once()
        await engine.store.close()
    asyncio.run(run())


def test_semantic_sale_followup_uses_previous_answer_and_waits_for_confirmation(monkeypatch, tmp_path):
    async def run():
        from src.services._ai import model_requests
        from src.services.registry import service_manager
        player, engine, who = await setup_farm(monkeypatch, tmp_path)
        engine.clock = lambda: 100000
        await engine.buy(who, "牧草", 6, "buy")
        await engine.sow(who, "牧草", 6, "sow")
        engine.clock = lambda: 150000
        await engine.harvest(who, "harvest")
        assistant = Mock(black_list=[], model="test")
        ai = SimpleNamespace(enabled=True, tools_enable=True, get_ai_assistant=lambda event: assistant)
        monkeypatch.setattr(service_manager, "get_service", AsyncMock(return_value=ai))
        replies = [
            {"farm": True}, {"answer": "收获只进仓库，要卖出全部150个牧草吗？"},
            {"farm": True}, {"steps": [{"action": "sell", "name": "牧草"}]},
            {"farm": False},
        ]
        request = AsyncMock(side_effect=[
            SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(r)))])
            for r in replies
        ])
        monkeypatch.setattr(model_requests, "create_completion", request)
        for n, text in enumerate(("雪豹，我的牧草收完了，怎么金币一点都没有增加？", "雪豹你给我出售"), 1):
            message = chat(text, n)
            assert farm._farm_message(message)
            await player.farm_dialogue(message)
        for call in request.await_args_list[2:4]:
            prompt = call.kwargs["messages"][1]["content"]
            assert "你给我出售" in prompt and "150个牧草" in prompt
        assert "900 农场币" in player.group.send_msg.await_args.args[0]
        assert (await engine.snapshot(who)).account.point == 20
        for text in ("那就换成钱吧", "这些都帮我处理了吧", "帮我卖了", "出售"):
            assert farm._farm_message(chat(text))
        other = chat("那就换成钱吧")
        other.user_id = 8
        assert not farm._farm_message(other)
        stops = farm.current_matcher.get().stop_propagation
        stops.reset_mock()
        await player.farm_dialogue(chat("雪豹，写一篇关于农场的故事", 3))
        stops.assert_not_called()
        assert player.group.send_msg.await_count == 2
        await player.farm_dialogue(chat("确认", 4))
        assert request.await_count == 5
        assert (await engine.snapshot(who)).account.point == 920
        assert player.group.send_forward_msg.await_count == player._run.await_count == 1
        await engine.store.close()
    asyncio.run(run())


def test_chat_tool_uses_original_event_and_cannot_confirm(monkeypatch, tmp_path):
    async def run():
        from src.support.core import ServiceBridge
        from src.services.registry import service_manager
        player, engine, who = await setup_farm(monkeypatch, tmp_path)
        ai = SimpleNamespace(enabled=True, tools_enable=True, get_ai_assistant=lambda e: Mock(black_list=[]))
        monkeypatch.setattr(service_manager, "get_service", AsyncMock(return_value=ai))
        bridge = ServiceBridge()
        bridge.set_service_manager(SimpleNamespace(get_service=AsyncMock(return_value=player)))
        monkeypatch.setattr(bridge, "_register_ai_tool", Mock())
        bridge._scan_ai_tool_methods(farm.FarmService, farm.Services.Farm)
        monkeypatch.setattr(farm, "is_farm_turn", AsyncMock(side_effect=TimeoutError()))
        monkeypatch.setattr(farm, "model_request", AsyncMock(return_value={
            "steps": [{"action": "buy", "name": "胡萝卜", "count": 1}]
        }))
        message = chat("雪豹，给我来一颗胡萝卜")
        await player.farm_dialogue(message)
        player.group.send_msg.assert_not_awaited()
        farm.model_request.assert_not_awaited()
        context = dict(event=message, group_id=123, self_id=99, user_id=7, message_id=10)
        steps = [{"action": "buy", "name": "胡萝卜", "count": 1}]
        missing = await bridge._execute_ai_tool_method("plan_farm", {"user_id": 999}, context)
        assert not missing["success"] and "参数校验失败" in missing["message"]
        assert missing["not_submitted"] is True and missing["parameter_error"] is True
        result = await bridge._execute_ai_tool_method("plan_farm", {"user_id": 999, "steps": steps}, context)
        assert result["delivered"] and farm._session(message).pending
        assert farm.model_request.await_count == 0
        context.update(event=chat("确认", 11), message_id=11)
        assert not (await bridge._execute_ai_tool_method("plan_farm", {"steps": steps}, context))["success"]
        assert (await engine.snapshot(who)).account.point == 500
        assert player.group.send_forward_msg.await_count == 0
        await engine.store.close()
    asyncio.run(run())


def test_missing_sale_target_never_defaults_to_whole_warehouse(monkeypatch, tmp_path):
    async def run():
        player, engine, who = await setup_farm(monkeypatch, tmp_path)
        player._interpret = AsyncMock(return_value={"steps": [{"action": "sell"}]})
        await player.farm_dialogue(chat("雪豹，帮我处理一下"))
        assert "卖哪种" in player.group.send_msg.await_args.args[0]
        assert farm._session(event()).pending is None
        player.group.send_forward_msg.assert_not_awaited()
        await engine.store.close()
    asyncio.run(run())


async def harvested_grass(monkeypatch, tmp_path):
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    engine.clock = lambda: 100000
    await engine.buy(who, "牧草", 6, "buy")
    await engine.sow(who, "牧草", 6, "sow")
    engine.clock = lambda: 150000
    await engine.harvest(who, "harvest")
    await engine.sell(who, "牧草", 150, "sell")
    return player, engine, who


def test_max_purchase_previews_cleanup_and_waits_for_local_confirmation(monkeypatch, tmp_path):
    async def run():
        player, engine, who = await harvested_grass(monkeypatch, tmp_path)
        original = await engine.snapshot(who)
        assert original.account.point == 920 and all(p.withered for p in original.plots)
        player._interpret = AsyncMock(return_value={
            "steps": [{"action": "buy_sow_max", "name": "胡萝卜"}]
        })
        await player.farm_dialogue(chat("雪豹，我有多少钱你就买多少胡罗卜种子，然后种了", 1))
        plan = farm._session(event()).pending
        assert plan.steps == (
            farm.Step("eradicate"), farm.Step("buy", "胡萝卜", 5), farm.Step("sow", "胡萝卜", 5),
        )
        summary = player.group.send_msg.await_args.args[0]
        assert "清理枯株，地块 1、2、3、4、5、6" in summary
        assert "花费 815 农场币" in summary and "预计剩余 农场币 105" in summary
        assert await engine.snapshot(who) == original
        player.group.send_forward_msg.assert_not_awaited()
        await player.farm_dialogue(chat("雪豹确认", 2))
        actual = await engine.snapshot(who)
        assert actual.account.point == 105
        assert [p.plant.name if p.plant else None for p in actual.plots] == ["胡萝卜"]*5 + [None]
        assert player._interpret.await_count == 1
        assert player.group.send_forward_msg.await_count == player._run.await_count == 1
        await engine.store.close()
    asyncio.run(run())


def test_confirmation_after_prose_only_builds_a_plan_even_if_message_replayed(monkeypatch, tmp_path):
    async def run():
        from src.services.registry import service_manager
        player, engine, who = await harvested_grass(monkeypatch, tmp_path)
        original = await engine.snapshot(who)
        ai = SimpleNamespace(enabled=True, tools_enable=True, get_ai_assistant=lambda e: Mock(black_list=[]))
        monkeypatch.setattr(service_manager, "get_service", AsyncMock(return_value=ai))
        monkeypatch.setattr(farm, "is_farm_turn", AsyncMock(return_value=True))
        monkeypatch.setattr(farm, "model_request", AsyncMock(side_effect=[
            {"steps": [{"action": "buy", "name": "胡萝卜", "count": 5},
                       {"action": "sow", "name": "胡萝卜", "count": 5}]},
            {"answer": "请确认，是否先清掉枯株再买胡萝卜种子并播种？"},
            {"steps": [{"action": "buy_sow_max", "name": "胡萝卜"}]},
        ]))
        await player.farm_dialogue(chat("雪豹，我有多少钱你就买多少胡罗卜种子，然后种了", 1))
        assert "清理枯株" in player.group.send_msg.await_args.args[0]
        assert farm._session(event()).pending
        assert await engine.snapshot(who) == original
        await player.farm_dialogue(chat("雪豹我只有六个空地，懂了吗", 2))
        assert not farm._session(event()).pending
        assert farm._farm_message(chat("确认", 3)) and farm._farm_message(chat("雪豹确认", 3))
        other = chat("确认", 3)
        other.user_id = 8
        assert not farm._farm_message(other)
        await player.farm_dialogue(chat("确认", 3))
        assert "有多少钱" in farm.model_request.await_args.args[-1]
        assert "六个空地" in farm.model_request.await_args.args[-1]
        assert farm._session(event()).pending
        await player.farm_dialogue(chat("确认", 3))
        assert await engine.snapshot(who) == original
        await player.farm_dialogue(chat("雪豹确认", 4))
        assert (await engine.snapshot(who)).account.point == 105
        assert farm.model_request.await_count == 3 and farm.is_farm_turn.await_count == 2
        await engine.store.close()
    asyncio.run(run())


def test_max_purchase_limited_by_actual_capacity_and_protects_live_plants(monkeypatch, tmp_path):
    async def run():
        _, engine, who = await harvested_grass(monkeypatch, tmp_path)
        await engine.eradicate(who, "clear")
        await engine.buy(who, "牧草", 6, "more")
        await engine.sow(who, "牧草", 5, "five")
        steps = [farm.Step("buy_sow_max", "胡萝卜")]
        plan = await farm.preview(engine, who, "玩家", steps, engine.clock())
        assert plan.steps == (farm.Step("buy", "胡萝卜", 1), farm.Step("sow", "胡萝卜", 1))
        assert plan.receipts[-1].data["slots"] == [6]
        await engine.sow(who, "牧草", 1, "six")
        with pytest.raises(ValueError, match="空地不足"):
            await farm.preview(engine, who, "玩家", steps, engine.clock())
        await engine.buy(who, "胡萝卜", 2, "reserve")
        engine.clock = lambda: 200000
        await engine.harvest(who, "second")
        original = await engine.snapshot(who)
        with pytest.raises(ValueError, match="余额不足"):
            await farm.preview(engine, who, "玩家", steps, engine.clock())
        assert await engine.snapshot(who) == original
        await engine.store.close()
    asyncio.run(run())


async def carrot_warehouse(monkeypatch, tmp_path):
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    engine.clock = lambda: 100000
    await engine.buy(who, "胡萝卜", 2, "buy")
    await engine.sow(who, "胡萝卜", 2, "sow")
    await engine.buy(who, "牧草", 1, "grass")
    await engine.sow(who, "牧草", 1, "plant")
    engine.clock = lambda: 150000
    await engine.harvest(who, "harvest")
    player._interpret = AsyncMock(return_value={"quote": {"name": "胡萝卜"}})
    return player, engine, who


@pytest.mark.parametrize("reply", ["确认", "确定", "卖掉"])
async def test_quote_is_already_a_plan_one_reply_sells_only_quoted_crop(monkeypatch, tmp_path, reply):
    player, engine, who = await carrot_warehouse(monkeypatch, tmp_path)
    before = await engine.snapshot(who)
    await player.farm_dialogue(chat("帮我看看胡萝卜能卖多少钱", 1))
    message = player.group.send_msg.await_args.args[0]
    assert "每个 21 农场币" in message and "库存 34 个" in message
    assert "卖出 34 个" in message and "收入 714 农场币" in message
    assert f"预计余额 {before.account.point + 714}" in message
    assert farm._session(event()).pending and await engine.snapshot(who) == before
    player.group.send_forward_msg.assert_not_awaited()
    player._interpret.side_effect = AssertionError("报价后的成交不再调用模型")
    confirmation = chat(reply, 2)
    assert farm._farm_message(confirmation)
    await player.farm_dialogue(confirmation)
    after = await engine.snapshot(who)
    assert after.account.point == before.account.point + 714
    assert {i.name: i.crops for i in after.inventory if i.crops} == {"牧草": 25}
    assert player._interpret.await_count == 1
    assert player.group.send_forward_msg.await_count == player._run.await_count == 1
    assert player.group.send_msg.await_count == 3
    assert "完成 1/1 步" in player.group.send_msg.await_args_list[-2].args[0]
    assert player.group.send_msg.await_args.args[0].type == "image"
    await engine.store.close()


async def test_quote_partial_sale_and_invalidated_full_sale(monkeypatch, tmp_path):
    player, engine, who = await carrot_warehouse(monkeypatch, tmp_path)
    await player.farm_dialogue(chat("雪豹，胡萝卜总共值多少钱", 1))
    await engine.sell(who, "胡萝卜", 1, "outside")
    await player.farm_dialogue(chat("卖掉", 2))
    assert "已变化" in player.group.send_msg.await_args.args[0]
    player.group.send_forward_msg.assert_not_awaited()
    player._interpret.return_value = {"quote": {"name": "胡萝卜", "count": 10}}
    await player.farm_dialogue(chat("那卖十个多少钱", 3))
    assert "卖出 10 个，收入 210 农场币" in player.group.send_msg.await_args.args[0]
    await player.farm_dialogue(chat("雪豹，确定", 4))
    after = await engine.snapshot(who)
    assert next(i for i in after.inventory if i.name == "胡萝卜").crops == 23
    await engine.store.close()


async def test_quote_scope_empty_stock_cancel_and_non_sale(monkeypatch, tmp_path):
    player, engine, who = await carrot_warehouse(monkeypatch, tmp_path)
    before = await engine.snapshot(who)
    await player.farm_dialogue(chat("胡萝卜值多少", 1))
    other = chat("确定", 2)
    other.user_id = 8
    assert not farm._farm_message(other)
    assert not farm._farm_message(chat("1", 2))
    await player.farm_dialogue(chat("取消", 3))
    assert not farm._session(event()).pending
    player._interpret.return_value = {"quote": {"name": "胡萝卜", "count": 100}}
    await player.farm_dialogue(chat("一百个胡萝卜能卖多少", 4))
    assert "库存不足" in player.group.send_msg.await_args.args[0]
    assert not farm._session(event()).pending
    await engine.sell(who, "胡萝卜", 34, "outside")
    player._interpret.return_value = {"quote": {"name": "胡萝卜"}}
    await player.farm_dialogue(chat("胡萝卜值多少", 5))
    assert "库存 0 个" in player.group.send_msg.await_args.args[0]
    assert not farm._session(event()).pending
    player._interpret.return_value = {"steps": [{"action": "buy", "name": "胡萝卜", "count": 1}]}
    await player.farm_dialogue(chat("买一个胡萝卜", 6))
    player._interpret.return_value = {"ignore": True}
    await player.farm_dialogue(chat("卖掉", 7))
    assert (await engine.snapshot(who)).account.point == before.account.point + 714
    player.group.send_forward_msg.assert_not_awaited()
    await engine.store.close()

@pytest.mark.asyncio
async def test_natural_crop_question_has_words_beside_panel(monkeypatch, tmp_path):
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    engine.clock = lambda: 100000
    await engine.buy(who, "牧草", 1, "buy")
    await engine.sow(who, "牧草", 1, "sow")
    remaining = (await engine.snapshot(who)).plots[0].mature_at - engine.clock()
    message = chat("雪豹我的作物熟了吗", 1)
    answer = await player.query_farm_core("status", 7, 123, 99, 1, {"event": message})
    assert answer["success"] and answer["answered"] is False
    assert f"{remaining} 秒" in answer["message"]
    assert answer["data"]["text"] == answer["message"]
    # 工具只发农场面板图；状态文字返回给主模型，由雪豹转述一次，避免工具和模型各发一条。
    assert player.group.send_msg.await_count == 1
    assert player.group.send_msg.await_args.args[0].type == "image"
    player.group.send_msg.reset_mock()
    await player.my_farm(chat("/我的农场", 2))
    assert player.group.send_msg.await_count == 1
    player.group.send_msg.reset_mock()
    text_only = await player.query_farm_core("status", 7, 123, 99, 3, {"event": chat("只要文字，我的作物熟了吗", 3)})
    assert player.group.send_msg.await_count == 0
    assert "秒" in text_only["message"]
    await engine.store.close()


@pytest.mark.asyncio
async def test_harvest_replant_preview_uses_original_inventory(monkeypatch, tmp_path):
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    engine.clock = lambda: 100000
    await engine.buy(who, "牧草", 1, "buy")
    await engine.sow(who, "牧草", 1, "sow")
    snap = await engine.snapshot(who)
    from src.services._farm_alarm import batch, due_time
    due = due_time("等全熟后帮我收", batch(snap), engine.clock())
    with pytest.raises(ValueError):
        due_time("每天都收", batch(snap), engine.clock())
    plan = await farm.preview(engine, who, "我", [farm.Step("harvest"), farm.Step("replant")], due)
    assert [s.action for s in plan.steps] == ["harvest", "eradicate", "buy", "sow"]
    assert await engine.snapshot(who) == snap
    await engine.store.close()


def _scheduled_runs(db, key):
    rows = db.conn.execute(
        "SELECT status, result_json, error_text FROM scheduled_tool_runs "
        "WHERE job_id=? ORDER BY rowid",
        (key,),
    ).fetchall()
    return [
        {"status": row[0], "result_json": row[1], "error_text": row[2]}
        for row in rows
    ]


async def _scheduled_context(monkeypatch, tmp_path):
    from src.services import registry
    from src.services._schedule import store
    from src.support.db import GroupDatabase
    from time import time

    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    db = GroupDatabase(123, tmp_path)
    player.group.db, player.group.group_id = db, 123
    player.group.get_group_member_info = AsyncMock(return_value={"role": "member"})
    player._reward = Mock(return_value="")
    scheduler = SimpleNamespace(
        group=player.group,
        enabled=True,
        _list_scheduler_tasks=lambda: {},
        get_state_entry=Mock(return_value=None),
        put_state_entry=Mock(),
    )
    scheduler._task_store = store.ScheduleTaskStore(scheduler)
    monkeypatch.setattr(store, "register_scheduled_tool_runtime_callback", Mock())
    monkeypatch.setattr(store, "upsert_runtime_task", Mock())
    manager = registry.service_manager
    monkeypatch.setattr(
        manager,
        "get_service",
        AsyncMock(side_effect=lambda gid, kind, **kw: scheduler if kind == farm.Services.Schedule else player),
    )
    monkeypatch.setattr(manager, "get_group", Mock(return_value=player.group))
    now = int(time())
    engine.clock = lambda: now
    return SimpleNamespace(
        player=player,
        engine=engine,
        who=who,
        db=db,
        manager=manager,
        scheduler=scheduler,
        now=now,
    )


async def _confirm_scheduled_plan(ctx, *, text, steps, message_id=101):
    ctx.player._interpret = AsyncMock(return_value={"steps": steps})
    await ctx.player.farm_dialogue(chat(text, message_id))
    session = farm._session(event())
    assert session.due and session.pending
    key = f"farm_99_123_7_{message_id}"
    farm._sessions.clear()
    assert farm._farm_control(chat("确认", message_id + 1))
    await ctx.player.farm_dialogue(chat("确认", message_id + 1))
    job = ctx.db.get_scheduled_tool_job(key)
    assert job and job["enabled"]
    ctx.player.group.send_msg.reset_mock()
    ctx.player.group.send_forward_msg.reset_mock()
    ctx.player._reward.reset_mock()
    return key, job


@pytest.mark.asyncio
@pytest.mark.parametrize("guard", ["not_due", "disabled", "replaced"])
async def test_once_early_guard_does_not_consume_job(monkeypatch, tmp_path, guard):
    from src.services import _farm_alarm as alarm
    from src.services._ai.model_requests import task_id_for_message
    from src.services._ai.task_state import get_task_state

    ctx = await _scheduled_context(monkeypatch, tmp_path)
    await ctx.engine.buy(ctx.who, "牧草", 1, "buy")
    await ctx.engine.sow(ctx.who, "牧草", 1, "sow")
    key, job = await _confirm_scheduled_plan(
        ctx,
        text="雪豹等全熟后帮我收",
        steps=[{"action": "harvest"}],
    )
    due = job["tool_args"]["due"]
    task_id = task_id_for_message(
        "chat", self_id=99, group_id=123, user_id=7, message_id=101,
    )
    job_to_run = None

    if guard == "not_due":
        ctx.engine.clock = lambda: due - 1
        await alarm.execute_once(job, ctx.manager, ctx.db)
        assert ctx.db.get_scheduled_tool_job(key) == job
    elif guard == "disabled":
        ctx.db.set_scheduled_tool_job_enabled(key, False)
        disabled = ctx.db.get_scheduled_tool_job(key)
        ctx.engine.clock = lambda: due
        await alarm.execute_once(disabled, ctx.manager, ctx.db)
        await alarm.execute_once(disabled, ctx.manager, ctx.db)
        assert ctx.db.get_scheduled_tool_job(key) == disabled
    else:
        ctx.db.upsert_scheduled_tool_job(
            job_id=key,
            creator_user_id=job["creator_user_id"],
            task_name=job["task_name"] + "（替换）",
            task_id=job["task_id"],
            callback_id=job["callback_id"],
            task_type=job["task_type"],
            schedule=job["schedule"],
            tool_name=job["tool_name"],
            tool_args=job["tool_args"],
            context_snapshot=job["context_snapshot"],
            description=job["description"],
            delivery_mode=job["delivery_mode"],
            risk_level=job["risk_level"],
            enabled=True,
        )
        replacement = ctx.db.get_scheduled_tool_job(key)
        assert replacement != job and replacement["enabled"]
        ctx.engine.clock = lambda: due
        await alarm.execute_once(job, ctx.manager, ctx.db)
        assert ctx.db.get_scheduled_tool_job(key) == replacement
        job_to_run = replacement

    assert _scheduled_runs(ctx.db, key) == []
    assert ctx.player._reward.call_count == 0
    ctx.player.group.send_msg.assert_not_awaited()
    ctx.player.group.send_forward_msg.assert_not_awaited()
    assert get_task_state(task_id, group_db=ctx.db)["status"] == "scheduled"

    if guard == "not_due":
        ctx.engine.clock = lambda: due
        job_to_run = job
    if guard == "disabled":
        row = ctx.db.get_scheduled_tool_job(key)
        assert not row["enabled"] and row["last_status"] == ""
        assert get_task_state(task_id, group_db=ctx.db)["status"] == "scheduled"
    else:
        await alarm.execute_once(job_to_run, ctx.manager, ctx.db)
        row = ctx.db.get_scheduled_tool_job(key)
        assert not row["enabled"] and row["last_status"] == "succeeded"
        assert len(_scheduled_runs(ctx.db, key)) == 1
        assert ctx.player._reward.call_count == 1
        assert get_task_state(task_id, group_db=ctx.db)["status"] == "delivered"
    ctx.db.conn.close()
    await ctx.engine.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation", ["quantity", "fee"])
async def test_once_preflight_rejects_changed_quantity_or_fee(monkeypatch, tmp_path, mutation):
    from src.services import _farm_alarm as alarm
    from src.services._ai.model_requests import task_id_for_message
    from src.services._ai.task_state import get_task_state
    from src.services._farm_alarm import batch
    from src.services._farm_plan import Step, preview
    from time import time

    ctx = await _scheduled_context(monkeypatch, tmp_path)
    now = int(time())
    ctx.engine.clock = lambda: now - 100000
    await ctx.engine.buy(ctx.who, "牧草", 6, "buy")
    await ctx.engine.sow(ctx.who, "牧草", 6, "sow")
    ctx.engine.clock = lambda: now
    await ctx.engine.harvest(ctx.who, "harvest")

    key, job = await _confirm_scheduled_plan(
        ctx,
        text="雪豹，1分钟后把牧草全卖了",
        steps=[{"action": "sell", "name": "牧草"}],
        message_id=201,
    )
    if mutation == "quantity":
        await ctx.engine.sell(ctx.who, "牧草", 10, "outside")
    else:
        with ctx.engine.store._connection() as conn:
            conn.execute(
                "UPDATE accounts SET point = point + 1 WHERE identity = ?",
                (ctx.who.key,),
            )

    before = await ctx.engine.snapshot(ctx.who)
    assert batch(before) == job["tool_args"]["plots"]
    due = job["tool_args"]["due"]
    rechecked = await preview(
        ctx.engine, ctx.who, "农场玩家", (Step("sell", "牧草"),), due,
    )
    assert rechecked.summary() != job["tool_args"]["summary"]

    ctx.engine.clock = lambda: due
    await alarm.execute_once(job, ctx.manager, ctx.db)
    assert await ctx.engine.snapshot(ctx.who) == before
    row = ctx.db.get_scheduled_tool_job(key)
    reason = "数量或费用与已确认方案不一致。"
    assert not row["enabled"]
    assert row["last_status"] == "failed" and row["last_error"] == reason
    runs = _scheduled_runs(ctx.db, key)
    assert len(runs) == 1 and runs[0]["status"] == "failed"
    assert runs[0]["error_text"] == reason
    assert ctx.player._reward.call_count == 0
    ctx.player.group.send_forward_msg.assert_not_awaited()
    ctx.player.group.send_msg.assert_awaited_once()
    assert reason in ctx.player.group.send_msg.await_args.args[0]
    assert ctx.player.group.send_msg.await_args.kwargs["at_user_id"] == 7

    task_id = task_id_for_message(
        "chat", self_id=99, group_id=123, user_id=7, message_id=201,
    )
    task = get_task_state(task_id, group_db=ctx.db)
    assert task["status"] == "failed"
    assert task["delivery"]["complete"] is False
    assert task["delivery"]["sent"] is False
    assert task["delivery"]["scheduled"] is True

    await alarm.execute_once(job, ctx.manager, ctx.db)
    assert len(_scheduled_runs(ctx.db, key)) == 1
    assert ctx.player.group.send_msg.await_count == 1
    ctx.db.conn.close()
    await ctx.engine.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ok", "late", "changed", "permission", "notify_failure"])
async def test_once_confirm_and_replay(monkeypatch, tmp_path, outcome):
    from src.services import _farm_alarm as alarm, registry
    from src.services._schedule import store
    from src.support.db import GroupDatabase
    from time import time

    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    db = GroupDatabase(123, tmp_path)
    player.group.db, player.group.group_id = db, 123
    player.group.get_group_member_info = AsyncMock(return_value={"role": "member"})
    player._reward = Mock(return_value="")
    scheduler = SimpleNamespace(group=player.group, enabled=True, _list_scheduler_tasks=lambda: {},
                                get_state_entry=Mock(return_value=None), put_state_entry=Mock())
    scheduler._task_store = store.ScheduleTaskStore(scheduler)
    monkeypatch.setattr(store, "register_scheduled_tool_runtime_callback", Mock())
    monkeypatch.setattr(store, "upsert_runtime_task", Mock())
    manager = registry.service_manager
    monkeypatch.setattr(manager, "get_service", AsyncMock(side_effect=lambda gid, kind, **kw:
                        scheduler if kind == farm.Services.Schedule else player))
    now = int(time())
    engine.clock = lambda: now
    await engine.buy(who, "牧草", 1, "buy")
    await engine.sow(who, "牧草", 1, "sow")
    player._interpret = AsyncMock(return_value={"steps": [{"action": "harvest"}]})
    await player.farm_dialogue(chat("雪豹等全熟后帮我收", 101))
    session = farm._session(event())
    assert session.due > now and session.pending
    key = "farm_99_123_7_101"
    assert not db.get_scheduled_tool_job(key)
    # 模拟进程重启。只恢复未过期的待确认方案，创建任务仍需本人确认。
    farm._sessions.clear()
    monkeypatch.setattr(manager, "get_group", Mock(return_value=player.group))
    assert db.get_service_state_entry(*farm._pending_key(event()))
    assert farm._farm_control(chat("确认", 102)), farm._session(event())
    assert farm._session(event()).pending == session.pending
    assert not db.get_scheduled_tool_job(key)
    await player.farm_dialogue(chat("确认", 102))
    assert not db.get_service_state_entry(*farm._pending_key(event()))
    job = db.get_scheduled_tool_job(key)
    assert job and job["enabled"]
    from src.services._ai.model_requests import task_id_for_message
    from src.services._ai.task_state import get_task_state
    task_id = task_id_for_message("chat", self_id=99, group_id=123, user_id=7, message_id=101)
    scheduled_state = get_task_state(task_id, group_db=db)
    assert scheduled_state["status"] == "scheduled"
    assert scheduled_state["authorization"]["state"] == "confirmed"
    await alarm.execute_once(job, manager, db)
    assert db.get_scheduled_tool_job(key)["enabled"]
    now = job["tool_args"]["due"] + (1801 if outcome in {"late", "notify_failure"} else 0)
    player.group.send_msg.reset_mock()
    player.group.send_forward_msg.reset_mock()
    player._reward.reset_mock()
    if outcome == "changed":
        await engine.harvest(who, "other")
    elif outcome == "permission":
        player._allowed = lambda handler: handler != "harvest"
    elif outcome == "notify_failure":
        player.group.send_msg = AsyncMock(side_effect=RuntimeError("notify failed"))
    await asyncio.gather(alarm.execute_once(job, manager, db), alarm.execute_once(job, manager, db))
    row = db.get_scheduled_tool_job(key)
    assert not row["enabled"]
    assert row["last_status"] == ("succeeded" if outcome == "ok" else "failed"), row["last_error"]
    assert player._reward.call_count == (1 if outcome == "ok" else 0)
    assert player.group.send_forward_msg.await_count == (1 if outcome == "ok" else 0)
    assert player.group.send_msg.await_count == (2 if outcome == "ok" else 1)
    runs = _scheduled_runs(db, key)
    assert len(runs) == 1
    assert runs[0]["status"] == ("succeeded" if outcome == "ok" else "failed")
    if outcome == "permission":
        assert "权限" in row["last_error"]
    if outcome == "late":
        assert "30 分钟" in row["last_error"]
    if outcome == "changed":
        assert "批次或成熟时间" in row["last_error"]
    if outcome == "notify_failure":
        assert "30 分钟" in row["last_error"]
    assert get_task_state(task_id, group_db=db)["status"] == (
        "delivered" if outcome == "ok" else "failed"
    )
    await alarm.execute_once(job, manager, db)
    assert len(_scheduled_runs(db, key)) == 1
    assert player._reward.call_count == (1 if outcome == "ok" else 0)
    assert player.group.send_msg.await_count == (2 if outcome == "ok" else 1)
    db.conn.close()
    await engine.store.close()


def test_readiness_question_routes_to_live_farm():
    from src.services.natural_commands import request_for_event
    assert request_for_event(chat("雪豹我的作物熟了吗")).command == "我的农场"
    assert not request_for_event(chat("雪豹我的作物熟了吗，熟了就帮我收"))

def test_farm_income_does_not_write_off_unsold_stock():
    from src.services._farm_plan import sale_value
    answer = sale_value(150, 6, 6)
    assert all(v in answer for v in ("收入 36", "剩余 144", "估值 864", "无法确定净利润"))


@pytest.mark.asyncio
async def test_view_specific_farm_text(monkeypatch, tmp_path):
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    await engine.buy(who, "牧草", 2, "buy")
    for view, expected in (("seeds", "牧草"), ("shop", "每粒"), ("crops", "可出售价值"), ("details", "地")):
        result = await player._show_query(chat("雪豹查一下", 20), view, natural=True)
        assert expected in result, result
    await engine.store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["expired", "cancel", "replaced"])
async def test_no_replay_for_closed_proposals(tmp_path, monkeypatch, case):
    from src.support.db import GroupDatabase
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    db = GroupDatabase(123, tmp_path)
    player.group.db = db
    before = await engine.snapshot(who)
    try:
        player._interpret = AsyncMock(return_value={"steps": [{"action": "buy", "name": "牧草", "count": 1}]})
        await player.farm_dialogue(chat("雪豹买一颗牧草", 201))
        saved = farm._session(event())
        assert saved.pending
        key = farm._pending_key(event())
        if case == "expired":
            row = db.get_service_state_entry(*key)
            db.upsert_service_state_entry(*key, {**row, "saved_until": 1})
        elif case == "cancel":
            await player.farm_dialogue(chat("取消", 202))
        else:
            row = db.get_service_state_entry(*key)
            db.upsert_service_state_entry(*key, {**row, "request_id": 203})
            assert not farm._consume_pending(event(), saved, db)
            assert db.get_service_state_entry(*key)["request_id"] == 203
        farm._sessions.clear()
        if case != "replaced":
            assert not farm._restore_pending(event(), db)
        assert await engine.snapshot(who) == before
    finally:
        db.conn.close()
        await engine.store.close()


@pytest.mark.asyncio
async def test_repair_hallucinated_sale_and_wrong_farm_budget_steps(tmp_path, monkeypatch):
    player, engine, who = await harvested_grass(monkeypatch, tmp_path)
    before = await engine.snapshot(who)
    try:
        player._interpret = AsyncMock(return_value={"steps": [
            {"action": "buy", "name": "胡萝卜", "count": 6},
            {"action": "sow", "name": "胡萝卜", "count": 6}]})
        await player.farm_dialogue(chat("雪豹，我有多少钱就买多少胡萝卜，然后种下", 13))
        plan = farm._session(event()).pending
        assert plan.steps == (farm.Step("eradicate"), farm.Step("buy", "胡萝卜", 5), farm.Step("sow", "胡萝卜", 5))
        assert await engine.snapshot(who) == before
        player._interpret.return_value = {"steps": [{"action": "sell", "scope": "all"}, {"action": "replant"}]}
        await player.farm_dialogue(chat("雪豹，帮我原样重种", 14))
        plan = farm._session(event()).pending
        assert [s.action for s in plan.steps] == ["eradicate", "buy", "sow"]
        assert await engine.snapshot(who) == before
    finally:
        await engine.store.close()


def test_parse_step_normalizes_all_sale_without_accepting_extra_scope():
    assert farm.parse_step({
        "action": "sell", "scope": "all", "name": None, "count": None, "keep": None,
    }) == farm.Step("sell")
    assert farm.parse_step({"action": "SELL", "scope": "全部", "name": "全部作物"}) == farm.Step("sell")
    for invalid in (
        {"action": "sell", "scope": "all", "name": "大白菜"},
        {"action": "sell", "scope": "all", "count": 1},
        {"action": "sell", "scope": "all", "user_id": 8},
        {"action": "sell", "scope": "warehouse"},
    ):
        with pytest.raises(ValueError):
            farm.parse_step(invalid)


@pytest.mark.asyncio
async def test_action_request_query_returns_facts_without_panel_spam(tmp_path, monkeypatch):
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    await engine.buy(who, "胡萝卜", 1, "buy")
    await engine.sow(who, "胡萝卜", 1, "sow")
    message = chat("雪豹，收菜，清枯植，作物全卖，买6个胡萝卜种上", 31)
    result = await player.query_farm_core(
        "status", 7, 123, 99, 31, {"event": message},
    )
    assert result["success"] is True and result["answered"] is False
    assert "号地" in result["message"] and "农场币" in result["message"]
    player.group.send_msg.assert_not_awaited()
    await engine.store.close()


@pytest.mark.asyncio
async def test_plan_farm_accepts_scoped_all_sale_variant_and_stays_unconfirmed(tmp_path, monkeypatch):
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    clock = 100000
    engine.clock = lambda: clock
    await engine.buy(who, "牧草", 6, "buy")
    await engine.sow(who, "牧草", 6, "sow")
    clock += 28801
    await engine.harvest(who, "harvest")
    with engine.store._connection() as conn:
        conn.execute("UPDATE accounts SET point=1000 WHERE identity=?", (who.key,))
    message = chat("雪豹，把作物全卖了，清枯株，买6个胡萝卜种上", 32)
    context = {
        "event": message,
        "self_id": 99,
        "group_id": 123,
        "user_id": 7,
        "message_id": 32,
    }
    result = await player.plan_farm_core(
        steps=[
            {"action": "sell", "scope": "all", "name": None, "count": None},
            {"action": "eradicate"},
            {"action": "buy", "name": "胡萝卜", "count": 6},
            {"action": "sow", "name": "胡萝卜", "count": 6},
        ],
        _tool_context=context,
    )
    assert result["success"] is True and result["answered"] is True, result
    plan = farm._session(event()).pending
    assert plan.steps == (
        farm.Step("sell"),
        farm.Step("eradicate"),
        farm.Step("buy", "胡萝卜", 6),
        farm.Step("sow", "胡萝卜", 6),
    )
    before = await engine.snapshot(who)
    assert before.account.point == 1000 and before.inventory[0].crops == 150
    prompt = player.group.send_msg.await_args.args[0]
    assert "农场方案（尚未执行）" in prompt
    assert "卖出 牧草 ×150" in prompt
    assert "播种 胡萝卜 ×6" in prompt
    await engine.store.close()


@pytest.mark.asyncio
async def test_plan_farm_failure_is_retryable_instead_of_success_with_fixed_text(tmp_path, monkeypatch):
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    message = chat("雪豹，买5个胡萝卜种子种上", 33)
    result = await player.plan_farm_core(
        steps=[
            {"action": "buy", "name": "胡萝卜", "count": 5},
            {"action": "sow", "name": "胡萝卜", "count": 5},
        ],
        _tool_context={
            "event": message,
            "self_id": 99,
            "group_id": 123,
            "user_id": 7,
            "message_id": 33,
        },
    )
    assert result["success"] is False
    assert result["not_submitted"] is True and result["parameter_error"] is True
    assert result["delivered"] is False and "余额不足" in result["message"]
    player.group.send_msg.assert_not_awaited()
    assert farm._session(event()).draft is True
    await engine.store.close()


@pytest.mark.asyncio
async def test_best_seed_ambiguity_keeps_draft_and_named_rice_followup_plans_and_executes(tmp_path, monkeypatch):
    player, engine, who = await setup_farm(monkeypatch, tmp_path)
    clock = 100000
    engine.clock = lambda: clock
    await engine.buy(who, "牧草", 6, "buy")
    await engine.sow(who, "牧草", 6, "sow")
    clock += 28801
    await engine.harvest(who, "harvest")
    with engine.store._connection() as conn:
        conn.execute(
            "UPDATE accounts SET point=2000, experience=600 WHERE identity=?",
            (who.key,),
        )
    steps = [
        {"action": "eradicate"},
        {"action": "sell", "scope": "all", "name": "全部作物"},
        {"action": "buy", "name": "水稻", "count": 6},
        {"action": "sow", "name": "水稻", "count": 6},
    ]

    def context_for(message):
        return {
            "event": message,
            "self_id": 99,
            "group_id": 123,
            "user_id": 7,
            "message_id": message.message_id,
        }

    first = chat("雪豹，先把菜全收了，清理枯植，再把作物全卖了，买6个最好的种子种上", 34)
    asked = await player.plan_farm_core(steps=steps, _tool_context=context_for(first))
    assert asked["success"] is False
    assert asked["needs_clarification"] is True and asked["delivered"] is False
    assert farm._session(event()).draft is True and farm._session(event()).pending is None
    player.group.send_msg.assert_not_awaited()

    followup = chat("就选水稻种子", 35)
    planned = await player.plan_farm_core(steps=steps, _tool_context=context_for(followup))
    assert planned["success"] is True and planned["answered"] is True
    pending = farm._session(event()).pending
    assert pending.steps == (
        farm.Step("eradicate"),
        farm.Step("sell"),
        farm.Step("buy", "水稻", 6),
        farm.Step("sow", "水稻", 6),
    )
    prompt = player.group.send_msg.await_args.args[0]
    assert "卖出 牧草 ×150" in prompt and "买 水稻种子 ×6" in prompt
    before = await engine.snapshot(who)
    assert before.account.point == 2000 and before.inventory[0].crops == 150

    await player.farm_dialogue(chat("确认", 36))
    after = await engine.snapshot(who)
    assert after.account.point == 1892
    assert next(item for item in after.inventory if item.name == "牧草").crops == 0
    assert [plot.plant.name if plot.plant else None for plot in after.plots] == ["水稻"] * 6
    await engine.store.close()
