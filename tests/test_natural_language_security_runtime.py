import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

from nonebot.adapters.onebot.v11 import Message

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services import menu_navigation
from src.services import settings_feature_navigation as settings_navigation
from src.services import settings_navigation as settings_editor


def event(text):
    return SimpleNamespace(
        self_id=99,
        group_id=123,
        user_id=7,
        sender=SimpleNamespace(role="admin"),
        get_message=lambda: Message(text),
    )


class FakeAssistant:
    def __init__(self):
        self.character = SimpleNamespace(name="雪豹")
        self.character_dict = {
            "雪豹": SimpleNamespace(name="雪豹"),
            "宝宝": SimpleNamespace(name="宝宝"),
        }
        self._config = {"current_character": "雪豹"}
        self.set_calls = []
        self.save_calls = 0

    def get_character_names(self):
        return list(self.character_dict)

    def set_character(self, character, previous=None):
        self.set_calls.append((character.name, previous))
        self.character = character

    def _save_config(self):
        self.save_calls += 1


def test_locked_character_is_hidden_from_settings_and_forged_choice_is_ignored(
    monkeypatch,
):
    assistant = FakeAssistant()
    manager = SimpleNamespace(
        _service_classes={},
        get_group=lambda *args, **kwargs: None,
        get_service=lambda *args, **kwargs: None,
    )
    cards = []
    titles_seen = []
    responses = iter([event("3"), event("人格"), None])

    async def send_page(group, card, cleanup=None):
        cards.append(card)
        return True

    async def wait_menu(origin, *, titles=(), **kwargs):
        titles_seen.append(list(titles))
        return next(responses)

    monkeypatch.setattr(settings_navigation, "CHARACTER_SWITCHING_ENABLED", False)
    monkeypatch.setattr(menu_navigation, "_send_page", send_page)
    monkeypatch.setattr(settings_editor, "wait_menu_event", wait_menu)

    asyncio.run(settings_navigation.navigate(manager, object(), event("/设置")))

    assert cards[1]["title"] == "更多设置"
    assert [item["title"] for item in cards[1]["items"]] == [
        "语音",
        "限频",
        "菜单显示",
        "其他配置",
        "用量记录",
    ]
    assert "人格" not in titles_seen[1]
    assert assistant.character.name == "雪豹"
    assert assistant.set_calls == []
    assert assistant.save_calls == 0


def test_character_switch_callback_enforces_lock_without_changing_enabled_behavior(
    monkeypatch,
):
    assistant = FakeAssistant()
    monkeypatch.setattr(settings_navigation, "CHARACTER_SWITCHING_ENABLED", False)
    assert settings_navigation._apply_character_switch(assistant, "宝宝") is False
    assert assistant.character.name == "雪豹"
    assert assistant._config["current_character"] == "雪豹"
    assert assistant.set_calls == []
    assert assistant.save_calls == 0

    monkeypatch.setattr(settings_navigation, "CHARACTER_SWITCHING_ENABLED", True)
    assert [name for _, name in settings_navigation._more_sections()] == [
        "人格",
        "语音",
        "限频",
        "菜单显示",
        "其他配置",
        "用量记录",
    ]
    assert settings_navigation._apply_character_switch(assistant, "宝宝") is True
    assert assistant.character.name == "宝宝"
    assert assistant._config["current_character"] == "宝宝"
    assert assistant.set_calls == [("宝宝", "雪豹")]
    assert assistant.save_calls == 1
