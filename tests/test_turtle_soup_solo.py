import asyncio
from dataclasses import asdict
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import nonebot
from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.vendors.nonebot_plugin_sp import ai_host
from src.vendors.nonebot_plugin_sp.question_bank import (
    BUNDLED_BANKS, Puzzle, fingerprint, load_puzzles, normalize_records, read_bank,
)


@pytest.fixture
def solo_module():
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.vendors.nonebot_plugin_sp import solo
    return solo


@pytest.fixture(autouse=True)
def isolate_game_storage(tmp_path, monkeypatch):
    try:
        nonebot.get_driver()
    except ValueError:
        nonebot.init()
    from src.vendors.nonebot_plugin_sp import solo
    monkeypatch.setattr(solo, 'STATE_DIR', tmp_path / 'games', raising=False)
    async def classify(_game, text, *, scope=None):
        if '公布汤底' in text:
            return 'end'
        return solo.SoloTurtleSoupGame.intent(text)
    monkeypatch.setattr(ai_host, 'classify_message', classify)
    async def assess(_puzzle):
        return 20
    monkeypatch.setattr(ai_host, 'assess_question_limit', assess)


def puzzle(**overrides):
    fields = dict(id=fingerprint("完整汤面", "完整汤底"), title="测试题", surface="完整汤面",
                  bottom="完整汤底", hints=("先想想时间",))
    fields.update(overrides)
    return Puzzle(**fields)


def event(text, user=7, group=123, self_id=99):
    return GroupMessageEvent(time=0, self_id=self_id, post_type="message", message_type="group",
                             sub_type="normal", user_id=user, group_id=group, message_id=1,
                             message=Message(text), raw_message=text, font=0,
                             sender={"user_id": user, "nickname": "群友", "role": "member"})


def game_with_output(solo):
    game = solo.SoloTurtleSoupGame(123, 7, "99")
    game.puzzle = puzzle()
    game._started = True
    game.max_questions = game.remaining_questions = 200
    sent = []

    async def send(message):
        sent.append(str(message))
        return {'message_id': 100 + len(sent)}

    game.send = send
    return game, sent


def test_adapt_all_sources_and_deduplicate_training_rows(tmp_path):
    records = [
        {"title": "甲", "surface": "同一汤面", "bottom": "同一汤底", "user_guess": "猜测一", "label": "T"},
        {"surface": "同一汤面", "bottom": "同一汤底", "user_guess": "猜测二", "label": "F"},
        {"puzzle": "另一汤面", "answer": "另一汤底"},
        {"story": "第三汤面", "answer": "第三汤底", "hints": ["提示"]},
        {"surface": "缺少答案"},
    ]
    normalized = normalize_records(records, "来源")
    assert len(normalized) == 3
    assert normalized[-1].hints == ("提示",)
    path = tmp_path / "bank.jsonl"
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in records), encoding="utf-8")
    assert len(read_bank(path)) == 3
    (tmp_path / "second.json").write_text(json.dumps([asdict(normalized[0])]), encoding="utf-8")
    assert len(load_puzzles([tmp_path])) == 3


def test_bundled_downloads_have_provenance_and_real_puzzles():
    banks = load_puzzles([BUNDLED_BANKS])
    assert len(banks) >= 446
    assert len({item.id for item in banks}) == len(banks)
    assert all(item.surface and item.bottom and item.sources for item in banks)
    assert {source for item in banks for source in item.sources} >= {
        "turtlebench", "turtlebench_extended_zh", "astrbot_soupai", "situation_puzzle",
    }


@pytest.mark.asyncio
async def test_more_than_40_questions_always_send_complete_puzzle(monkeypatch):
    captured = []

    async def request(instruction, payload):
        captured.append(payload)
        return {"answer": "是", "solved": False}

    monkeypatch.setattr(ai_host, "request_json", request)
    original = puzzle(surface="完整汤面" * 1000, bottom="完整汤底" * 1000)
    records = []
    for index in range(100):
        result = await ai_host.answer_question(original, records, f"问题{index}？")
        records.append({"question": "很长的问题" * 100, "answer": result["answer"]})
    assert len(captured) == 100
    assert all(item["puzzle"] == asdict(original) for item in captured)
    assert len(captured[-1]["history"]) < len(records)
    assert len(records) == 100


