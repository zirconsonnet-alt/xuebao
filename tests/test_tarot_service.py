import asyncio
from io import BytesIO
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from src.services.tarot import TarotService
from nonebot.adapters.onebot.v11 import Message
from src.vendors.nonebot_plugin_batarot.utils import load_tarot_data


@pytest.fixture
def tarot_delivery(monkeypatch):
    import src.services.tarot as tarot_module
    import src.services._ai.message_bridge as bridge_module

    captured = {}

    async def send_group_msg(**kwargs):
        captured.update(kwargs)
        return {"message_id": 4321}

    bot = SimpleNamespace(send_group_msg=send_group_msg)
    service = object.__new__(TarotService)
    service.group = SimpleNamespace(gateway=SimpleNamespace(_bot=lambda: bot))
    monkeypatch.setattr(tarot_module, "send_image_as_bytes", lambda _path: BytesIO(b"tarot-image"))
    monkeypatch.setattr(tarot_module, "send_image_as_base64", lambda _path: "base64://dGFyb3Q=")
    monkeypatch.setattr(
        bridge_module, "record_group_media_output",
        lambda group_id, **kwargs: captured.update({"recorded_group_id": group_id, **kwargs}) or True,
    )
    return service, captured


def test_random_tarot_displays_both_real_meanings_and_delivers_image(tarot_delivery, monkeypatch):
    import src.services.tarot as tarot_module

    service, captured = tarot_delivery
    cards, _ = load_tarot_data()
    # 使用真实抽牌与牌库，避免模拟返回值掩盖字段错位。
    monkeypatch.setattr(tarot_module.random, "choice", lambda items: "2" if "2" in items else items[-1])
    result = asyncio.run(service.draw_tarot_core(user_id=123, group_id=456))

    assert result["success"] is True
    assert result["data"] == {"card_name": "女祭司", "meaning_up": cards["2"]["meaning"]["up"],
                              "meaning_down": cards["2"]["meaning"]["down"]}
    assert f'正位含义: {cards["2"]["meaning"]["up"]}' in captured["text"]
    assert f'逆位含义: {cards["2"]["meaning"]["down"]}' in captured["text"]
    assert captured["group_id"] == captured["recorded_group_id"] == 456
    assert captured["image_bytes_list"] == [b"tarot-image"]
    assert captured["message_result"] == {"message_id": 4321}
    assert captured["message"][-1].type == "image"


@pytest.mark.parametrize("card_name", [card["name_cn"] for card in load_tarot_data()[0].values()])
def test_requested_tarot_card_is_not_replaced_by_random_card(tarot_delivery, card_name):
    service, captured = tarot_delivery
    cards, _ = load_tarot_data()
    card = next(card for card in cards.values() if card["name_cn"] == card_name)
    result = asyncio.run(service.draw_tarot_core(user_id=123, group_id=456, card_name=card_name))
    assert result["success"] is True
    assert result["data"] == {"card_name": card_name, "meaning_up": card["meaning"]["up"],
                              "meaning_down": card["meaning"]["down"]}
    assert f"塔罗牌: {card_name}" in captured["text"]


def test_unknown_tarot_card_does_not_silently_draw_another(tarot_delivery):
    service, captured = tarot_delivery
    result = asyncio.run(service.draw_tarot_core(user_id=123, group_id=456, card_name="不存在的牌"))
    assert result["success"] is False
    assert "未找到" in result["message"]
    assert not captured


def test_tarot_tool_accepts_requested_card_name():
    meta = TarotService.draw_tarot_core.__ai_tool__
    assert "card_name" in meta["parameters"]["properties"]
    assert "card_name" in meta["input_model"].model_fields


@pytest.mark.parametrize("arg, expected", [(None, ""), (Message(), ""), (Message("正义"), "正义")])
def test_tarot_command_preserves_random_draw_and_passes_requested_name(tarot_delivery, monkeypatch, arg, expected):
    service, captured = tarot_delivery
    service._config = {"enabled": True}
    async def draw(**kwargs):
        captured.update(kwargs)
        return {"success": True}
    monkeypatch.setattr(service, "draw_tarot_core", draw)
    asyncio.run(service.draw_tarot(SimpleNamespace(user_id=123, group_id=456), arg))
    assert captured == {"user_id": 123, "group_id": 456, "card_name": expected}


def test_tarot_fortune_normalizes_bytesio_before_bridge(tarot_delivery, monkeypatch):
    import src.services.tarot as tarot_module

    service, captured = tarot_delivery
    monkeypatch.setattr(tarot_module, "load_fortune_descriptions", lambda: {"81-90": ["好运连连"]})
    monkeypatch.setattr(tarot_module.random, "choice", lambda items: items[0])
    monkeypatch.setattr(tarot_module.random, "randint", lambda start, end: 88)
    result = asyncio.run(service.fortune_core(user_id=123, group_id=456))
    assert result["success"] is True
    assert captured["recorded_group_id"] == 456
    assert captured["image_bytes_list"] == [b"tarot-image"]
    assert captured["message_result"] == {"message_id": 4321}


def test_unknown_card_command_reports_failure_instead_of_silently_returning(tarot_delivery):
    service, captured = tarot_delivery
    service._config = {"enabled": True}
    async def send(message):
        captured['error'] = message
    service.group.send_msg = send
    asyncio.run(service.draw_tarot(SimpleNamespace(user_id=123, group_id=456), Message('不存在的牌')))
    assert '未找到' in captured['error']
    assert 'message' not in captured
