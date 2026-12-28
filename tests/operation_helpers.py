"""业务回归的真实消息和服务注册环境。"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from nonebot.adapters.onebot.v11 import Message


def source(text, *, user_id=456, message_id=10, reply=None):
    return SimpleNamespace(self_id=99, group_id=123, user_id=user_id, message_id=message_id,
                           reply=reply, get_message=lambda: Message(text),
                           sender=SimpleNamespace(role="admin"))


def command_context(bridge, service, text, reply=None):
    from src.services.registry import ServiceManager
    manager = ServiceManager.__new__(ServiceManager)
    kind = service.service_type
    manager._service_classes = {kind: type(service)}
    manager.service_commands = {}
    manager._collect_service_commands(type(service))
    manager.get_service = AsyncMock(return_value=service)
    if not hasattr(service, "group"):
        service.group = SimpleNamespace()
    manager.get_group = lambda *args, **kwargs: service.group
    bridge.set_service_manager(manager)
    return dict(event=source(text, reply=reply), self_id=99, message_id=10, message=text,
                group_id=123, user_id=456, service_manager=manager)


async def authorized_tool(registry, name, args, context):
    """模拟平台对预演的本人回复，保留工具原本的业务、扣款、退款和交付。"""
    from src.support.authorization import respond, _seen
    event = source(context.get("message", "请执行"), user_id=context["user_id"], message_id=context.get("message_id", 42))
    group = SimpleNamespace(get_group_member_info=AsyncMock(return_value={"role": "admin"}),
                            send_msg=AsyncMock(return_value={"message_id": 400}), delete_msg=AsyncMock(),
                            db=context.get("group_db"))
    manager = context.get("service_manager") or SimpleNamespace()
    manager.get_group = lambda *args, **kwargs: group
    context.update(event=event, self_id=99, service_manager=manager)
    for key in list(_seen):
        if key[0] == (99, 123, event.user_id):
            del _seen[key]
    result = await registry.execute_tool(name, args, context)
    if not result.get("pending"):
        return result
    from src.support.authorization import candidates
    plan = candidates(event)[0][1]
    execute = plan.execute

    async def capture():
        nonlocal result
        result = await execute()
        return result

    plan.execute = capture
    await respond(source("确认", user_id=event.user_id, message_id=401))
    return result


def prepare_end(monkeypatch):
    from src.support import authorization
    monkeypatch.setattr(authorization, "_seen", {})
    group = SimpleNamespace(send_msg=AsyncMock())
    monkeypatch.setattr("src.services.registry.service_manager.get_group", lambda *args, **kwargs: group)

    async def approve():
        assert await authorization.respond(source("确认", user_id=7, message_id=813))

    return approve