@pytest.mark.asyncio
async def test_traditional_puzzle_is_simplified_offline_without_changing_bank_or_identity(monkeypatch, tmp_path):
    request = AsyncMock(side_effect=AssertionError("中文题目不应调用翻译模型"))
    monkeypatch.setattr(ai_host, "request_json", request)
    bank = read_bank(BUNDLED_BANKS / "turtlebench_extended_zh.json")
    source = next(item for item in bank if item.title == "從未熄滅的燈")
    result = await ai_host.prepare_chinese(source, tmp_path)
    assert result.title == "从未熄灭的灯"
    assert result.surface == "某人每天晚上都会发现门口的灯亮着，但他并没有开过。为什么？"
    assert result.bottom == (
        "他的父亲习惯晚上等他回家后才睡觉，会在门口留灯，这是父亲的爱，"
        "即使父亲已经去世，他的朋友特意继续这个习惯，悄悄帮他点亮。"
    )
    assert result.id == source.id and result.sources == source.sources
    assert "他的父親" in source.bottom
    assert not list(tmp_path.glob("*.json"))
    request.assert_not_awaited()


@pytest.mark.asyncio
async def test_saved_hints_and_host_output_simplified_but_player_question_preserved(solo_module, monkeypatch):
    game, _ = game_with_output(solo_module)
    game.puzzle = puzzle(title="門燈", surface="燈亮著", bottom="朋友幫他點燈", hints=("門口有燈",))
    game.records = [{"hint": "別忘了門口"}, {"question": "他還在等嗎？", "answer": "是"}]
    game.save_state()
    saved = solo_module.SoloTurtleSoupGame.restore(game.state_path)
    assert (saved.puzzle.title, saved.puzzle.surface, saved.puzzle.bottom) == ("门灯", "灯亮着", "朋友帮他点灯")
    assert saved.puzzle.hints == ("门口有灯",)
    assert saved.records == [{"hint": "别忘了门口"}, {"question": "他還在等嗎？", "answer": "是"}]
    assert "published_bottom" not in saved.public_state()
    monkeypatch.setattr(ai_host, "request_json", AsyncMock(side_effect=[
        {"hint": "想想這盞燈"}, {"hint": "朋友幫他點燈"},
    ]))
    assert await ai_host.generate_hint(saved.puzzle, saved.records) == "想想这盏灯"
    with pytest.raises(ValueError, match="提示格式无效"):
        await ai_host.generate_hint(saved.puzzle, saved.records)


def _unlock(user_id, *args, **kwargs):
    from src.support.achievements import ACHIEVEMENTS, AchievementUnlock
    first_game = next(item for item in ACHIEVEMENTS if item.achievement_id == "first_game")
    return [AchievementUnlock(user_id, first_game, reward_points=5)]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["host", "companion"])
async def test_timeout_sends_real_achievement_mentions_and_literal_puzzle_text(solo_module, monkeypatch, mode):
    bot = SimpleNamespace(self_id="99", send_group_msg=AsyncMock(return_value={"message_id": 1}))
    monkeypatch.setattr(nonebot, "get_bot", lambda *args: bot)
    monkeypatch.setattr(solo_module, "record_game_result", _unlock)
    monkeypatch.setattr(solo_module, "save_game_settlement", Mock())
    game = solo_module.SoloTurtleSoupGame(123, 7, "99", mode=mode)
    game.puzzle = puzzle(bottom="纯文本[CQ:at,qq=999]")
    game.records = [{"user_id": 8, "question": "谁？", "answer": "不重要"}]
    await game.finish_game("10分钟无人参与，游戏结束。")
    message = bot.send_group_msg.await_args.kwargs["message"]
    assert sorted(segment.data["qq"] for segment in message if segment.type == "at") == ["7", "8"]
    plain = message.extract_plain_text()
    assert ("🐢 主持人：" in plain) == (mode == "companion")
    assert "初入豹群（普通，+5积分）" in plain
    assert plain.count("[CQ:at") == 1 and plain.endswith("汤底：\n纯文本[CQ:at,qq=999]")


@pytest.mark.asyncio
@pytest.mark.parametrize("winner", [None, 8])
async def test_human_host_mvp_and_achievement_mentions(solo_module, monkeypatch, winner):
    from src.vendors.nonebot_plugin_sp import game as human
    bot = SimpleNamespace(self_id="99", set_group_card=AsyncMock())
    monkeypatch.setattr(nonebot, "get_bot", lambda *args: bot)
    monkeypatch.setattr(human, "record_game_result", _unlock)
    monkeypatch.setattr(human, "award_game_win", Mock())
    monkeypatch.setattr(human, "on_message", Mock())
    monkeypatch.setattr(human, "on_command", Mock())
    game = human.TurtleSoupGame(123, 7, "群主", 1, 10)
    game.game_is_running = False
    game.winner = winner
    game.answer = 12
    game.qa_records = {1: (8, 2, 3)}
    game.calculate_mvp = AsyncMock(return_value=[(8, 1)])
    game.send = AsyncMock()
    await game.start_game()
    result = game.send.await_args.args[0]
    mentions = [s.data["qq"] for s in result if s.type == "at"]
    assert mentions.count("7") == 1 and mentions.count("8") == (3 if winner else 2)
    assert "[CQ:at" not in result.extract_plain_text()
    assert "新成就" in result.extract_plain_text()
    assert any(s.type == "reply" for s in result) == bool(winner)


