from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from operation_helpers import source
from src.support import authorization as auth


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "elapsed, executed",
    [
        (299.0, True),
        (300.0, False),
        (301.0, False),
    ],
)
async def test_generic_confirmation_default_timeout_is_exact_five_minutes(
    monkeypatch, elapsed, executed,
):
    now = [1000.0]
    monkeypatch.setattr(auth, "monotonic", lambda: now[0])
    monkeypatch.setattr(auth, "_seen", {})
    monkeypatch.setattr(auth, "_pending", {})
    group = SimpleNamespace(
        group_id=123,
        db=None,
        send_msg=AsyncMock(side_effect=[{"message_id": n} for n in range(500, 520)]),
        delete_msg=AsyncMock(),
        get_group_member_info=AsyncMock(return_value={"role": "admin"}),
    )
    execute = AsyncMock(return_value={"success": True, "delivered": True})
    request = source("演示请求", user_id=456, message_id=10)
    await auth.offer(group, request, "精确边界", "五分钟边界测试", execute)
    now[0] += elapsed
    assert await auth.respond(source("确认", user_id=456, message_id=11))
    assert execute.await_count == (1 if executed else 0)
    assert not auth._pending
