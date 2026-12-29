import asyncio
from datetime import datetime
import inspect
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment, PrivateMessageEvent

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    nonebot.get_driver()
except ValueError:
    nonebot.init()

from src.services import menu_navigation, operations, private_votes, registry, who_is_spy
from src.services._vision import image_jobs as jobs
from src.services._vision.runtime_stats import ModelRuntimeStats, image_variant
from src.services._vision.tools import VisionToolMixin
from src.services._wordle.chinese import ChineseGame, chinese_hint
from src.services._wordle.store import WordleGameStore
from src.services.sign_in import SignInService, SignInUseCase
from src.services.title import TitleService
from src.services.wordle import CHINESE_MODE, WordleService
from src.support import achievements, authorization, waiter_session
from src.support import group as support_group
from src.support.db import GroupDatabase
from src.vendors.nonebot_plugin_math_game import math_game as math_vendor
from src.vendors.nonebot_plugin_werewolf import transmitter as transmitter_module


def source_event(
    text,
    *,
    user_id=7,
    message_id=10,
    role="admin",
    group_id=123,
    self_id=99,
):
    return SimpleNamespace(
        self_id=self_id,
        group_id=group_id,
        user_id=user_id,
        message_id=message_id,
        reply=None,
        sender=SimpleNamespace(role=role),
        get_message=lambda: Message(text),
        get_plaintext=lambda: str(text),
    )


def private_event(text, *, user_id=7, message_id=1):
    return PrivateMessageEvent(
        time=0,
        self_id=99,
        post_type="message",
        message_type="private",
        sub_type="friend",
        user_id=user_id,
        message_id=message_id,
        message=Message(text),
        raw_message=text,
        font=0,
        sender={"user_id": user_id, "nickname": "群友"},
    )


@pytest.mark.parametrize("blocked_stage", ["file_list", "file_url", "card_send"])
def test_f22_stage_timeouts_continue_text_and_never_retry_in_background(
    monkeypatch,
    blocked_stage,
):
    cancel_events = []
    calls = []
    delivered = []

    async def hang(label):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancel_events.append(label)
            raise

    async def get_group_root_files(**_kwargs):
        calls.append("file_list")
        if blocked_stage == "file_list":
            await hang("file_list")
        return {
            "files": [
                {"file_name": "morning.wav", "file_id": "music-id"},
                {"file_name": "background.webp", "file_id": "image-id"},
            ]
        }

    async def get_group_file_url(**_kwargs):
        file_id = _kwargs["file_id"]
        calls.append(f"url:{file_id}")
        if blocked_stage == "file_url" and file_id == "music-id":
            await hang("url:music-id")
        return {"url": f"https://example.test/{file_id}"}

    bot = SimpleNamespace(
        get_group_root_files=AsyncMock(side_effect=get_group_root_files),
        get_group_file_url=AsyncMock(side_effect=get_group_file_url),
    )
    monkeypatch.setattr(transmitter_module.nonebot, "get_bot", lambda: bot)
    monkeypatch.setattr(transmitter_module.Transmitter, "FILE_LIST_TIMEOUT", 0.02)
    monkeypatch.setattr(transmitter_module.Transmitter, "FILE_URL_TIMEOUT", 0.02)
    monkeypatch.setattr(transmitter_module.Transmitter, "CARD_SEND_TIMEOUT", 0.02)

    transmitter = transmitter_module.Transmitter(123)

    async def send(message):
        if getattr(message, "type", None) == "music":
            calls.append("send:music")
            if blocked_stage == "card_send":
                await hang("send:music")
            return {"message_id": 1}
        calls.append("send:text")
        delivered.append(str(message))
        return {"message_id": 2}

    transmitter.send = send

    async def run():
        await asyncio.wait_for(
            transmitter.play_music("第1天", "morning.wav"),
            timeout=0.5,
        )
        assert not delivered
        before = list(calls)
        await transmitter.send("继续文字流程")
        assert delivered == ["继续文字流程"]
        await asyncio.sleep(0.04)
        assert calls[len(before):] == ["send:text"]
        return before

    before_text = asyncio.run(run())
    assert any(item.startswith("file_list") for item in before_text)
    if blocked_stage == "file_url":
        assert "url:music-id" in cancel_events
        assert before_text.count("url:music-id") == 1
    if blocked_stage == "card_send":
        assert "send:music" in cancel_events
        assert before_text.count("send:music") == 1


