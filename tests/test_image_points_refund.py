import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from operation_helpers import authorized_tool
from src.support.core import Services, ToolDefinition, ToolRegistry
from src.support.db import GroupDatabase
from src.services._vision.commands import VisionCommandMixin
from src.services._vision.tools import VisionToolMixin
from src.support.points import IMAGE_GENERATION_POINTS_COST


@pytest.fixture
def db(tmp_path):
    value = GroupDatabase(group_id=123, data_root=tmp_path)
    value.insert_ledger(user_id=7, currency="points", delta=3, reason="seed", idempotency_key="seed")
    yield value
    value.conn.close()


def test_image_price_is_one_for_command_and_tool():
    assert IMAGE_GENERATION_POINTS_COST == 1
    assert VisionCommandMixin._GENERATE_IMAGE_POINTS_COST == 1
    assert VisionCommandMixin.generate_image_cmd.__service_action__["points_cost"] == 1
    assert VisionToolMixin.generate_image_core.__ai_tool__["points_cost"] == 1


@pytest.mark.parametrize("failure", ["result", "exception", "cancel"])
def test_failed_tool_refunds_exactly_once_and_cannot_replay_for_free(db, failure):
    calls = []
    async def handler(args, context):
        calls.append(1)
        if failure == "exception": raise RuntimeError("upstream error")
        if failure == "cancel": raise asyncio.CancelledError()
        return {"success": False, "message": "generation failed"}
    registry = ToolRegistry()
    registry.register(ToolDefinition(name="generate_image", description="画图", parameters={}, handler=handler, points_cost=1, points_reason="vision_generate_image"))
    context = {"group_id": 123, "user_id": 7, "message_id": 42, "group_db": db}
    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError): asyncio.run(authorized_tool(registry, "generate_image", {"prompt": "山"}, context))
    else:
        result = asyncio.run(authorized_tool(registry, "generate_image", {"prompt": "山"}, context))
        assert result["points_refunded"] == 1
    assert db.get_balance(user_id=7, currency="points") == 3
    again = asyncio.run(authorized_tool(registry, "generate_image", {"prompt": "山"}, context))
    assert not again["success"] and "重新" in again["message"]
    assert len(calls) == 1
    assert db.conn.execute("SELECT COUNT(*) FROM points_ledger WHERE ref_type='points_refund'").fetchone()[0] == 1


def test_successful_tool_keeps_single_point_charge(db):
    async def handler(*args): return {"success": True}
    registry = ToolRegistry()
    registry.register(ToolDefinition(name="generate_image", description="画图", parameters={}, handler=handler, points_cost=1))
    result = asyncio.run(authorized_tool(registry, "generate_image", {"prompt": "山"}, {"group_id": 123, "user_id": 7, "message_id": 42, "group_db": db}))
    assert result["success"]
    assert db.get_balance(user_id=7, currency="points") == 2


def test_refund_requires_matching_real_debit_and_is_concurrency_safe(db, tmp_path):
    assert db.refund_points_cost(user_id=7, idempotency_key="missing") == 0
    db.apply_points_cost(user_id=7, cost_points=1, reason="image", idempotency_key="image")
    assert db.refund_points_cost(user_id=8, idempotency_key="image") == 0
    second = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda store: store.refund_points_cost(user_id=7, idempotency_key="image"), [db, second]))
        assert results == [1, 1]
        assert db.get_balance(user_id=7, currency="points") == 3
        assert db.conn.execute("SELECT COUNT(*) FROM points_ledger WHERE ref_type='points_refund'").fetchone()[0] == 1
    finally: second.conn.close()






def test_failed_refund_is_reported_without_claiming_money_returned(db, monkeypatch):
    async def handler(*args): return {"success": False, "message": "failed"}
    def broken(**kwargs): raise RuntimeError("database unavailable")
    monkeypatch.setattr(db, "refund_points_cost", broken)
    registry = ToolRegistry()
    registry.register(ToolDefinition(name="generate_image", description="画图", parameters={}, handler=handler, points_cost=1))
    result = asyncio.run(authorized_tool(registry, "generate_image", {"prompt": "山"}, {"group_id": 123, "user_id": 7, "message_id": 42, "group_db": db}))
    assert result["refund_failed"]
    assert not result.get("points_refunded")
    assert db.get_balance(user_id=7, currency="points") == 2


def test_insufficient_points_never_executes_or_refunds(db):
    db.apply_points_cost(user_id=7, cost_points=3, reason="seed", idempotency_key="empty")
    async def handler(*args): pytest.fail("积分不足不得执行")
    registry = ToolRegistry()
    registry.register(ToolDefinition(name="generate_image", description="画图", parameters={}, handler=handler, points_cost=1))
    result = asyncio.run(authorized_tool(registry, "generate_image", {"prompt": "山"}, {"group_id": 123, "user_id": 7, "message_id": 42, "group_db": db}))
    assert not result["success"] and "积分不足" in result["message"]
    assert not result.get("points_refunded")
    assert db.get_balance(user_id=7, currency="points") == 0
