"""从现有指令元数据读取本群当前可用入口，不另维护一份命令清单。"""

import inspect

import nonebot

from src.services.feature_catalog import feature_enabled, feature_for_action


async def available_commands(manager, event, bot):
    if manager is None or not hasattr(manager, '_service_classes'):
        return []
    group = manager.get_group(event.group_id, self_id=event.self_id)
    role = str(getattr(getattr(event, 'sender', None), 'role', None) or 'member')
    prefixes = nonebot.get_driver().config.command_start
    prefix = '/' if '/' in prefixes else next((value for value in sorted(prefixes) if value), '')
    entries = []
    for service_type, service_cls in manager._service_classes.items():
        config = group.db.get_service_config(service_type.value) or {}
        enabled = config.get('enabled', service_cls.default_config.get('enabled', False))
        for command in manager.get_service_commands(service_type):
            if not enabled and not command.allow_when_disabled:
                continue
            method = getattr(service_cls, command.handler_name, None)
            meta = getattr(method, '__service_action__', {})
            if meta.get('require_owner') and role != 'owner':
                continue
            if meta.get('require_admin') and role not in {'admin', 'owner'}:
                continue
            if command.permission is not None:
                try:
                    allowed = command.permission(bot, event)
                    if inspect.isawaitable(allowed):
                        allowed = await allowed
                    if not allowed:
                        continue
                except Exception:
                    continue
            if not command.allow_when_disabled:
                feature = feature_for_action(service_type, command.handler_name)
                if feature is not None and not feature_enabled(group, feature, manager):
                    continue
                override = group.db.get_service_state_entry(service_type.value, 'features', feature.key) if feature else None
                if override is None and (config.get('feature_flags') or {}).get(command.handler_name) is False:
                    continue
            entries.append({'command': prefix + command.cmd, 'description': command.desc,
                            'accepts_arguments': command.need_arg})
    return entries
