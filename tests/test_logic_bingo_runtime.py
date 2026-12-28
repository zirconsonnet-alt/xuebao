import asyncio
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import nonebot
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services import logic_bingo


@pytest.fixture(autouse=True)
def isolate_bingo(tmp_path, monkeypatch):
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    monkeypatch.setattr(logic_bingo, "STATE_DIR", tmp_path / "games")
    monkeypatch.setattr(logic_bingo, "_manager", logic_bingo.BingoGameManager())
    monkeypatch.setattr(logic_bingo, "SUBMIT_INTERVAL_SECONDS", 0)


class FakeGenerator:
    def __init__(self):
        self.matrix = logic_bingo.numbers_to_matrix([31, 0, 0, 0, 0])
        self.sentences = [
            [f"{row}-{col}" for col in range(5)]
            for row in range(5)
        ]

    def check(self, matrix):
        if matrix == self.matrix:
            return True, "您成功连成一线！"
        return False, "您的逻辑有误！"


def game(*, deadline=None):
    return logic_bingo.BingoGame(
        code="1234",
        self_id="99",
        group_id=123,
        generator=FakeGenerator(),
        deadline=deadline or time.time() + 1800,
    )


def test_number_and_matrix_conversion_uses_row_bits():
    matrix = logic_bingo.numbers_to_matrix([31, 0, 16, 15, 1])
    assert matrix == [
        [1, 1, 1, 1, 1],
        [0, 0, 0, 0, 0],
        [1, 0, 0, 0, 0],
        [0, 1, 1, 1, 1],
        [0, 0, 0, 0, 1],
    ]
    assert logic_bingo.matrix_to_numbers(matrix) == [31, 0, 16, 15, 1]


def test_vendored_generator_accepts_its_complete_witness():
    generator = logic_bingo.BingoGenerator(5)
    valid, reason = generator.check(generator.matrix)
    assert valid, reason


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Bingo 1 2 3 4 5", [1, 2, 3, 4, 5]),
        ("提交Bingo 31,0,16,15,1", [31, 0, 16, 15, 1]),
        ("Bingo 1 2 3 4", None),
        ("Bingo 1 2 3 4 32", None),
        ("Bingo 1 2 3 4 5 多余", None),
    ],
)
def test_group_answer_parser(text, expected):
    numbers, error = logic_bingo.parse_group_answer(text)
    assert numbers == expected
    if expected is None:
        assert error


def test_private_answer_requires_question_code():
    code, numbers, error = logic_bingo.parse_private_answer("1234 1 2 3 4 5")
    assert code == "1234" and numbers == [1, 2, 3, 4, 5] and not error
    code, numbers, error = logic_bingo.parse_private_answer("1 2 3 4 5")
    assert code is None and numbers is None and "题号" in error


def test_first_correct_submission_closes_question_and_awards_once(monkeypatch):
    manager = logic_bingo.get_bingo_manager()
    current = game()
    assert manager.register(current)
    sent = []
    reward = Mock(return_value={"awarded": 6})

    async def send(message):
        sent.append(message)
        return {"message_id": len(sent)}

    fake_group = SimpleNamespace(send_msg=send)
    monkeypatch.setattr(
        "src.support.group.group_context_factory.get_group",
        lambda *args, **kwargs: fake_group,
    )
    monkeypatch.setattr(logic_bingo, "render_bingo_board", lambda *args: b"png")
    monkeypatch.setattr(logic_bingo, "award_game_win", reward)

    async def run():
        first = await logic_bingo.submit_answer(
            code="1234",
            user_id=7,
            numbers=[31, 0, 0, 0, 0],
            source_group_id=123,
        )
        second = await logic_bingo.submit_answer(
            code="1234",
            user_id=8,
            numbers=[31, 0, 0, 0, 0],
            source_group_id=123,
        )
        return first, second

    first, second = asyncio.run(run())
    if current.task:
        current.task.cancel()
    assert first["status"] == "correct"
    assert second == {"status": "closed", "message": "本题已结束。"}
    assert len(sent) == 1
    reward.assert_called_once()


def test_wrong_answers_use_concise_receipt_and_independent_throttle(monkeypatch):
    manager = logic_bingo.get_bingo_manager()
    current = game()
    assert manager.register(current)

    async def run():
        results = []
        for value in range(7):
            results.append(await logic_bingo.submit_answer(
                code="1234",
                user_id=7,
                numbers=[value, 0, 0, 0, 0],
                source_group_id=123,
            ))
        return results

    results = asyncio.run(run())
    if current.task:
        current.task.cancel()
    assert all(item["status"] == "invalid" for item in results[:5])
    assert "30 秒" in results[5]["message"]
    assert results[6]["status"] == "throttled"


def test_duplicate_answer_is_reported_only_once(monkeypatch):
    manager = logic_bingo.get_bingo_manager()
    current = game()
    assert manager.register(current)

    async def run():
        return [
            await logic_bingo.submit_answer(
                code="1234",
                user_id=7,
                numbers=[0, 0, 0, 0, 0],
                source_group_id=123,
            )
            for _ in range(2)
        ]

    results = asyncio.run(run())
    if current.task:
        current.task.cancel()
    assert results[0]["status"] == "invalid"
    assert results[1] == {"status": "duplicate", "message": "已提交过该答案。"}


def test_timeout_publishes_answer_board_once(monkeypatch):
    manager = logic_bingo.get_bingo_manager()
    current = game(deadline=time.time() - 1)
    manager.by_group[current.group_id] = current
    manager.by_code[current.code] = current
    sent = []

    async def send(message):
        sent.append(message)

    fake_group = SimpleNamespace(send_msg=send)
    monkeypatch.setattr(
        "src.support.group.group_context_factory.get_group",
        lambda *args, **kwargs: fake_group,
    )
    monkeypatch.setattr(logic_bingo, "render_bingo_board", lambda *args: b"png")
    asyncio.run(manager.expire(current))
    assert current.status == "timeout"
    assert len(sent) == 1


def test_service_start_publishes_question_code_deadline_and_submission_format(monkeypatch):
    manager = logic_bingo.get_bingo_manager()
    generator = FakeGenerator()
    monkeypatch.setattr(logic_bingo, "BingoGenerator", lambda _size: generator)
    monkeypatch.setattr(logic_bingo, "render_bingo_board", lambda *args: b"png")
    sent = []
    service = object.__new__(logic_bingo.LogicBingoService)
    service._config = {"enabled": True}
    service.group = SimpleNamespace(send_msg=AsyncMock(side_effect=lambda message: sent.append(message)))
    current = SimpleNamespace(group_id=123, self_id=99, message_id=1)
    asyncio.run(service.start_bingo(current, SimpleNamespace()))
    game = manager.by_group[123]
    assert len(game.code) == 4
    rendered = str(sent[0])
    assert f"#{game.code}" in rendered
    assert "群内提交：Bingo 1 2 3 4 5" in rendered
    assert "私聊提交：题号 1 2 3 4 5" in rendered
    if game.task:
        game.task.cancel()


def test_pending_question_restores_from_disk():
    manager = logic_bingo.get_bingo_manager()
    current = game()
    manager.save(current)
    restored = logic_bingo.BingoGameManager()

    async def run():
        await restored.restore()
        loaded = restored.resolve_code("1234")
        if loaded and loaded.task:
            loaded.task.cancel()

    asyncio.run(run())
    loaded = restored.resolve_code("1234")
    assert loaded is not None
    assert loaded.group_id == 123
    assert loaded.generator.matrix == current.generator.matrix