def test_f22_url_lookup_is_parallel_and_expired_links_refresh_once(monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(
        transmitter_module,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[0],
            perf_counter=time.perf_counter,
            time=time.time,
        ),
    )

    url_calls = []
    entered = set()
    both_started = asyncio.Event()
    release = asyncio.Event()

    async def get_group_file_url(**kwargs):
        file_id = kwargs["file_id"]
        url_calls.append(file_id)
        if len(url_calls) <= 2:
            entered.add(file_id)
            if len(entered) == 2:
                both_started.set()
            await release.wait()
        return {"url": f"https://example.test/{file_id}/{len(url_calls)}"}

    bot = SimpleNamespace(
        get_group_root_files=AsyncMock(return_value={
            "files": [
                {"file_name": "morning.wav", "file_id": "music-id"},
                {"file_name": "background.webp", "file_id": "image-id"},
            ]
        }),
        get_group_file_url=AsyncMock(side_effect=get_group_file_url),
    )
    monkeypatch.setattr(transmitter_module.nonebot, "get_bot", lambda: bot)
    transmitter = transmitter_module.Transmitter(123)
    transmitter.send = AsyncMock()

    async def run():
        task = asyncio.create_task(
            transmitter.play_music("第1天", "morning.wav")
        )
        await asyncio.wait_for(both_started.wait(), timeout=0.5)
        assert entered == {"music-id", "image-id"}
        release.set()
        await task
        first = transmitter.send.await_args.args[0]

        clock[0] += 1
        await transmitter.play_music("第2天", "morning.wav")
        second = transmitter.send.await_args.args[0]
        assert second.data["audio"] == first.data["audio"]
        assert second.data["image"] == first.data["image"]
        assert len(url_calls) == 2

        clock[0] += 61
        await transmitter.play_music("第3天", "morning.wav")
        refreshed = transmitter.send.await_args.args[0]
        assert refreshed.data["audio"] != first.data["audio"]
        assert refreshed.data["image"] != first.data["image"]
        assert len(url_calls) == 4

        clock[0] += 1
        await transmitter.play_music("第4天", "morning.wav")
        assert len(url_calls) == 4

    asyncio.run(run())
    bot.get_group_root_files.assert_awaited_once()


