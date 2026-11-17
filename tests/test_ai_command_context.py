from pathlib import Path
import sys
from types import SimpleNamespace

import nonebot
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services._ai.command_context import available_commands
from src.services.base import BaseService, service_action
from src.services.registry import ServiceManager
from src.support.core import Services
from src.support.db import GroupDatabase


class ExampleService(BaseService):
    service_type = Services.Tarot
    default_config = {'enabled': True}

    @service_action(cmd='查看牌义', need_arg=True, desc='查看指定牌的含义')
    async def reading(self, event, arg):
        pass

    @service_action(cmd='管理牌库', desc='管理牌库', require_admin=True)
    async def manage(self, event):
        pass

    @service_action(cmd='内部调试', desc='内部调试', visible=False)
    async def debug(self, event):
        pass


@pytest.fixture
def catalog(tmp_path):
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    manager = SimpleNamespace(_service_classes={Services.Tarot: ExampleService}, service_commands={})
    ServiceManager._collect_service_commands(manager, ExampleService)
    manager.get_service_commands = lambda service: manager.service_commands[service]
    group = SimpleNamespace(db=db)
    manager.get_group = lambda *args, **kwargs: group
    event = SimpleNamespace(group_id=123, self_id=99, user_id=7, sender=SimpleNamespace(role='member'))
    yield manager, event, db
    db.conn.close()


@pytest.mark.asyncio
async def test_catalog_uses_actual_metadata_and_filters_visibility_and_permissions(catalog):
    manager, event, db = catalog
    entries = await available_commands(manager, event, None)
    reading = next(item for item in entries if item['command'].endswith('查看牌义'))
    assert reading['accepts_arguments'] and reading['description'] == '查看指定牌的含义'
    assert not any(item['command'].endswith(('管理牌库', '内部调试')) for item in entries)
    event.sender.role = 'admin'
    entries = await available_commands(manager, event, None)
    assert any(item['command'].endswith('管理牌库') for item in entries)


@pytest.mark.asyncio
async def test_disabled_features_and_disabled_services_are_not_advertised_as_available(catalog):
    manager, event, db = catalog
    db.upsert_service_config('tarot', {'enabled': False})
    entries = await available_commands(manager, event, None)
    assert not any(item['command'].endswith('查看牌义') for item in entries)
    db.upsert_service_config('tarot', {'enabled': True})
    db.upsert_service_state_entry('tarot', 'features', 'tarot', False)
    entries = await available_commands(manager, event, None)
    assert not any(item['command'].endswith('查看牌义') for item in entries)


@pytest.mark.asyncio
async def test_custom_permission_is_checked_instead_of_guessed(catalog):
    manager, event, db = catalog
    command = next(item for item in manager.service_commands[Services.Tarot] if item.handler_name == 'reading')
    async def denied(bot, event):
        return False
    command.permission = denied
    entries = await available_commands(manager, event, None)
    assert not any(item['command'].endswith('查看牌义') for item in entries)
