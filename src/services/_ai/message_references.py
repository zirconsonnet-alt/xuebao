"""解析本轮消息来源；显式引用不依赖近期历史。"""

import re

from nonebot.adapters.onebot.v11 import Message

from .message_utils import build_message_record


def _value(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def reply_message_id(event):
    reply_id = _value(getattr(event, 'reply', None), 'message_id', 0)
    if reply_id:
        return int(reply_id)
    for message in (event.get_message(), getattr(event, 'original_message', None)):
        for segment in message or []:
            if segment.type == 'reply':
                try:
                    return int(segment.data.get('id') or 0)
                except (TypeError, ValueError):
                    continue
    return 0


def _reference(payload, message_id):
    raw_message = _value(payload, 'message')
    if raw_message is None:
        return None
    message = raw_message if isinstance(raw_message, Message) else Message(raw_message)
    media = build_message_record(message)
    sender = _value(payload, 'sender', {})
    return {
        'message_id': message_id, 'user_id': int(_value(sender, 'user_id', 0) or 0),
        'name': str(_value(sender, 'card') or _value(sender, 'nickname') or ''),
        'time': _value(payload, 'time', 0), 'text': message.extract_plain_text() or media['text'],
        'images': media['image_urls'], 'videos': media['video_urls'],
        'markers': media['markers'], 'message': message, 'available': True,
    }


def event_reply_reference(event):
    message_id = reply_message_id(event)
    if not message_id:
        return None
    reply = getattr(event, 'reply', None)
    if reply is not None:
        group_id = _value(reply, 'group_id')
        if not group_id or int(group_id) == int(event.group_id):
            reference = _reference(reply, message_id)
            if reference and reference['message']:
                return reference
    return {'message_id': message_id, 'available': False}


async def resolve_reply_reference(event, bot):
    reference = event_reply_reference(event)
    if reference is None or reference['available']:
        return reference
    try:
        payload = await bot.get_msg(message_id=reference['message_id'])
        if int(_value(payload, 'message_id', 0) or 0) != reference['message_id']:
            return reference
        group_id = _value(payload, 'group_id')
        if group_id and int(group_id) != int(event.group_id):
            return reference
        return _reference(payload, reference['message_id']) or reference
    except Exception:
        return reference


def is_image_question(text):
    return bool(
        re.search(r'图|照片|相片|这张|那张|这幅|那幅', text)
        and re.search(r'什么|啥|识别|描述|看(?:看|下|一下|一眼|这|那|图|照片)|分析|解读|文字|写了|读出|哪|怎么|是不是|判断|比较|对比|区别|说说|讲讲|吗|呢|[?？]', text)
        and not re.search(r'画图|帮我画|生成图片|生成一张|画一张|绘制', text)
    )


def _image_target(event, text, records):
    candidates = [item for item in records if item.get('images') and item.get('message_id') != getattr(event, 'message_id', 0)]
    # “我发的”优先按QQ号判断，不能被别人的新图片覆盖。
    own = bool(re.search(r'我(?:刚刚|刚才|刚|之前|前面|最近|上次|先前)?(?:在群里)?(?:发|传|上传)|我的', text))
    mentions = {int(segment.data['qq']) for segment in event.get_message()
                if segment.type == 'at' and str(segment.data.get('qq', '')).isdigit()
                and int(segment.data['qq']) != int(getattr(event, 'self_id', 0))}
    if own:
        candidates = [item for item in candidates if item['user_id'] == event.user_id]
    elif len(mentions) == 1:
        candidates = [item for item in candidates if item['user_id'] in mentions]
    elif len(mentions) > 1:
        return None, '请引用你说的那条图片消息。'
    else:
        named = {item['user_id'] for item in candidates if item.get('name') and item['name'] in text}
        if len(named) == 1:
            candidates = [item for item in candidates if item['user_id'] in named]
        elif len(named) > 1:
            return None, '请引用你说的那条图片消息。'
        elif re.search(r'他|她|他们|她们', text) and len({item['user_id'] for item in candidates}) != 1:
            return None, '请引用你说的那条图片消息。'
    if not candidates:
        return None, '没找到你指的图片，请引用那条图片消息再问。'
    candidates.sort(key=lambda item: (item.get('order', 0), item.get('time', 0)))
    if re.search(r'刚刚|刚才|刚发|刚.{0,4}发|最近|最后|上一张', text):
        candidates = candidates[-1:]
    if len(candidates) != 1 or len(candidates[0]['images']) != 1:
        return None, '有多张图片，请引用你要问的那条图片消息，并说明是哪一张。'
    return candidates[0], ''


async def prepare_reference_context(assistant, event, config):
    """只修改本轮配置；媒体编号和原消息ID同时交给回答链路。"""
    config = dict(config or {})
    reference = config.get('_reply_reference')
    if '_reply_reference' not in config:
        reference = await resolve_reply_reference(event, assistant._get_runtime_bot())
    config['_reply_reference'] = reference
    records = [dict(item) for item in config.get('_conversation_records', [])]
    text = str(config.get('_conversation_user_text', event.get_message().extract_plain_text()))
    current = build_message_record(event.get_message())
    target, clarification = None, ''
    if reference:
        if reference['available']:
            target = reference
        else:
            clarification = '没能取到被引用消息的内容，请重新引用或转发原消息。'
    elif is_image_question(text) and not current['image_urls']:
        target, clarification = _image_target(event, text, config.get('_reference_records', records))
    if target:
        config['_reference_target_id'] = target['message_id']
        if not reference and not any(item['message_id'] == target['message_id'] for item in records):
            records.insert(0, dict(target))
    config['_reference_clarification'] = clarification
    image_ids = {url: key for key, url in getattr(assistant, '_image_registry', {}).items()}
    video_ids = {url: key for key, url in getattr(assistant, '_video_registry', {}).items()}
    for item in records:
        for field, registry, register in (
            ('images', image_ids, assistant.register_image), ('videos', video_ids, assistant.register_video),
        ):
            ids = []
            for url in item.get(field, []):
                if url not in registry:
                    registry[url] = register(url)
                ids.append(registry[url])
            item['image_ids' if field == 'images' else 'video_ids'] = ids
        item['media_refs'] = ' '.join([f'[图片:{key}]' for key in item['image_ids']] + [f'[视频:{key}]' for key in item['video_ids']])
    if '_conversation_records' in config:
        config['_conversation_records'] = records
    if target and target.get('images'):
        # 只允许工具取用已解析的原图及本条新图，防止模型选中其他人的背景图。
        allowed = []
        for url in target['images'] + current['image_urls']:
            if url not in image_ids:
                image_ids[url] = assistant.register_image(url)
            allowed.append(image_ids[url])
        config['_reference_image_ids'] = allowed
    return config