def test_f29_progress_reads_real_job_facts_without_mutating_state(
    tmp_path,
    monkeypatch,
):
    now = 1_800_000_000.0
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    stats = ModelRuntimeStats(tmp_path / "runtime-stats.sqlite3")
    variant = image_variant(size=(1024, 1024), count=1)
    try:
        db.insert_ledger(
            user_id=7,
            currency="points",
            delta=10,
            reason="seed",
            idempotency_key="seed",
        )
        job_data = {
            "job_id": "progress-job",
            "status": "running",
            "provider_status": "RUNNING",
            "provider_model": "demo-model",
            "variant": variant,
            "started_at": now - 75,
            "deadline": now + 1200,
            "user_id": 7,
            "message_id": 42,
            "prompt": "雨后的走廊",
        }
        db.upsert_service_state_entry(
            "vision",
            "image_jobs",
            "progress-job",
            job_data,
        )
        group = SimpleNamespace(group_id=123, self_id=99, db=db)
        monkeypatch.setattr(
            support_group.GroupManager,
            "get_group",
            lambda group_id, self_id=None: group,
        )
        monkeypatch.setattr(
            jobs,
            "time",
            SimpleNamespace(time=lambda: now),
        )

        def runtime_estimate(model, task_type, **kwargs):
            kwargs["stats"] = stats
            return _REAL_ESTIMATE_CALL(model, task_type, **kwargs)

        from src.services._vision.runtime_stats import estimate_call as _REAL_ESTIMATE_CALL

        monkeypatch.setattr(jobs, "estimate_call", runtime_estimate)
        service = VisionToolMixin()
        service.group = group

        async def query():
            return await service.get_image_generation_progress_core(
                user_id=7,
                group_id=123,
                message_id=42,
                self_id=99,
            )

        before = db.get_service_state_entry(
            "vision",
            "image_jobs",
            "progress-job",
        )
        insufficient = asyncio.run(query())
        assert db.get_service_state_entry(
            "vision",
            "image_jobs",
            "progress-job",
        ) == before
        data = insufficient["data"]
        assert insufficient["success"] and insufficient["message"] == ""
        assert data["job_id"] == "progress-job"
        assert data["status"] == "running"
        assert data["provider_status"] == "RUNNING"
        assert data["elapsed_seconds"] == 75.0
        assert data["estimate_status"] == "insufficient_samples"
        assert data["samples"] == 0
        assert data["expected_total_seconds"] is None
        assert data["remaining_estimate"] is None
        assert "样本不足" in data["estimate_note"]
        assert "percent" not in data and "progress" not in data
        assert db.get_balance(user_id=7, currency="points") == 10

        stats.record(
            "demo-model",
            "image_generation",
            60,
            outcome="success",
            variant=variant,
        )
        stats.record(
            "demo-model",
            "image_generation",
            60,
            outcome="success",
            variant=variant,
        )
        db.upsert_service_state_entry(
            "vision",
            "image_jobs",
            "progress-job",
            {**job_data, "started_at": now - 30},
        )
        before_limited = db.get_service_state_entry(
            "vision",
            "image_jobs",
            "progress-job",
        )
        limited = asyncio.run(query())
        assert db.get_service_state_entry(
            "vision",
            "image_jobs",
            "progress-job",
        ) == before_limited
        limited_data = limited["data"]
        assert limited_data["samples"] == 2
        assert limited_data["estimate_status"] == "limited_samples"
        assert limited_data["estimate_reliable"] is False
        assert limited_data["remaining_unknown"] is False
        assert set(limited_data["remaining_estimate"]) == {"low", "high"}
        assert "仅供参考" in limited_data["estimate_note"]

        db.upsert_service_state_entry(
            "vision",
            "image_jobs",
            "progress-job",
            {**job_data, "started_at": now - 120},
        )
        over = asyncio.run(query())
        over_data = over["data"]
        assert over_data["status"] == "running"
        assert over_data["estimate_status"] == "over_expected"
        assert over_data["over_expected"] is True
        assert over_data["remaining_estimate"] is None
        assert "超过历史预计" in over_data["estimate_note"]
        assert db.get_balance(user_id=7, currency="points") == 10
    finally:
        stats.close()
        db.conn.close()


def test_v04_read_only_queries_do_not_sign_in_and_free_sign_in_commits_once(
    tmp_path,
):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    try:
        db.set_affinity_score(user_id=7, score=80)
        assert db.get_balance(user_id=7, currency="points") == 0
        assert not db.has_sign_in(user_id=7, sign_date="2026-12-28")
        assert db.conn.execute(
            "SELECT COUNT(*) FROM points_ledger WHERE ref_type='sign_in'"
        ).fetchone()[0] == 0

        use_case = SignInUseCase(points_sampler=lambda: 10)
        first = use_case.execute(
            db=db,
            group_id=123,
            user_id=7,
            now=datetime(2026, 12, 28, 9, 0, 0),
        )
        second = use_case.execute(
            db=db,
            group_id=123,
            user_id=7,
            now=datetime(2026, 12, 28, 10, 0, 0),
        )
        assert first.signed_in is True
        assert first.awarded_points == 12
        assert first.points_balance == 12
        assert second.signed_in is False
        assert second.awarded_points == 0
        assert second.points_balance == 12
        assert db.conn.execute(
            "SELECT COUNT(*) FROM points_ledger WHERE ref_type='sign_in'"
        ).fetchone()[0] == 1
    finally:
        db.conn.close()