@pytest.mark.asyncio
async def test_english_is_fully_translated_before_use_and_cached(monkeypatch, tmp_path):
    calls = []

    async def request(*args):
        calls.append(args)
        return {"title": "門", "surface": "他打開門。", "bottom": "他是鎖匠。", "hints": ["想想他的職業。"]}

    monkeypatch.setattr(ai_host, "request_json", request)
    original = puzzle(language="en", title="Door", surface="He opens a door.",
                      bottom="He is a locksmith.", hints=("Think about his job.",))
    first = await ai_host.prepare_chinese(original, tmp_path)
    second = await ai_host.prepare_chinese(original, tmp_path)
    assert first == second
    assert first.language == "zh" and first.bottom == "他是锁匠。"
    assert first.title == "门" and first.surface == "他打开门。" and first.hints == ("想想他的职业。",)
    assert first.sources == original.sources
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_untranslated_english_never_becomes_playable(monkeypatch, tmp_path):
    async def request(*_args):
        return {"title": "题目", "surface": "中文汤面", "bottom": "Still in English", "hints": []}

    monkeypatch.setattr(ai_host, "request_json", request)
    with pytest.raises(ValueError, match="翻译不完整"):
        await ai_host.prepare_chinese(puzzle(language="en", hints=()), tmp_path)
    assert not list(tmp_path.glob("*.json"))


@pytest.mark.asyncio
async def test_changed_hint_invalidates_translation_cache(monkeypatch, tmp_path):
    calls = []

    async def request(_instruction, payload):
        calls.append(payload)
        return {"title": "门", "surface": "他打开门。", "bottom": "他是锁匠。", "hints": ["新提示"]}

    monkeypatch.setattr(ai_host, "request_json", request)
    original = puzzle(language="en", hints=("First hint",))
    await ai_host.prepare_chinese(original, tmp_path)
    changed = puzzle(language="en", hints=("Different hint",))
    await ai_host.prepare_chinese(changed, tmp_path)
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_invalid_model_verdict_is_rejected(monkeypatch):
    async def request(*_args):
        return {"answer": "是，因为完整汤底", "solved": "false"}

    monkeypatch.setattr(ai_host, "request_json", request)
    with pytest.raises(ValueError, match="格式无效"):
        await ai_host.answer_question(puzzle(), [], "是这样吗？")


@pytest.mark.asyncio
async def test_hints_also_receive_whole_puzzle_after_history_truncation(monkeypatch):
    captured = []

    async def request(_instruction, payload):
        captured.append(payload)
        return {"hint": "先想想时间"}

    monkeypatch.setattr(ai_host, "request_json", request)
    records = [{"question": "长问题" * 300, "answer": "不是"} for _ in range(100)]
    await ai_host.generate_hint(puzzle(), records)
    assert captured[0]["puzzle"] == asdict(puzzle())
    assert len(captured[0]["history"]) < 100


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["是", "不是", "不重要", "是也不是"])
async def test_everyone_can_ask_and_only_four_answers_are_sent(solo_module, monkeypatch, answer):
    game, sent = game_with_output(solo_module)

    async def reply(*_args):
        return {"answer": answer, "solved": False}

    monkeypatch.setattr(ai_host, "answer_question", reply)
    await game.handle_message(event("是他吗？", user=8))
    assert len(game.records) == 1 and game.records[0]["answer"] == answer
    assert game.puzzle.bottom not in "".join(sent)
    assert answer in sent[-1] and '剩余199次' in sent[-1]


@pytest.mark.asyncio
async def test_others_can_hint_but_only_owner_can_end(solo_module, monkeypatch):
    from src.support.authorization import respond
    from unittest.mock import AsyncMock
    monkeypatch.setattr("src.support.authorization._seen", {})
    group = SimpleNamespace(send_msg=AsyncMock())
    monkeypatch.setattr("src.services.registry.service_manager.get_group", lambda *args, **kwargs: group)
    game, sent = game_with_output(solo_module)
    await game.handle_message(event("/提示", user=8))
    assert game.records == [{"hint": "先想想时间"}]
    await game.handle_message(event("结束吧", user=8))
    assert game.game_is_running
    assert game.puzzle.bottom not in "".join(sent)
    await game.handle_message(event("结束吧"))
    assert game.game_is_running
    reply = event("确认")
    reply.message_id = 730
    assert await respond(reply)
    assert not game.game_is_running
    assert game.puzzle.bottom in sent[-1] and game.puzzle.surface not in sent[-1]
    count = len(sent)
    await game.handle_message(event("结束吧"))
    assert len(sent) == count


