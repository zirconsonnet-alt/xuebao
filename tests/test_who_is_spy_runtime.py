import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from nonebot.adapters.onebot.v11 import Message, PrivateMessageEvent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services import who_is_spy


@pytest.fixture(autouse=True)
def reset_manager(monkeypatch):
    monkeypatch.setattr(who_is_spy, "_manager", who_is_spy.SpyGameManager())


def players(count):
    return {user_id: f"玩家{user_id}" for user_id in range(1, count + 1)}


def game(count=6):
    return who_is_spy.build_game(123, 99, 1, count, players(count))


@pytest.mark.parametrize("count,expected", [(4, 1), (6, 1), (7, 2), (10, 2)])
def test_spy_count_uses_two_tiers(count, expected):
    assert who_is_spy.spy_count_for(count) == expected


def test_built_game_has_no_blank_role_and_private_words_differ():
    current = game()
    assert set(current.roles.values()) == {"spy", "civilian"}
    assert current.civilian_word != current.spy_word
    assert len(current.spies_alive()) == 1
    assert all(user_id not in (None, 0) for user_id in current.roles)


def test_ai_substitutes_fill_only_missing_seats():
    current = who_is_spy.build_game(
        123,
        99,
        1,
        4,
        {1: "真人"},
        ai_count=3,
    )
    assert len(current.players) == 4
    assert current.ai_players == {-1, -2, -3}
    assert set(current.roles) == set(current.players)
    assert len(current.spies_alive()) == 1


def test_victory_requires_all_spies_out_or_spy_parity():
    current = game(6)
    spy = current.spies_alive()[0]
    current.alive.remove(spy)
    assert who_is_spy.role_victory(current) == "civilian"

    current = game(4)
    spy = current.spies_alive()[0]
    for user_id in list(current.alive):
        if user_id != spy and len(current.civilians_alive()) > 1:
            current.alive.remove(user_id)
    assert who_is_spy.role_victory(current) == "spy"


def test_private_vote_tie_eliminates_nobody(monkeypatch):
    current = game(4)
    who_is_spy.get_spy_manager().active[123] = current
    sent = []
    bot = SimpleNamespace(send_private_msg=AsyncMock())

    async def send(_game, message):
        sent.append(str(message))

    monkeypatch.setattr(who_is_spy, "send_group", send)
    monkeypatch.setattr(who_is_spy, "VOTE_SECONDS", 0.2)
    monkeypatch.setattr(who_is_spy, "set_group_vote_ban", AsyncMock())
    monkeypatch.setattr(who_is_spy.nonebot, "get_bot", lambda: bot)
    monkeypatch.setattr(who_is_spy.nonebot, "get_bots", lambda: {})
    a, b, c, d = list(current.players)

    async def run():
        task = asyncio.create_task(who_is_spy.vote_round(current))
        while not current.vote_accepting:
            await asyncio.sleep(0)
        await who_is_spy.handle_private_spy_vote(
            SimpleNamespace(
                self_id=99,
                user_id=a,
                get_plaintext=lambda: f"我投{current.seats[c]}",
            )
        )
        await who_is_spy.handle_private_spy_vote(
            SimpleNamespace(
                self_id=99,
                user_id=b,
                get_plaintext=lambda: f"我投{current.seats[d]}",
            )
        )
        await who_is_spy.handle_private_spy_vote(
            SimpleNamespace(self_id=99, user_id=c, get_plaintext=lambda: "弃权")
        )
        await who_is_spy.handle_private_spy_vote(
            SimpleNamespace(self_id=99, user_id=d, get_plaintext=lambda: "弃权")
        )
        await task

    before = set(current.alive)
    asyncio.run(run())
    assert current.alive == before
    assert any("平票" in message for message in sent)
    assert bot.send_private_msg.await_count == 8


def test_player_list_uses_fixed_circled_seats_and_musician_names():
    current = who_is_spy.build_game(
        123,
        99,
        1,
        4,
        {1: "真人甲", 2: "真人乙"},
        ai_count=2,
    )
    rendered = who_is_spy.player_list_message(current)

    assert "🐆-------玩家列表-------🥷" in rendered
    assert "①" in rendered and "④" in rendered
    assert "👤真人" in rendered
    assert "🤖" in rendered
    assert "AI候补" not in rendered
    assert all(
        name in rendered
        for user_id, name in current.players.items()
        if user_id in current.ai_players
    )


