"""解析本轮消息来源；显式引用不依赖近期历史。"""

from nonebot.adapters.onebot.v11 import Message, MessageSegment

from .message_utils import build_message_record


def _value(obj, key, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _as_message(raw):
    """兼容 OneBot 原始响应里的字符串、数组和弦外消息段。"""
    if isinstance(raw, Message):
        return raw
    if isinstance(raw, str):
        return Message(raw)
    if isinstance(raw, dict):
        if "message" in raw:
            return _as_message(raw.get("message"))
        if "content" in raw and "type" not in raw:
            return _as_message(raw.get("content"))
        segment_type = raw.get("type")
        if segment_type:
            data = raw.get("data")
            if not isinstance(data, dict):
                data = {key: value for key, value in raw.items() if key != "type"}
            return Message([MessageSegment(segment_type, data)])
        text = raw.get("text")
        return Message(str(text)) if text else Message()
    result = Message()
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if item is None:
                continue
            if isinstance(item, str):
                result.extend(_as_message(item))
            elif isinstance(item, MessageSegment):
                result.append(item)
            elif isinstance(item, dict):
                result.extend(_as_message(item))
            else:
                result.extend(_as_message(str(item)))
        return result
    return Message(str(raw)) if raw is not None else Message()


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
    message = _as_message(raw_message)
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
        if not group_id or int(group_id) == int(getattr(event, 'group_id', 0) or 0):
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
        if group_id and int(group_id) != int(getattr(event, 'group_id', 0) or 0):
            return reference
        return _reference(payload, reference['message_id']) or reference
    except Exception:
        return reference


async def _load_referenced_images(bot, event, item):
    from .context_retrieval import resolve_message_media_urls
    urls, _error = await resolve_message_media_urls(
        bot, event, item["message_id"], media_type="image", sender_id=item.get("user_id", 0),
    )
    return urls


async def prepare_reference_context(assistant, event, config):
    """只解析显式引用消息；其他历史图片/视频由统一检索工具按需定位和查看。"""
    from .context_retrieval import resolve_message_media_urls
    config = dict(config or {})
    reference = config.get('_reply_reference')
    if '_reply_reference' not in config:
        reference = await resolve_reply_reference(event, assistant._get_runtime_bot())
    config['_reply_reference'] = reference
    records = [dict(item) for item in config.get('_conversation_records', [])]
    current = build_message_record(event.get_message())
    targets = []
    clarification = ''
    if reference:
        if reference.get('available'):
            target = dict(reference)
            message = target.get('message')
            segment_kinds = []
            for segment in message or []:
                kind = getattr(segment, 'type', None)
                if kind in {'image', 'video'} and kind not in segment_kinds:
                    segment_kinds.append(kind)
            loaded = bool(target.get('images') or target.get('videos'))
            if segment_kinds:
                for kind in segment_kinds:
                    field = 'images' if kind == 'image' else 'videos'
                    if target.get(field):
                        loaded = True
                        continue
                    urls, _error = await resolve_message_media_urls(
                        assistant._get_runtime_bot(), event, target['message_id'],
                        media_type=kind, sender_id=target.get('user_id', 0),
                    )
                    if urls:
                        target[field] = list(urls)
                        loaded = True
            if loaded or not segment_kinds:
                targets = [target]
                config['_reference_target_id'] = target['message_id']
                config['_reference_target_ids'] = [target['message_id']]
            else:
                clarification = '没能读取被引用消息的图片或视频，请重新发送或引用原图。'
        else:
            clarification = '没能取到被引用消息的内容，请重新引用或转发原消息。'
    config['_reference_clarification'] = clarification
    image_ids = {url: key for key, url in getattr(assistant, '_image_registry', {}).items()}
    video_ids = {url: key for key, url in getattr(assistant, '_video_registry', {}).items()}
    if targets:
        resolved = {
            item['message_id']: {key: value for key, value in item.items() if key != 'message'}
            for item in targets
        }
        records = [resolved.get(item.get('message_id'), item) for item in records]
        known_ids = {item.get('message_id') for item in records}
        records[0:0] = [
            dict(it) for it in resolved.values() if it.get('message_id') not in known_ids
        ]
    target_ids = {item['message_id'] for item in targets}
    for item in records:
        if item.get('message_id') not in target_ids:
            item['images'] = []
            item['videos'] = []
            item['image_ids'] = []
            item['video_ids'] = []
            item['media_refs'] = ''
            continue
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
    if '_conversation_records' in config or targets:
        config['_conversation_records'] = records
    if targets and any(item.get('images') for item in targets):
        # 只允许工具取用已解析的引用原图及本条新图；其他历史图片必须经检索工具按消息号查看。
        allowed = []
        for url in [url for item in targets for url in item.get('images', [])] + current['image_urls']:
            if url not in image_ids:
                image_ids[url] = assistant.register_image(url)
            if image_ids[url] not in allowed:
                allowed.append(image_ids[url])
        config['_reference_image_ids'] = allowed
    return config