@pytest.mark.asyncio
async def test_natural_reveal_request_uses_saved_bottom_and_owner_permission(solo_module, monkeypatch):
    from operation_helpers import prepare_end
    approve = prepare_end(monkeypatch)
    game, sent = game_with_output(solo_module)
    text = '雪豹，我猜不出来，你公布汤底'
    await game.handle_message(event(text, user=8))
    assert game.game_is_running and '只有本局发起者' in sent[-1]
    await game.handle_message(event(text))
    assert game.game_is_running
    await approve()
    assert not game.game_is_running and game.puzzle.bottom in sent[-1]


def test_restart_snapshot_keeps_puzzle_records_and_wall_clock_deadline(solo_module):
    game, _ = game_with_output(solo_module)
    game.records = [{'question': '是朋友吗', 'answer': '是'}, {'hint': '看钥匙'}]
    game.hint_index = 1
    game.save_state()
    restored = solo_module.SoloTurtleSoupGame.restore(game.state_path)
    assert restored.puzzle == game.puzzle and restored.records == game.records
    assert restored.hint_index == 1
    assert restored.last_player_activity == game.last_player_activity
    assert restored.public_state()['status'] == 'running'
    assert game.puzzle.bottom not in json.dumps(restored.public_state(), ensure_ascii=False)


@pytest.mark.asyncio
async def test_bot_reconnect_recovers_once_and_isolates_other_bots(solo_module, monkeypatch):
    from src.services.registry import service_manager
    game, _ = game_with_output(solo_module)
    game.save_state()
    other = solo_module.SoloTurtleSoupGame(456, 8, '100')
    other.puzzle = puzzle()
    other.save_state()
    manager = solo_module.TurtleSoupGameManager()
    monkeypatch.setattr(manager, 'active_games', {})
    calls, release = [], asyncio.Event()
    async def start(restored):
        calls.append(restored)
        await release.wait()
    async def service(*args, **kwargs):
        return SimpleNamespace(enabled=True)
    monkeypatch.setattr(solo_module.SoloTurtleSoupGame, 'start_game', start)
    monkeypatch.setattr(service_manager, 'get_service', service)
    await manager.restore_solo_games(SimpleNamespace(self_id='99'))
    await asyncio.sleep(0)
    await manager.restore_solo_games(SimpleNamespace(self_id='99'))
    assert list(manager.active_games) == [123] and len(calls) == 1
    assert calls[0].puzzle == game.puzzle
    release.set()
    await calls[0].task


@pytest.mark.asyncio
async def test_expired_restored_game_reveals_without_redraw_or_new_deadline(solo_module, monkeypatch):
    from src.support import ai
    game, sent = game_with_output(solo_module)
    game.last_player_activity = 100
    monkeypatch.setattr(solo_module.time, 'time', lambda: 701)
    monkeypatch.setattr(ai, 'get_llm_models_to_try', lambda: ['deepseek-flash'])
    monkeypatch.setattr(ai, 'has_llm_upstream_for_model', lambda _: True)
    async def redraw(*_args):
        pytest.fail('恢复游戏不得重新抽题或翻译')
    monkeypatch.setattr(ai_host, 'prepare_chinese', redraw)
    await game.start_game()
    assert len(sent) == 1 and '10分钟' in sent[0] and game.puzzle.bottom in sent[0]
    assert game.last_player_activity == 100
    assert solo_module.public_game_state(123, '99')['published_bottom'] == game.puzzle.bottom


@pytest.mark.asyncio
async def test_shutdown_cancellation_preserves_running_snapshot(solo_module, monkeypatch):
    from src.support import ai
    game, _ = game_with_output(solo_module)
    game.save_state()
    monkeypatch.setattr(ai, 'get_llm_models_to_try', lambda: ['deepseek-flash'])
    monkeypatch.setattr(ai, 'has_llm_upstream_for_model', lambda _: True)
    started = asyncio.Event()
    class Matcher:
        def append_handler(self, _handler): started.set()
        def destroy(self): pass
    monkeypatch.setattr(solo_module, 'on_message', lambda **kwargs: Matcher())
    task = asyncio.create_task(game.start_game())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    restored = solo_module.SoloTurtleSoupGame.restore(game.state_path)
    assert restored.game_is_running and not restored._revealed
    assert restored.last_player_activity == game.last_player_activity