def test_pure_human_player_list_has_no_role_markers():
    current = game(4)
    rendered = who_is_spy.player_list_message(current)

    assert "👤" not in rendered
    assert "🤖" not in rendered
    assert f"①{current.player_name(list(current.players)[0])}" in rendered


def test_vote_submission_accepts_number_name_and_abstain():
    current = game(4)
    first, second, _third, _fourth = list(current.players)

    target, error, abstained = who_is_spy.parse_vote_submission(
        current,
        f"我投{current.seats[second]}",
    )
    assert (target, error, abstained) == (second, "", False)

    target, error, abstained = who_is_spy.parse_vote_submission(
        current,
        f"我投 {current.player_name(second)}",
    )
    assert (target, error, abstained) == (second, "", False)

    target, error, abstained = who_is_spy.parse_vote_submission(current, "弃权")
    assert (target, error, abstained) == (None, "", True)

    current.alive.remove(first)
    target, error, _ = who_is_spy.parse_vote_submission(
        current,
        f"我投{current.seats[first]}",
    )
    assert target is None
    assert "已出局" in error


def test_ai_speech_uses_private_word_and_current_public_speeches(monkeypatch):
    current = who_is_spy.build_game(123, 99, 1, 4, {1: "真人"}, ai_count=3)
    speaker = next(iter(current.ai_players))
    current.public_speeches.append({
        'round': 1,
        'user_id': 1,
        'speech': '它通常是甜的',
    })
    captured = []

    async def complete(_group_id, messages):
        captured.append(messages)
        return json.dumps({'speech': '它常被切成小块'}, ensure_ascii=False)

    monkeypatch.setattr(who_is_spy, "_complete_spy_ai", complete)
    speech = asyncio.run(who_is_spy.decide_ai_speech(current, speaker))

    assert speech == "它常被切成小块"
    payload = json.loads(captured[0][1]['content'])
    assert payload['you']['word'] == current.word_for(speaker)
    assert payload['you']['role'] in {'卧底', '平民'}
    assert payload['speeches'][0]['text'] == '它通常是甜的'
    assert '不能直接说出私密词' in captured[0][0]['content']
    assert who_is_spy.AI_PLAYER_PERSONAS[current.player_name(speaker)] in captured[0][0]['content']
    assert '人设只影响措辞和表达重点' in captured[0][0]['content']


def test_every_ai_musician_has_a_distinct_speech_persona():
    assert set(who_is_spy.AI_PLAYER_NAMES) == set(who_is_spy.AI_PLAYER_PERSONAS)
    assert len(set(who_is_spy.AI_PLAYER_PERSONAS.values())) == len(
        who_is_spy.AI_PLAYER_PERSONAS
    )


def test_ai_vote_uses_discussion_history_and_rejects_self(monkeypatch):
    current = who_is_spy.build_game(123, 99, 1, 4, {1: "真人"}, ai_count=3)
    speaker = next(iter(current.ai_players))
    target = next(user_id for user_id in current.alive if user_id != speaker)
    current.public_speeches.append({
        'round': 1,
        'user_id': target,
        'speech': '我对甜味的描述比较模糊',
    })
    responses = [
        json.dumps({'target_seat': current.seats[speaker], 'abstain': False}),
        json.dumps({'target_seat': current.seats[target], 'abstain': False}),
    ]
    captured = []

    async def complete(_group_id, messages):
        captured.append(messages)
        return responses.pop(0)

    monkeypatch.setattr(who_is_spy, "_complete_spy_ai", complete)
    selected = asyncio.run(who_is_spy.decide_ai_vote(current, speaker))

    assert selected == target
    assert len(captured) == 2
    first_payload = json.loads(captured[0][1]['content'])
    retry_payload = json.loads(captured[1][1]['content'])
    assert first_payload['speeches'][0]['text'] == '我对甜味的描述比较模糊'
    assert '不能投自己' in retry_payload['failure_reason']
    assert retry_payload['candidates']


def test_ai_vote_failure_is_unvoted_not_random(monkeypatch):
    current = who_is_spy.build_game(123, 99, 1, 4, {1: "真人"}, ai_count=3)
    speaker = next(iter(current.ai_players))
    complete = AsyncMock(return_value='not-json')
    monkeypatch.setattr(who_is_spy, "_complete_spy_ai", complete)

    selected = asyncio.run(who_is_spy.decide_ai_vote(current, speaker))

    assert selected is who_is_spy._AI_FAILED
    assert complete.await_count == who_is_spy.AI_DECISION_ATTEMPTS