def test_v04_title_preview_shows_before_after_and_commits_only_once(
    tmp_path,
    monkeypatch,
):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    group = SimpleNamespace(
        self_id=99,
        group_id=123,
        db=db,
        title="",
        titles=[],
        sent=[],
        delete_msg=AsyncMock(),
    )

    async def send_msg(message):
        group.sent.append(str(message))
        return {"message_id": 500 + len(group.sent)}

    async def get_group_member_info(user_id):
        if int(user_id) == group.self_id:
            return {"role": "owner"}
        return {"role": "member", "title": group.title}

    async def set_special_title(user_id, title):
        group.title = str(title)
        group.titles.append((int(user_id), str(title)))

    group.send_msg = send_msg
    group.get_group_member_info = get_group_member_info
    group.set_special_title = set_special_title
    achievement = SimpleNamespace(
        title="一剑封喉",
        name="一剑封喉",
        achievement_id=1,
    )
    monkeypatch.setattr(
        achievements,
        "achievement_by_title",
        lambda name: achievement if name == "一剑封喉" else None,
    )
    monkeypatch.setattr(achievements, "has_achievement", lambda *_args: True)
    import src.services.title as title_module

    monkeypatch.setattr(
        title_module,
        "achievement_by_title",
        lambda name: achievement if name == "一剑封喉" else None,
    )
    monkeypatch.setattr(title_module, "has_achievement", lambda *_args: True)
    monkeypatch.setattr(authorization, "_seen", {})
    monkeypatch.setattr(authorization, "_pending", {})

    service = TitleService.__new__(TitleService)
    service.group = group
    service._config = {"enabled": True}
    event = source_event("佩戴成就 一剑封喉", user_id=7, message_id=10)

    async def execute():
        return await service.equip_achievement(event, Message("一剑封喉"))

    try:
        result = asyncio.run(
            operations.register_preview(
                service,
                event,
                {"cmd": "佩戴成就", "desc": "佩戴已解锁的雪豹成就头衔"},
                "equip_achievement",
                {"arg": Message("一剑封喉")},
                execute,
            )
        )
        assert result["pending"] is True
        assert group.title == "" and group.titles == []
        assert "当前头衔「无」→「◇ 一剑封喉」" in group.sent[-1]

        assert asyncio.run(
            authorization.respond(
                source_event("确认", user_id=7, message_id=11)
            )
        )
        assert group.title == "◇ 一剑封喉"
        assert group.titles == [(7, "◇ 一剑封喉")]
        assert not asyncio.run(
            authorization.respond(
                source_event("确认", user_id=7, message_id=12)
            )
        )
        assert len(group.titles) == 1
    finally:
        db.conn.close()


def test_v04_affinity_adjustment_rejects_member_and_persists_for_admin(
    tmp_path,
):
    db = GroupDatabase(group_id=123, data_root=tmp_path)
    group = SimpleNamespace(group_id=123, db=db, sent=[])

    async def send_msg(message):
        group.sent.append(str(message))

    group.send_msg = send_msg
    service = SignInService.__new__(SignInService)
    service.group = group
    service._config = {"enabled": True}
    action_meta = SignInService.set_affinity.__service_action__
    try:
        member_event = source_event(
            "设置好感度",
            user_id=1,
            role="member",
        )
        allowed, error = asyncio.run(
            registry._check_action_permissions(
                service,
                action_meta=action_meta,
                event=member_event,
            )
        )
        assert allowed is False and "管理员" in error
        assert db.get_affinity_score(user_id=7) == 50

        admin_event = source_event(
            "设置好感度",
            user_id=1,
            role="admin",
        )
        allowed, _ = asyncio.run(
            registry._check_action_permissions(
                service,
                action_meta=action_meta,
                event=admin_event,
            )
        )
        assert allowed is True
        asyncio.run(
            service.set_affinity(
                admin_event,
                Message(MessageSegment.at(7) + " 88"),
            )
        )
        assert db.get_affinity_score(user_id=7) == 88
        assert "88/100" in group.sent[-1]
    finally:
        db.conn.close()


def test_v04_candidate_fee_query_is_read_only(tmp_path):
    from src.services.game_knowledge import search_game_knowledge

    db = GroupDatabase(group_id=123, data_root=tmp_path)
    db.insert_ledger(
        user_id=7,
        currency="points",
        delta=10,
        reason="seed",
        idempotency_key="fee-query-seed",
    )
    try:
        result = search_game_knowledge("werewolf", "费用")
        assert result["success"]
        content = str(result["data"]["content"])
        assert "积分" in content or "费用" in content
        assert db.get_balance(user_id=7, currency="points") == 10
    finally:
        db.conn.close()