def test_group_bot_and_private_message_isolation(solo_module):
    game, _ = game_with_output(solo_module)
    assert game.accepts(event("提问？？", user=8))
    assert not game.accepts(event("提问？？", group=456))
    assert not game.accepts(event("提问？？", self_id=100))
    assert not game.accepts(event("提问？？", user=99))
    assert not game.accepts(SimpleNamespace(group_id=123))
    assert not game.accepts(event("这是普通群聊"))


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['*提示', '/提示', '／提示'])
async def test_game_prefix_commands_bypass_semantic_model(solo_module, monkeypatch, text):
    game, sent = game_with_output(solo_module)
    async def forbidden(*_args):
        pytest.fail('显式游戏指令不应请求意图模型')
    monkeypatch.setattr(ai_host, 'classify_message', forbidden)
    await game.handle_message(event(text, user=8))
    assert sent == ['提示：先想想时间']


@pytest.mark.asyncio
async def test_existing_human_host_commands_cannot_interfere_with_other_groups(solo_module):
    human_game = solo_module.TurtleSoupGame(456, 8, "群友", 1, 10)
    rule = human_game.command_rule()
    bot = SimpleNamespace(self_id="99")
    assert not await rule(bot, event("/结束", group=123), {})
    assert await rule(bot, event("/结束", group=456), {})
    human_game.game_is_running = False
    assert not await rule(bot, event("/结束", group=456), {})


@pytest.mark.asyncio
async def test_end_during_inflight_model_discards_late_answer(solo_module, monkeypatch):
    game, sent = game_with_output(solo_module)
    started, release = asyncio.Event(), asyncio.Event()

    async def reply(*_args):
        started.set()
        await release.wait()
        return {"answer": "是", "solved": True}

    monkeypatch.setattr(ai_host, "answer_question", reply)
    task = asyncio.create_task(game.handle_message(event("是这样吗？", user=8)))
    await started.wait()
    from operation_helpers import prepare_end
    approve = prepare_end(monkeypatch)
    await game.handle_message(event("不玩了"))
    assert game.game_is_running
    await approve()
    release.set()
    await task
    assert len(sent) == 1 and "汤底" in sent[0]
    assert game.records == []


@pytest.mark.asyncio
async def test_solved_closes_and_reveals(solo_module, monkeypatch):
    game, sent = game_with_output(solo_module)

    async def reply(*_args):
        return {"answer": "是", "solved": True}

    monkeypatch.setattr(ai_host, "answer_question", reply)
    await game.handle_message(event("我还原了真相？", user=8))
    assert game.winner == 8 and not game.game_is_running
    assert "猜中了" in sent[-1] and game.puzzle.bottom in sent[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['低语声是风声吗？', '这还没恭喜吗？'])
async def test_cumulative_confirmed_clues_and_guess_check_reach_same_auto_finish(solo_module, monkeypatch, text):
    game, sent = game_with_output(solo_module)
    game.puzzle = puzzle(surface='墙角有低语却没人说话', bottom='外面的风通过墙缝形成低语声')
    game.records = [{'user_id': 7, 'question': '墙角有问题吗？', 'answer': '是'},
                    {'user_id': 8, 'question': '墙角是漏风吗？', 'answer': '是'}]
    original_records = list(game.records)
    async def classify(public, message, *, scope=None):
        assert public['end_conditions'] and message == text
        return 'question'
    async def request(instruction, payload):
        assert payload['history'] == original_records
        assert payload['question'] == text and payload['puzzle']['bottom'] == game.puzzle.bottom
        return {'answer': '是', 'solved': True}
    monkeypatch.setattr(ai_host, 'classify_message', classify)
    monkeypatch.setattr(ai_host, 'request_json', request)
    state = {}
    incoming = event(text, user=8)
    assert await game.route_message(incoming, state)
    await game.handle_message(incoming, state)
    assert not game.game_is_running and game.winner == 8
    assert len(sent) == 1 and '猜中了' in sent[-1] and game.puzzle.bottom in sent[-1]


@pytest.mark.asyncio
async def test_ai_host_request_scope_and_candidate_retry_share_stable_task(monkeypatch):
    import src.services._ai.model_requests as model_requests
    import src.support.ai as ai_support

    calls = []

    class Client:
        def with_options(self, **_kwargs):
            return self

        def close(self):
            calls.append(("close",))

    monkeypatch.setattr(ai_support, "get_llm_models_to_try", lambda: ["model-a", "model-b"])
    monkeypatch.setattr(
        ai_support,
        "get_llm_upstream_context",
        lambda _model: SimpleNamespace(client=Client()),
    )

    async def completion(_client, *, _flow="auxiliary", **kwargs):
        run = model_requests.current_model_run()
        calls.append((
            kwargs["model"],
            _flow,
            run.task_id,
            run.bot_id,
            run.group_id,
            run.user_id,
        ))
        if kwargs["model"] == "model-a":
            raise RuntimeError("retry next model")
        return SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(content='{"ok":true}')),
        ])

    monkeypatch.setattr(model_requests, "create_completion", completion)
    result = await ai_host.request_json(
        "只输出 JSON",
        {"value": 1},
        self_id=99,
        group_id=123,
        user_id=7,
        task_id="turtle_soup:stable",
    )
    attempts = [row for row in calls if row[0] != "close"]
    assert result == {"ok": True}
    assert attempts == [
        ("model-a", "game", "turtle_soup:stable", "99", "123", "7"),
        ("model-b", "game", "turtle_soup:stable", "99", "123", "7"),
    ]