def test_vote_round_uses_group_ban_and_sends_one_group_tally(monkeypatch):
    current = who_is_spy.build_game(123, 99, 1, 4, {1: "真人"}, ai_count=3)
    sent = []
    ban_states = []

    async def send(_game, message):
        sent.append(str(message))

    async def set_ban(_game, enabled):
        ban_states.append(enabled)

    async def ai_vote(_game, user_id):
        target = next(item for item in _game.alive if item != user_id)
        return target

    monkeypatch.setattr(who_is_spy, "send_group", send)
    monkeypatch.setattr(who_is_spy, "send_private", AsyncMock())
    monkeypatch.setattr(who_is_spy, "set_group_vote_ban", set_ban)
    monkeypatch.setattr(who_is_spy, "decide_ai_vote", ai_vote)
    monkeypatch.setattr(who_is_spy, "VOTE_SECONDS", 0.2)

    async def run():
        task = asyncio.create_task(who_is_spy.vote_round(current))
        while not current.vote_accepting:
            await asyncio.sleep(0)
        current.vote_choices[1] = next(iter(current.ai_players))
        current.vote_wakeup.set()
        await task

    asyncio.run(run())

    vote_messages = [message for message in sent if "今日投票票型" in message]
    assert len(vote_messages) == 1
    assert "👥 投票人：" in vote_messages[0]
    assert "0票" not in vote_messages[0]
    assert not any("🗳️ " in message and "投了" in message for message in sent)
    assert ban_states == [True, False]


def test_ai_decision_failure_is_reported_as_unvoted(monkeypatch):
    current = who_is_spy.build_game(123, 99, 1, 4, {1: "真人"}, ai_count=3)
    sent = []
    ai_players = list(current.ai_players)
    failed_ai = ai_players[0]

    async def send(_game, message):
        sent.append(str(message))

    async def ai_vote(_game, user_id):
        if user_id == failed_ai:
            return who_is_spy._AI_FAILED
        return 1

    monkeypatch.setattr(who_is_spy, "send_group", send)
    monkeypatch.setattr(who_is_spy, "send_private", AsyncMock())
    monkeypatch.setattr(who_is_spy, "set_group_vote_ban", AsyncMock())
    monkeypatch.setattr(who_is_spy, "decide_ai_vote", ai_vote)
    monkeypatch.setattr(who_is_spy, "VOTE_SECONDS", 0.2)

    async def run():
        task = asyncio.create_task(who_is_spy.vote_round(current))
        while not current.vote_accepting:
            await asyncio.sleep(0)
        current.vote_choices[1] = ai_players[1]
        current.vote_wakeup.set()
        await task

    asyncio.run(run())

    tally = next(message for message in sent if "今日投票票型" in message)
    assert "⏳【未投票】" in tally
    assert current.display_name(failed_ai) in tally


def test_private_vote_listener_only_matches_active_voters(monkeypatch):
    current = game(4)
    who_is_spy.get_spy_manager().active[123] = current
    voter = next(iter(current.players))

    def event(user_id, text):
        return PrivateMessageEvent(
            time=0,
            self_id=99,
            post_type='message',
            message_type='private',
            sub_type='friend',
            user_id=user_id,
            message_id=1,
            message=Message(text),
            raw_message=text,
            font=0,
            sender={'user_id': user_id, 'nickname': '玩家'},
        )

    assert not who_is_spy._is_spy_private_vote_event(event(voter, "我投2"))
    current.vote_accepting = True
    assert who_is_spy._is_spy_private_vote_event(event(voter, "我投2"))
    assert not who_is_spy._is_spy_private_vote_event(event(-1, "我投2"))
    assert not who_is_spy._is_spy_private_vote_event(event(voter, "今天天气不错"))


def test_group_vote_during_private_vote_stage_is_rejected():
    current = game(4)
    current.phase = "vote"
    current.vote_accepting = True
    who_is_spy.get_spy_manager().active[123] = current
    current_service = object.__new__(who_is_spy.WhoIsSpyService)
    current_service.group = SimpleNamespace(send_msg=AsyncMock())
    event = SimpleNamespace(
        group_id=123,
        user_id=next(iter(current.players)),
        get_plaintext=lambda: "我投2",
    )

    asyncio.run(current_service.handle_spy_message(event, None))

    current_service.group.send_msg.assert_awaited_once()
    assert "投票请私聊" in current_service.group.send_msg.await_args.args[0]
    assert current.inbox.empty()