def test_v09_werewolf_roster_change_during_confirmation_never_charges(
    tmp_path,
    monkeypatch,
):
    from src.vendors.nonebot_plugin_werewolf.game import Game

    db = GroupDatabase(group_id=123, data_root=tmp_path)
    db.insert_ledger(
        user_id=7,
        currency="points",
        delta=10,
        reason="seed",
        idempotency_key="seed",
    )
    sent = []

    async def send_msg(message):
        sent.append(str(message))
        return {"message_id": 500 + len(sent)}

    group = SimpleNamespace(
        group_id=123,
        db=db,
        send_msg=send_msg,
        delete_msg=AsyncMock(),
        get_group_member_info=AsyncMock(return_value={"role": "admin"}),
    )
    monkeypatch.setattr(
        registry,
        "service_manager",
        SimpleNamespace(get_group=lambda *_args, **_kwargs: group),
    )
    monkeypatch.setattr(authorization, "_seen", {})
    monkeypatch.setattr(authorization, "_pending", {})

    game = Game(SimpleNamespace())
    game.points_db = db
    game.payer_id = 7
    game.payment_event = source_event(
        "开一局9人狼人杀",
        user_id=7,
        message_id=10,
    )
    players = [
        SimpleNamespace(id=index, is_ai=index >= 8)
        for index in range(1, 10)
    ]
    game.player_manager = SimpleNamespace(
        group_id=123,
        all_players=players,
    )

    async def run():
        task = asyncio.create_task(game.charge_ai_assistance())
        for _ in range(100):
            if sent:
                break
            await asyncio.sleep(0)
        assert sent
        assert "9 人局，真人 7 人，AI 候补 2 名，每名 2 积分" in sent[-1]
        assert "余额 10 → 6" in sent[-1]
        assert db.get_balance(user_id=7, currency="points") == 10

        game.player_manager.all_players = [
            SimpleNamespace(id=index, is_ai=index >= 7)
            for index in range(1, 10)
        ]
        assert await authorization.respond(
            source_event("确认", user_id=7, message_id=11)
        )
        with pytest.raises(ValueError, match="报名已变化"):
            await task

    try:
        asyncio.run(run())
        assert db.get_balance(user_id=7, currency="points") == 10
    finally:
        db.conn.close()


def test_v11_math24_long_game_completes_ten_real_rounds_and_titles_once(
    monkeypatch,
):
    game = math_vendor.TwentyFourGame(123, 7)
    sent = []
    rounds = []
    special_titles = []

    async def send(message, **_kwargs):
        sent.append(str(message))

    async def wait_for(_seconds):
        return "继续"

    class Bot:
        async def set_group_special_title(self, **kwargs):
            special_titles.append(kwargs)

    monkeypatch.setattr(game, "send", send)
    monkeypatch.setattr(math_vendor, "wait_for", wait_for)
    monkeypatch.setattr(
        math_vendor,
        "record_specific_achievement",
        lambda *_args, **_kwargs: {"id": "math24_marathon"},
    )
    monkeypatch.setattr(
        math_vendor,
        "format_new_achievements",
        lambda unlocks, _names: "获得24点连战成就" if unlocks else "",
    )
    monkeypatch.setattr(
        math_vendor.nonebot,
        "get_bot",
        lambda: Bot(),
    )

    def reset_state():
        game.winner = None
        rounds.append(len(rounds) + 1)

    async def finish_round():
        game.winner = 7

    monkeypatch.setattr(game, "reset_game_state", reset_state)
    monkeypatch.setattr(game, "start_game", finish_round)

    asyncio.run(game.start_long_game())

    assert rounds == list(range(1, 11))
    assert len([item for item in sent if "输入1继续游戏" in item]) == 9
    assert "获得24点连战成就" in sent
    assert special_titles == [{
        "group_id": 123,
        "user_id": 7,
        "special_title": "24点之👑",
    }]
    assert not any("很遗憾，您未能完成10轮" in item for item in sent)