@pytest.mark.asyncio
async def test_ai_host_budget_error_stops_candidate_fallback(monkeypatch):
    import src.services._ai.model_requests as model_requests
    import src.support.ai as ai_support

    calls = []

    class Client:
        def with_options(self, **_kwargs):
            return self

        def close(self):
            calls.append("close")

    monkeypatch.setattr(ai_support, "get_llm_models_to_try", lambda: ["model-a", "model-b"])
    monkeypatch.setattr(
        ai_support,
        "get_llm_upstream_context",
        lambda _model: SimpleNamespace(client=Client()),
    )

    async def blocked(*_args, **kwargs):
        calls.append(kwargs["model"])
        raise model_requests.ModelBudgetExceeded("预算不足")

    monkeypatch.setattr(model_requests, "create_completion", blocked)
    with pytest.raises(model_requests.ModelBudgetExceeded):
        await ai_host.request_json(
            "只输出 JSON",
            {},
            self_id=99,
            group_id=123,
            user_id=7,
            task_id="turtle_soup:blocked",
        )
    assert calls == ["model-a", "close"]


@pytest.mark.asyncio
async def test_turtle_direct_messages_pass_identity_and_event_task(solo_module, monkeypatch):
    game, _ = game_with_output(solo_module)
    game.puzzle = puzzle(hints=())
    captures = []

    async def classify(_public, _text, *, scope=None):
        captures.append(("classify", scope))
        return "hint"

    async def generate(_puzzle, _records, *, scope=None):
        captures.append(("hint", scope))
        return "看看时间"

    async def answer(_puzzle, _records, _question, *, scope=None):
        captures.append(("answer", scope))
        return {"answer": "是", "solved": False}

    monkeypatch.setattr(ai_host, "classify_message", classify)
    monkeypatch.setattr(ai_host, "generate_hint", generate)
    monkeypatch.setattr(ai_host, "answer_question", answer)
    hint_event = event("给点方向", user=8)
    hint_event.message_id = 501
    state = {}
    assert await game.route_message(hint_event, state)
    await game.handle_message(hint_event, state)
    question_event = event("是他吗？", user=9)
    question_event.message_id = 502
    await game.handle_question(question_event)
    by_kind = {kind: scope for kind, scope in captures}
    assert by_kind["classify"] == by_kind["hint"]
    assert by_kind["hint"]["self_id"] == "99"
    assert by_kind["hint"]["group_id"] == 123
    assert by_kind["hint"]["user_id"] == 8
    assert by_kind["hint"]["task_id"].startswith("turtle_soup:")
    assert by_kind["answer"]["self_id"] == "99"
    assert by_kind["answer"]["group_id"] == 123
    assert by_kind["answer"]["user_id"] == 9
    assert by_kind["answer"]["task_id"] != by_kind["hint"]["task_id"]


@pytest.mark.asyncio
async def test_failure_does_not_end_or_reveal(solo_module, monkeypatch):
    game, sent = game_with_output(solo_module)

    async def reply(*_args):
        raise ValueError(game.puzzle.bottom)

    monkeypatch.setattr(ai_host, "answer_question", reply)
    await game.handle_message(event("是这样吗？"))
    assert game.game_is_running and game.records == []
    assert game.puzzle.bottom not in "".join(sent)