def test_winning_side_receives_reward_even_if_eliminated(monkeypatch):
    current = game(4)
    spy = current.spies_alive()[0]
    current.alive.remove(spy)
    sent = []

    async def send(message):
        sent.append(str(message))

    group = SimpleNamespace(send_msg=send)
    monkeypatch.setattr(
        "src.support.group.group_context_factory.get_group",
        lambda *args, **kwargs: group,
    )
    award = Mock(return_value={"awarded": 2})
    monkeypatch.setattr(who_is_spy, "award_game_win", award)
    asyncio.run(who_is_spy.finish_with_winner(current, "civilian"))
    assert any("平民阵营获胜" in message for message in sent)
    assert award.call_count == 3
    assert spy not in {call.kwargs["user_id"] for call in award.call_args_list}
    assert all(call.kwargs["game"] == "who_is_spy" for call in award.call_args_list)


def test_manager_allows_only_one_lobby_or_game_per_group():
    manager = who_is_spy.get_spy_manager()
    assert manager.create_lobby(123, 1, 6)
    assert manager.create_lobby(123, 2, 6) is None


@pytest.mark.parametrize('text,count,ai', [
    ('8 AI', 8, True),
    ('8 人 关闭', 8, False),
    ('AI 6', 6, True),
])
def test_parse_spy_start_params_supports_full_commands(text, count, ai):
    assert who_is_spy.parse_spy_start_params(text) == (count, ai, '')


def test_full_spy_start_params_create_lobby_without_prompts(monkeypatch):
    async def unexpected_prompt(*args, **kwargs):
        pytest.fail('完整参数不应继续询问')

    monkeypatch.setattr(who_is_spy, 'wait_for_scoped', unexpected_prompt)
    current = object.__new__(who_is_spy.WhoIsSpyService)
    current._config = {'enabled': True}
    current.group = SimpleNamespace(send_msg=AsyncMock())
    event = SimpleNamespace(group_id=123, user_id=1)

    asyncio.run(current.start_who_is_spy(event, Message('7 AI')))

    lobby = who_is_spy.get_spy_manager().lobby_for(123)
    assert lobby.target_count == 7
    assert lobby.ai_enabled is True
    assert current.group.send_msg.await_count == 1


def test_spy_command_metadata_forwards_full_arguments():
    meta = who_is_spy.WhoIsSpyService.start_who_is_spy.__service_action__
    assert meta['need_arg'] is True


def test_missing_spy_params_only_prompt_for_missing_values(monkeypatch):
    responses = AsyncMock(side_effect=['6', '1'])
    monkeypatch.setattr(who_is_spy, 'wait_for_scoped', responses)
    current = object.__new__(who_is_spy.WhoIsSpyService)
    current._config = {'enabled': True}
    current.group = SimpleNamespace(send_msg=AsyncMock())
    event = SimpleNamespace(group_id=123, user_id=1)

    asyncio.run(current.start_who_is_spy(event, Message('')))

    lobby = who_is_spy.get_spy_manager().lobby_for(123)
    assert lobby.target_count == 6
    assert lobby.ai_enabled is True
    assert responses.await_count == 2


def test_count_only_prompts_only_for_ai_setting(monkeypatch):
    response = AsyncMock(return_value='1')
    monkeypatch.setattr(who_is_spy, 'wait_for_scoped', response)
    current = object.__new__(who_is_spy.WhoIsSpyService)
    current._config = {'enabled': True}
    current.group = SimpleNamespace(send_msg=AsyncMock())
    event = SimpleNamespace(group_id=123, user_id=1)

    asyncio.run(current.start_who_is_spy(event, Message('5')))

    lobby = who_is_spy.get_spy_manager().lobby_for(123)
    assert lobby.target_count == 5
    assert lobby.ai_enabled is True
    response.assert_awaited_once()


def test_bare_join_and_start_commands_are_routed(monkeypatch):
    current = object.__new__(who_is_spy.WhoIsSpyService)
    dispatch = AsyncMock()
    monkeypatch.setattr("src.services.registry.run_service", dispatch)

    async def run():
        await current.handle_bare_spy_command(
            SimpleNamespace(
                group_id=123,
                get_plaintext=lambda: "报名卧底",
            )
        )
        await current.handle_bare_spy_command(
            SimpleNamespace(
                group_id=123,
                get_plaintext=lambda: "开始卧底",
            )
        )

    asyncio.run(run())
    assert [call.kwargs["action"] for call in dispatch.await_args_list] == ["join_spy", "begin_spy"]