def test_v11_wordle_hint_and_duplicate_start_keep_the_same_real_room(
    tmp_path,
    monkeypatch,
):
    import src.services._ai.message_bridge as message_bridge
    import src.services.wordle as wordle_module

    store = WordleGameStore(tmp_path / "wordle.sqlite3")
    sent = []

    async def send_msg(message):
        sent.append(message)
        return {"message_id": 600 + len(sent)}

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        send_msg=send_msg,
    )
    service = WordleService.__new__(WordleService)
    service.group = group
    service._config = {"enabled": True}
    service._wordle_store = store
    service._new_chinese_game = lambda: ChineseGame(
        answer="画蛇添足",
        explanation="多此一举。",
        game_id="fixed-chinese-game",
    )
    monkeypatch.setattr(
        wordle_module,
        "render_chinese_board",
        lambda *_args, **_kwargs: b"png",
    )
    monkeypatch.setattr(
        message_bridge,
        "record_group_media_output",
        lambda *_args, **_kwargs: None,
    )
    event = source_event("开始", user_id=7, message_id=10)
    try:
        asyncio.run(
            service.chinese_wordle(event, Message("开始"))
        )
        first_payload = store.load(123, CHINESE_MODE)
        assert first_payload["game_id"] == "fixed-chinese-game"
        assert any("汉字 Wordle 已开始" in str(item) for item in sent)

        asyncio.run(
            service.chinese_wordle(event, Message("开始"))
        )
        assert "本群已有汉字 Wordle 正在进行" in str(sent[-1])
        assert store.load(123, CHINESE_MODE) == first_payload
        duplicate_tool = asyncio.run(
            service.start_chinese_wordle_core(
                user_id=8,
                group_id=123,
            )
        )
        assert duplicate_tool["success"] is False
        assert "已有" in duplicate_tool["message"]
        assert store.load(123, CHINESE_MODE) == first_payload

        asyncio.run(
            service.chinese_wordle(event, Message("提示"))
        )
        stored_game = ChineseGame.from_payload(
            store.load(123, CHINESE_MODE)
        )
        import html
        hint_text = html.unescape(str(sent[-1]))
        assert "提示：" in hint_text
        assert chinese_hint(stored_game) in hint_text
        assert "已猜 0/10 次" in hint_text
        assert store.load(123, CHINESE_MODE) == first_payload
    finally:
        store.conn.close()


def test_v15_non_menu_query_does_not_consume_waiter_and_later_choice_resumes(
    monkeypatch,
):
    started = asyncio.Event()
    finish = asyncio.Event()

    def fake_waiter(_waits, **kwargs):
        base_rule = kwargs.get("rule")

        def decorate(_func):
            async def wait(**_options):
                started.set()
                await finish.wait()

            async def rule(bot, event, state):
                result = (
                    base_rule(bot, event, state)
                    if base_rule is not None
                    else True
                )
                if inspect.isawaitable(result):
                    result = await result
                return bool(result)

            return SimpleNamespace(wait=wait, rule=rule)

        return decorate

    monkeypatch.setitem(
        sys.modules,
        "nonebot_plugin_waiter",
        SimpleNamespace(waiter=fake_waiter),
    )
    monkeypatch.setattr(waiter_session, "_installed", False)
    waiter_session.reset_waiter_sessions()
    waiter_session.install_waiter_arbitration()
    origin = source_event("菜单", user_id=7, message_id=10)
    monkeypatch.setattr(
        waiter_session,
        "_current_context",
        lambda: (origin, object()),
    )
    waiter_session.remember_prompt(origin, {"message_id": 50})

    def menu_rule(_bot, event, _state):
        return menu_navigation.is_menu_response(
            event.get_message().extract_plain_text(),
        )

    waiter = sys.modules["nonebot_plugin_waiter"].waiter(
        ["message"],
        rule=menu_rule,
    )(lambda: None)

    async def run():
        task = asyncio.create_task(waiter.wait())
        await started.wait()
        query = source_event(
            "帮我看看我的余额",
            user_id=7,
            message_id=11,
        )
        assert not await waiter.rule(None, query, {})
        assert not task.done()
        assert len(waiter_session._waiting[(str(99), 123, 7)]) == 1

        choice = source_event("2", user_id=7, message_id=12)
        assert await waiter.rule(None, choice, {})
        finish.set()
        await task
        assert (str(99), 123, 7) not in waiter_session._waiting
        assert not await waiter.rule(None, choice, {})

    asyncio.run(run())


