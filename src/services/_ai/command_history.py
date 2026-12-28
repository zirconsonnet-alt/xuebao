"""原生命令及真实 API 结果留痕，不调用模型、不重复执行命令。"""

import re

from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent
from nonebot.matcher import Matcher, current_matcher
from nonebot.message import run_preprocessor, run_postprocessor
from nonebot.typing import T_State

from .conversation_state import get_conversation_state
from .message_utils import _iter_message_segments


_REGISTERED = False
_ROOT_KEY = '_xuebao_command_root'


def _state(group_id, self_id):
    from src.services.registry import service_manager
    group = service_manager.get_group(group_id, self_id=self_id)
    return get_conversation_state(group, self_id)


def _find(state, message_id):
    return next((item for item in state.tasks if item.get('kind') == 'command' and item['message_id'] == message_id), None)


def _save(state, record):
    operations = record['operations'][-12:]
    record['operations'] = operations
    record['reply'] = '\n'.join(item['summary'] for item in operations)[-1600:]
    record['tools'] = [{'name': 'direct_command', 'result': {
        'status': record['status'], 'operations': operations,
    }}]
    state.save('tasks', list(state.tasks))


async def before_command(matcher: Matcher, event: GroupMessageEvent, state: T_State):
    root = matcher.state.get(_ROOT_KEY)
    text = event.get_message().extract_plain_text().strip()
    parsed = state.get('_prefix') or {}
    if not root and not text.startswith(('*', '/')) and not parsed.get('command'):
        return
    root = root or {'group_id': event.group_id, 'self_id': event.self_id, 'message_id': event.message_id}
    new_root = not matcher.state.get(_ROOT_KEY)
    matcher.state[_ROOT_KEY] = state[_ROOT_KEY] = root
    conversation = _state(root['group_id'], root['self_id'])
    if new_root:
        # 命令打开窗口只用于保持上下文，不算作用户主动和雪豹聊天。
        conversation.summon(event.user_id, event.message_id, direct=False)
        from src.services.menu_navigation import cancel_active_menu

        cancel_active_menu(
            self_id=event.self_id,
            group_id=event.group_id,
            user_id=event.user_id,
        )
    record = _find(conversation, root['message_id'])
    if record is None:
        sensitive = bool(re.search(r'cookie|token|api[_ -]?key|密钥|密码|授权码', text, re.I))
        public_text = '敏感配置命令（参数已隐藏）' if sensitive else text[:1000]
        observed = conversation.observe(event, effective=False)
        if sensitive and observed is not None:
            observed['text'] = public_text
            conversation.save('recent', list(conversation.recent))
        record = dict(kind='command', message_id=root['message_id'], user_id=event.user_id,
                      time=conversation.clock(), request_text=public_text, sensitive=sensitive, status='received',
                      response_id=None, delivered=False, reply='', tools=[], operations=[])
        conversation.tasks.append(record)
    _save(conversation, record)


def _summary(api, data):
    if api in {'send_group_msg', 'send_msg', 'send_group_forward_msg', 'send_forward_msg'}:
        content = []
        for segment in _iter_message_segments(data.get('message', data.get('messages'))):
            if segment.type == 'text':
                content.append(str(segment.data.get('text', ''))[:600])
            elif segment.type == 'music':
                content.append('音乐卡片：' + str(segment.data.get('title') or segment.data.get('id') or ''))
            elif segment.type != 'reply':
                content.append('[' + segment.type + ']')
        return ('发送：' + ' '.join(content))[:800]
    targets = {key: data[key] for key in ('group_id', 'user_id', 'duration', 'enable') if key in data}
    return f'{api}：{targets}'


async def record_api_result(bot: Bot, exception: Exception | None, api: str, data: dict, result):
    matcher = current_matcher.get(None)
    root = matcher.state.get(_ROOT_KEY) if matcher is not None else None
    if root is None:
        return
    # 只记录操作与交付，查询返回的大段资料和平台凭据不进入聊天历史。
    if not api.startswith(('send_', 'set_', 'delete_', 'upload_', 'move_', 'create_')):
        return
    state = _state(root['group_id'], root['self_id'])
    record = _find(state, root['message_id'])
    if record is None:
        return
    summary = api + '（敏感配置内容已隐藏）' if record.get('sensitive') else _summary(api, data)
    operation = {'api': api, 'success': exception is None, 'summary': summary if exception is None else f'{api} 调用失败'}
    mid = result.get('message_id') if isinstance(result, dict) else None
    if mid is not None:
        operation['message_id'] = mid
        record['response_id'] = mid
        record['delivered'] = True
    record['operations'].append(operation)
    record['status'] = 'api_failed' if exception is not None else 'api_completed'
    _save(state, record)


async def after_command(matcher: Matcher, exception: Exception | None):
    root = matcher.state.get(_ROOT_KEY)
    if root is None:
        return
    state = _state(root['group_id'], root['self_id'])
    record = _find(state, root['message_id'])
    if record is None:
        return
    if exception is not None:
        record['status'] = 'handler_failed'
    elif not record['operations']:
        record['status'] = 'handled_without_delivery'
    _save(state, record)


def register_command_history():
    global _REGISTERED
    if _REGISTERED:
        return
    run_preprocessor(before_command)
    run_postprocessor(after_command)
    Bot.on_called_api(record_api_result)
    _REGISTERED = True