def test_start_distributes_private_words_and_dispatches_game(monkeypatch):
    manager = who_is_spy.get_spy_manager()
    lobby = manager.create_lobby(123, 1, 4)
    lobby.players.update(players(4))
    private_messages = []
    bot = SimpleNamespace(
        send_private_msg=AsyncMock(
            side_effect=lambda **kwargs: private_messages.append(kwargs)
        )
    )
    monkeypatch.setattr(who_is_spy.nonebot, "get_bot", lambda: bot)
    monkeypatch.setattr(who_is_spy, "send_group", AsyncMock())
    current = object.__new__(who_is_spy.WhoIsSpyService)
    current._config = {"enabled": True}
    current.group = SimpleNamespace(send_msg=AsyncMock())
    event = SimpleNamespace(
        group_id=123,
        self_id=99,
        user_id=1,
        sender=SimpleNamespace(card="", nickname="玩家1"),
    )
    async def run():
        await current.begin_spy(event)
        game = manager.game_for(123)
        assert game is not None
        if game.task:
            game.task.cancel()
        return game

    game = asyncio.run(run())
    assert game is not None
    assert len(private_messages) == 4
    assert all("你的词是" in item["message"] for item in private_messages)
    sent_messages = [
        str(call.args[0])
        for call in current.group.send_msg.await_args_list
    ]
    assert any(message.startswith("🐆-------玩家列表-------🥷") for message in sent_messages)
    assert all(
        "🐆-------玩家列表-------🥷" not in item
        for item in sent_messages
        if "谁是卧底开始" in item
    )


def test_ai_substitutes_charge_two_points_each_on_start(monkeypatch):
    monkeypatch.setattr("src.support.authorization.payment", AsyncMock(return_value=True))
    manager = who_is_spy.get_spy_manager()
    lobby = manager.create_lobby(123, 1, 4, ai_enabled=True)
    lobby.players[1] = "玩家1"
    charge = {}

    class FakeDB:
        @staticmethod
        def apply_points_cost(**kwargs):
            charge.update(kwargs)
            return True, 94, False

        @staticmethod
        def refund_points_cost(**kwargs):
            raise AssertionError("正常开局不应退款")

    bot = SimpleNamespace(send_private_msg=AsyncMock())
    monkeypatch.setattr(who_is_spy.nonebot, "get_bot", lambda: bot)
    monkeypatch.setattr(who_is_spy, "send_group", AsyncMock())
    current = object.__new__(who_is_spy.WhoIsSpyService)
    current._config = {"enabled": True}
    current.group = SimpleNamespace(send_msg=AsyncMock(), db=FakeDB())
    event = SimpleNamespace(group_id=123, self_id=99, user_id=1)

    async def run():
        await current.begin_spy(event)
        game = manager.game_for(123)
        if game and game.task:
            game.task.cancel()
        return game

    game = asyncio.run(run())
    assert game is not None
    assert len(game.ai_players) == 3
    assert charge["cost_points"] == 6
    bot.send_private_msg.assert_awaited_once()


def test_ai_players_do_not_receive_win_rewards(monkeypatch):
    current = who_is_spy.build_game(123, 99, 1, 4, {1: "真人"}, ai_count=3)
    current.roles = {1: "civilian", -1: "spy", -2: "spy", -3: "spy"}
    current.alive = {1}
    award = Mock(return_value={"awarded": 2})
    monkeypatch.setattr(who_is_spy, "award_game_win", award)
    monkeypatch.setattr(who_is_spy, "send_group", AsyncMock())
    asyncio.run(who_is_spy.finish_with_winner(current, "civilian"))
    award.assert_called_once()
    assert award.call_args.kwargs["user_id"] == 1

@pytest.mark.asyncio
@pytest.mark.parametrize("votes", [[None, None], [None, 2, None, None]])
async def test_two_complete_rounds_draw_without_reward(monkeypatch, votes):
    current = game()
    current.status = "running"
    current.started_event.set()

    async def vote(room):
        room.vote_history.append({"target": votes[len(room.vote_history)]})

    send = AsyncMock()
    winner = AsyncMock()
    monkeypatch.setattr(who_is_spy, "role_victory", lambda room: None)
    monkeypatch.setattr(who_is_spy, "speech_round", AsyncMock())
    monkeypatch.setattr(who_is_spy, "set_group_vote_ban", AsyncMock())
    monkeypatch.setattr(who_is_spy, "vote_round", vote)
    monkeypatch.setattr(who_is_spy, "send_group", send)
    monkeypatch.setattr(who_is_spy, "finish_with_winner", winner)
    await who_is_spy.game_run(current)
    assert len(current.vote_history) == len(votes)
    assert "平局" in send.await_args.args[1]
    winner.assert_not_called()
