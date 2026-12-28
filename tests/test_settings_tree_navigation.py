import ast
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services import menu_navigation as menu
from src.services import settings_navigation as settings
from src.services.base import BaseService, ServiceCommand
from src.support.core import Services
from src.support.db import GroupDatabase


class SettingsService(BaseService):
    service_type = Services.AI
    default_config = {"enabled": True, "voice": False, "limit": 3}
    settings_schema = [
        {"key": "voice", "title": "语音", "type": "bool", "group": "能力"},
        {"key": "limit", "title": "次数", "type": "int", "group": "限频", "min_value": 1, "max_value": 10},
    ]


def event(text="/设置", role="admin"):
    return SimpleNamespace(self_id=346241182, group_id=123, user_id=7, sender=SimpleNamespace(role=role), get_message=lambda: Message(text))


@pytest.fixture
def runtime(tmp_path):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    sent = []
    async def send(value): sent.append(value)
    async def member(user_id): return {"role": "admin"}
    group = SimpleNamespace(group_id=123, self_id=346241182, group_path=tmp_path, db=db, send_msg=send, get_group_member_info=member)
    service = SettingsService(group)
    command = ServiceCommand("测试功能", "probe", False, None, None, 2, True, "测试说明")
    class Manager:
        _service_classes = {Services.AI: SettingsService}
        def get_group(self, *args, **kwargs): return group
        async def get_service(self, *args, **kwargs): return service
        def get_service_commands(self, *args): return [command]
    yield SimpleNamespace(manager=Manager(), group=group, service=service, sent=sent)
    db.conn.close()


def install(monkeypatch, choices, role="admin"):
    from unittest.mock import AsyncMock
    monkeypatch.setattr("src.support.authorization.confirm", AsyncMock(return_value=True))
    choices = iter(choices)
    cards = []
    async def wait(*args, **kwargs):
        value = next(choices, None)
        return None if value is None else event(value, role)
    async def render(card):
        cards.append(card)
        return MessageSegment.image("base64://test")
    monkeypatch.setattr(settings, "wait_menu_event", wait)
    monkeypatch.setattr(menu, "render_card_message", render)
    return cards


def run(runtime, origin=None, initial=None):
    asyncio.run(menu.open_service_navigation(runtime.manager, origin or event(), object(), initial, settings=True))


def test_settings_entry_uses_shared_navigation(runtime, monkeypatch):
    install(monkeypatch, [])
    source = ast.parse(Path("src/app.py").read_text(encoding="utf-8"))
    handle = next(n for n in source.body if isinstance(n, ast.AsyncFunctionDef) and n.name == "handle_settings")
    handle.decorator_list = []
    namespace = {"Matcher": object, "GroupMessageEvent": object, "Message": Message, "service_manager": runtime.manager, "_parse_service_choice": lambda text: None, "_is_admin": lambda event: True}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[handle], type_ignores=[])), "settings_entry", "exec"), namespace)
    asyncio.run(namespace["handle_settings"](object(), event(), Message()))
    assert len(runtime.sent) == 1
    assert runtime.sent[0].startswith("⚙️ 机器人设置")
    assert '1. 💬 参与方式' in runtime.sent[0]
    assert '2. 🧩 功能管理' in runtime.sent[0]
    assert '3. ⚙️ 更多设置' in runtime.sent[0]


@pytest.mark.parametrize("mode", ["text", "image"])
def test_classified_settings_toggle_master_without_duplicate_feedback(runtime, monkeypatch, mode):
    runtime.group.db.upsert_service_state_entry(*menu._MODE_STATE, mode)
    cards = install(monkeypatch, ["2", "2", "1", "0", "0", "0"])
    run(runtime)
    assert runtime.group.db.get_service_state_entry('ai', 'features', 'chat_ai') is False
    assert runtime.service.enabled is True  # 同服务的语音朗读功能仍可独立使用。
    assert len(runtime.sent) == 7
    assert runtime.sent[-1].startswith("⚙️ 设置已保存")
    if mode == "text":
        assert not cards
        assert "和雪豹聊天已关闭" in runtime.sent[3]
        assert "服务总开关" not in runtime.sent[3]
    else:
        assert len(cards) == 6
        assert all(value.type == "image" for value in runtime.sent[:-1])
        assert "和雪豹聊天已关闭" in cards[3]["text"]


def test_feature_switch_persists_and_returns_to_parent(runtime, monkeypatch):
    install(monkeypatch, ["2", "2", "1", "0", "0", "0"])
    run(runtime)
    assert not runtime.service.is_feature_enabled("probe")
    assert "和雪豹聊天已关闭" in runtime.sent[3]
    assert runtime.group.db.get_service_config("ai")["feature_flags"]["probe"] is False


def test_grouped_config_bool_and_validated_number(runtime, monkeypatch):
    install(monkeypatch, ["1", "2", "6", "0", "0", "0", "0"])
    run(runtime, initial=Services.AI)
    assert runtime.service.get_config_value("voice") is True
    assert runtime.service.get_config_value("limit") == 6
    assert any("当前值：3" in str(value) for value in runtime.sent)
    assert any("次数已更新为：6" in str(value) for value in runtime.sent)


def test_invalid_config_does_not_change_saved_value(runtime, monkeypatch):
    install(monkeypatch, ["2", "99", "退出"])
    run(runtime, initial=Services.AI)
    assert runtime.service.get_config_value("limit") == 3
    assert "数值不能大于 10" in runtime.sent[-1]


def test_member_cannot_open_settings(runtime, monkeypatch):
    install(monkeypatch, [])
    run(runtime, event(role="member"))
    assert runtime.sent == ["仅群主或管理员可使用机器人设置。"]
    assert runtime.service.enabled


def test_permission_is_rechecked_before_mutation(runtime, monkeypatch):
    install(monkeypatch, ["1"], role="member")
    run(runtime, initial=Services.AI)
    assert runtime.service.enabled
    assert len(runtime.sent) == 1


def test_settings_display_switch_controls_both_entries(runtime, monkeypatch):
    cards = install(monkeypatch, ["3", "4", "2", "0", "0", "0"])
    run(runtime)
    assert len(runtime.sent) == 7
    assert len(cards) == 3
    assert menu.get_menu_output_mode(runtime.group) == "image"


def test_master_toggle_preserves_bot_admin_requirement(runtime, monkeypatch):
    runtime.service.enabled = False
    runtime.service.enable_requires_bot_admin = True
    async def member(user_id): return {"role": "admin" if user_id == 7 else "member"}
    runtime.group.get_group_member_info = member
    install(monkeypatch, ["2", "2", "1", "退出"])
    run(runtime)
    assert not runtime.service.enabled
    assert len(runtime.sent) == 4
    assert "群权限" in runtime.sent[-1]


def test_missing_dependency_still_has_a_navigable_settings_page(runtime, monkeypatch):
    install(monkeypatch, ["0", "0", "0"])
    run(runtime, initial=Services.Meme)
    assert "依赖未就绪" in runtime.sent[0]
    assert len(runtime.sent) == 4