@pytest.mark.asyncio
async def test_idle_warning_does_not_extend_ten_minute_deadline(solo_module, monkeypatch):
    from src.support import ai
    game, sent = game_with_output(solo_module)
    manager = solo_module.TurtleSoupGameManager()
    monkeypatch.setattr(manager, "active_games", {123: game})
    clock = [0]
    monkeypatch.setattr(solo_module.time, "time", lambda: clock[0])
    game.last_player_activity = clock[0]
    monkeypatch.setattr(solo_module, "load_puzzles", lambda: [puzzle()])
    monkeypatch.setattr(ai, "get_llm_models_to_try", lambda: ["deepseek-flash"])
    monkeypatch.setattr(ai, "has_llm_upstream_for_model", lambda _model: True)
    matchers = []

    class FakeMatcher:
        def __init__(self):
            self.destroyed = False

        def append_handler(self, handler):
            self.handler = handler

        def destroy(self):
            self.destroyed = True

    def create_matcher(**kwargs):
        matchers.append(FakeMatcher())
        return matchers[-1]

    class FakeEvent:
        async def wait(self):
            clock[0] += 60

        def set(self):
            pass

    game._ended = FakeEvent()
    monkeypatch.setattr(solo_module, "on_message", create_matcher)
    await game.start_game()
    assert any("1分钟内" in message for message in sent)
    assert any("10分钟" in message and game.puzzle.bottom in message for message in sent)
    assert matchers[0].destroyed and not manager.is_game_active(123)


@pytest.mark.asyncio
async def test_modes_share_group_reservation(solo_module, monkeypatch):
    manager = solo_module.TurtleSoupGameManager()
    monkeypatch.setattr(manager, "active_games", {})
    started, release = asyncio.Event(), asyncio.Event()

    async def start(game):
        started.set()
        await release.wait()

    monkeypatch.setattr(solo_module.SoloTurtleSoupGame, "start_game", start)
    assert manager.start_solo_game(123, 7, "99")
    game = manager.active_games[123]
    await started.wait()
    assert not manager.start_solo_game(123, 8, "99")
    assert not manager.start_game(123, 8, "群友", 1, 10)
    release.set()
    await game.task


@pytest.mark.asyncio
async def test_start_failure_releases_group_reservation(solo_module, monkeypatch):
    game, sent = game_with_output(solo_module)
    manager = solo_module.TurtleSoupGameManager()
    monkeypatch.setattr(manager, "active_games", {123: game})
    monkeypatch.setattr(solo_module, "load_puzzles", lambda: [])
    original_bottom = game.puzzle.bottom
    game.puzzle = None
    await game.start_game()
    assert not manager.is_game_active(123)
    assert not game.game_is_running
    assert original_bottom not in "".join(sent)


@pytest.mark.asyncio
async def test_direct_service_entry_and_legacy_menu_share_manager(solo_module, monkeypatch):
    from src.services.sp import TurtleSoupService, _TurtleSoupCommandHandler

    calls = []
    manager = solo_module.TurtleSoupGameManager()
    monkeypatch.setattr(manager, "start_solo_game", lambda *args, **kwargs: calls.append((args, kwargs)) or True)
    service = TurtleSoupService.__new__(TurtleSoupService)
    service._config = {"enabled": True}
    from unittest.mock import AsyncMock
    from src.support.authorization import respond
    monkeypatch.setattr("src.support.authorization._seen", {})
    service.group = SimpleNamespace(db=SimpleNamespace(get_balance=lambda **kwargs: 10), send_msg=AsyncMock())
    async def accept(mid):
        answer = event("确认")
        answer.message_id = mid
        assert await respond(answer)
    from src.services.registry import service_manager
    async def get_service(*args, **kwargs):
        return service
    monkeypatch.setattr(service_manager, 'get_service', get_service)
    monkeypatch.setattr(manager, 'active_games', {})
    await service.solo_turtle_soup(event("/海龟汤单人 你来主持"), SimpleNamespace())
    assert not calls
    await accept(102)
    second = event("/海龟汤 1人模式 你来主持")
    second.message_id = 103
    handler = _TurtleSoupCommandHandler(SimpleNamespace(), second, Message("1人模式"))
    await handler.execute()
    assert len(calls) == 1
    await accept(104)
    assert [args for args, kwargs in calls] == [(123, 7, 99), (123, 7, 99)]
    assert all(kwargs['mode'] == 'host' for args, kwargs in calls)
    assert handler.get_commands()[0][0] == "启动"


def test_unified_menu_keeps_existing_entry_without_duplicate_mode_layer(solo_module, monkeypatch):
    from src.services.sp import TurtleSoupService, _TurtleSoupCommandHandler
    from src.services.registry import service_manager

    monkeypatch.setattr(service_manager, "service_commands", {})
    service_manager._collect_service_commands(TurtleSoupService)
    service = TurtleSoupService.__new__(TurtleSoupService)
    service._config = {"enabled": True}
    from unittest.mock import AsyncMock
    from src.support.authorization import respond
    monkeypatch.setattr("src.support.authorization._seen", {})
    service.group = SimpleNamespace(db=SimpleNamespace(get_balance=lambda **kwargs: 10), send_msg=AsyncMock())
    async def accept(mid):
        answer = event("确认")
        answer.message_id = mid
        assert await respond(answer)
    service.group = SimpleNamespace(db=SimpleNamespace(get_service_state_entry=lambda *_args: None))
    entries = service._get_visible_service_menu_commands(event=event("/海龟汤"))
    assert {entry.handler_name for entry in entries} == {"turtle_soup_menu"}
    handler = _TurtleSoupCommandHandler(SimpleNamespace(), event("/海龟汤"), Message())
    assert [title for title, _ in handler.get_commands()] == ["启动", "1人模式"]