def test_v17_governance_vote_message_is_not_claimed_by_game_vote_channel(
    monkeypatch,
):
    spy_manager = who_is_spy.SpyGameManager()
    monkeypatch.setattr(who_is_spy, "_manager", spy_manager)
    game = who_is_spy.build_game(
        123,
        99,
        1,
        4,
        {index: f"玩家{index}" for index in range(1, 5)},
    )
    game.vote_accepting = True
    spy_manager.active[123] = game

    class VoteManager:
        def __init__(self):
            self.votes = []

        def vote(self, user_id, choice):
            self.votes.append((int(user_id), int(choice)))
            return True

    vote_manager = VoteManager()
    private_votes.clear_private_votes()
    private_votes.register_private_vote(
        private_votes.ActivePrivateVote(
            vote_id="v17-isolation",
            group_id=123,
            title="渠道隔离测试",
            options={1: "同意", 2: "不同意"},
            vote_manager=vote_manager,
        )
    )
    governance_message = private_event("投票 1", user_id=4)
    game_message = private_event("我投2", user_id=4)
    try:
        assert private_votes.parse_private_vote_message("投票 1") is not None
        assert not who_is_spy._is_spy_private_vote_event(governance_message)
        assert who_is_spy._is_spy_private_vote_event(game_message)
    finally:
        private_votes.clear_private_votes()


def test_v21_delivering_restore_reports_unknown_once_without_resend_or_refund(
    tmp_path,
    monkeypatch,
):
    import src.services._ai.conversation_state as conversation_state

    db = GroupDatabase(group_id=123, data_root=tmp_path)
    db.insert_ledger(
        user_id=7,
        currency="points",
        delta=5,
        reason="seed",
        idempotency_key="seed",
    )
    allowed, balance, _ = db.apply_points_cost(
        user_id=7,
        cost_points=1,
        reason="image_generation",
        idempotency_key="delivering-charge",
    )
    assert allowed and balance == 4
    sent = []

    async def send_msg(message):
        sent.append(message)
        return {"message_id": 700 + len(sent)}

    group = SimpleNamespace(
        group_id=123,
        self_id=99,
        db=db,
        send_msg=send_msg,
    )
    now = time.time()
    db.upsert_service_state_entry(
        "vision",
        "image_jobs",
        "delivering-job",
        {
            "status": "delivering",
            "provider_task_id": "upstream-task",
            "provider_model": "demo-model",
            "variant": image_variant(size=(1024, 1024), count=1),
            "prompt": "雨后的走廊",
            "user_id": 7,
            "self_id": 99,
            "message_id": 42,
            "ack_id": 42,
            "charge_key": "delivering-charge",
            "started_at": now - 30,
            "deadline": now + 1700,
        },
    )
    forbidden = AsyncMock(side_effect=AssertionError("不应再次调用上游或发图"))
    manager = SimpleNamespace(
        get_group=lambda *_args, **_kwargs: group,
        get_service=forbidden,
    )
    monkeypatch.setattr(
        jobs,
        "download_generated_image",
        AsyncMock(side_effect=AssertionError("不应重新下载结果")),
    )
    monkeypatch.setattr(
        conversation_state,
        "get_conversation_state",
        lambda *_args, **_kwargs: SimpleNamespace(
            complete=lambda *_args, **_kwargs: None,
        ),
    )

    async def restore():
        await jobs.restore_image_jobs(
            SimpleNamespace(self_id=99),
            manager,
            [123],
        )

    try:
        asyncio.run(restore())
        asyncio.run(restore())
        stored = db.get_service_state_entry(
            "vision",
            "image_jobs",
            "delivering-job",
        )
        assert stored["status"] == "delivery_unknown"
        assert stored["notify_pending"] is False
        assert len(sent) == 1
        message = sent[0]
        assert "可能已经发送" in str(message)
        assert "不再重发" in str(message)
        assert "image" not in [segment.type for segment in message]
        assert db.get_balance(user_id=7, currency="points") == 4
        assert db.conn.execute(
            "SELECT COUNT(*) FROM points_ledger WHERE ref_type='points_refund'"
        ).fetchone()[0] == 0
        forbidden.assert_not_awaited()
    finally:
        db.conn.close()
