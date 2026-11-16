"""记录当前工具真正成功发送的交付，避免模型再发一遍。"""

from contextlib import contextmanager
from contextvars import ContextVar


_delivery = ContextVar('xuebao_tool_delivery', default=None)


@contextmanager
def capture_delivery():
    deliveries = []
    token = _delivery.set(deliveries)
    try:
        yield deliveries
    finally:
        _delivery.reset(token)


def record_delivery(receipt, *, kind='message'):
    deliveries = _delivery.get()
    if deliveries is None:
        return
    if hasattr(receipt, 'msg_ids'):
        for item in receipt.msg_ids:
            record_delivery(item, kind=kind)
        return
    if isinstance(receipt, dict):
        mid = receipt.get('message_id')
    else:
        mid = getattr(receipt, 'message_id', None)
    deliveries.append({'kind': kind, 'message_id': mid})


def quoted_message(message):
    from src.services._ai.model_requests import current_model_run
    from nonebot.adapters.onebot.v11 import Message, MessageSegment
    run = current_model_run()
    message_id = getattr(run, 'quote_message_id', None)
    if message_id:
        return Message(MessageSegment.reply(int(message_id))) + Message(message)
    return message


def quote_unimessage(message):
    from src.services._ai.model_requests import current_model_run
    from nonebot_plugin_alconna import UniMessage
    run = current_model_run()
    message_id = getattr(run, 'quote_message_id', None)
    return UniMessage.reply(str(message_id)) + message if message_id else message