@pytest.mark.asyncio
async def test_natural_language_tool_can_start_without_command_matcher(solo_module, monkeypatch):
    from src.services.sp import TurtleSoupService
    from src.support.core import ServiceBridge, Services, tool_registry

    monkeypatch.setattr(tool_registry, "tools", {})
    service = TurtleSoupService.__new__(TurtleSoupService)
    service._config = {"enabled": True}
    from unittest.mock import AsyncMock
    from src.support.authorization import respond
    monkeypatch.setattr("src.support.authorization._seen", {})
    service.group = SimpleNamespace(db=SimpleNamespace(get_balance=lambda **kwargs: 10), send_msg=AsyncMock())
    async def accept(mid):
        answer = event("确认")
        answer.message_id = mid
        assert await respond(answer)
    calls = []
    manager = solo_module.TurtleSoupGameManager()
    monkeypatch.setattr(manager, 'active_games', {})
    monkeypatch.setattr(manager, "start_solo_game", lambda *args, **kwargs: calls.append((args, kwargs)) or True)

    async def get_service(*_args, **_kwargs):
        return service

    bridge = ServiceBridge()
    bridge.set_service_manager(SimpleNamespace(get_service=get_service))
    bridge._scan_service_class(TurtleSoupService, Services.TurtleSoup)
    bridge._scan_ai_tool_methods(TurtleSoupService, Services.TurtleSoup)
    names = [item['function']['name'] for item in tool_registry.get_openai_tools_schema()]
    assert "start_turtle_soup" in names
    assert "play_turtle_soup" in names
    result = await tool_registry.execute_tool("start_turtle_soup", {}, {
        "group_id": 123, "user_id": 7, "self_id": 99, "message_id": 1, "message": "雪豹你来主持海龟汤", "event": event("雪豹你来主持海龟汤"),
    })
    assert not result['success'] and not calls, result
    assert result['pending'] and result['terminal']
    await accept(105)
    assert calls[0][0] == (123, 7, 99) and calls[0][1]['mode'] == 'host'
    game, sent = game_with_output(solo_module)
    monkeypatch.setattr(manager, 'active_games', {123: game})
    result = await tool_registry.execute_tool('play_turtle_soup', {'action': 'end'}, {
        'group_id': 123, 'user_id': 8, 'self_id': 99, 'message': '公布汤底',
    })
    assert game.game_is_running and '只有本局发起者' in sent[-1]
    from operation_helpers import prepare_end
    approve = prepare_end(monkeypatch)
    end = event('公布汤底')
    end.message_id = 712
    result = await tool_registry.execute_tool('play_turtle_soup', {'action': 'end'}, {
        'group_id': 123, 'user_id': 7, 'self_id': 99, 'message': '公布汤底', 'event': end, 'message_id': 712,
    })
    assert game.game_is_running
    await approve()
    assert result['terminal'] and game.puzzle.bottom in sent[-1]


@pytest.mark.parametrize("text", ["不玩海龟汤", "我不想玩海龟汤", "海龟汤是什么", "他要玩海龟汤", "如果我说我要玩海龟汤呢"])
def test_discussion_or_refusal_is_not_a_start_request(text):
    from src.vendors.nonebot_plugin_sp.intents import is_start_request
    assert not is_start_request(text)

def test_quality_filter_preserves_originals_and_group_scope():
    from types import SimpleNamespace
    from src.vendors.nonebot_plugin_sp.question_bank import candidates, topic
    rows = normalize_records([
        {"surface": "教室的門開了。", "bottom": "老師回來了"},
        {"surface": "教室的门开了！", "bottom": "老师回来了"},
        {"surface": "警察来调查。", "bottom": "发现了吗"},
    ], "测试来源")
    assert len(rows) == 3 and topic(rows[0]) == "校园"
    assert len(candidates(rows, None, 1)) == 2
    quality = {rows[1].id: {"paused": True}}
    db = SimpleNamespace(get_service_state_entry=lambda service, scope, key:
                         quality if key == "1" and scope == "review" else {})
    assert candidates(rows, db, 1) == rows[2:]
    assert len(candidates(rows, db, 2)) == 2
    assert rows[0].surface.endswith("門開了。") and rows[0].sources == ("测试来源",)
