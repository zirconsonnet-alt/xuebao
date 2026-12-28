"""跨入口、成本与身份边界的隔离回归。"""

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

import pytest
from nonebot.adapters.onebot.v11 import Message, MessageSegment

from src.services._ai.model_requests import ModelRun, create_completion, model_run
from src.services._ai.native_media import native_content, attach_native
from src.services._ai.task_policy import Execution
from src.services._ai.tool_execution import ToolExecutionMixin
from src.services._memory import runtime
from src.services._memory.sqlite_store import SQLiteLangGraphStore
from src.services._schedule.policy import quota_error
from src.support.model_cost import CostLedger, BudgetExceeded, flash_cost, price_factor
from src.support.timezone import BOT_TIMEZONE


def test_quota_boundaries():
    now = datetime(2026, 12, 27, 10)
    tasks = {}

    def check(kind="once", minutes=1, admin=False, count=0, edit=None):
        return quota_error(tasks, 7, kind, (now + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M"),
                           privileged=admin, created=count, now=now, editing=edit)

    assert check("daily") and check("weekly")
    assert not check("daily", admin=True)
    assert not check(minutes=7*1440)
    assert check(minutes=7*1440+1)
    assert check(count=5)
    for n in range(3):
        tasks[n] = {"task_type": "once", "schedule": f"2026-12-27 10:0{n+1}", "enabled": False,
                    "creator_user_id": 7}
    assert check(minutes=4)
    assert check(minutes=2, edit=0)
    assert not check(minutes=4, edit=0, count=5)
    for n in range(30):
        tasks[n] = dict(tasks[0], creator_user_id=n+8)
    assert check()
    for n in range(10):
        tasks[n].update(task_type="daily", enabled=True)
    assert check("daily", admin=True)


def test_pricing_and_ledger(tmp_path, monkeypatch):
    when = datetime(2026, 12, 25, 9, tzinfo=BOT_TIMEZONE)
    assert price_factor(when) == 2
    assert price_factor(when + timedelta(days=1)) == 1
    monkeypatch.setenv("XUEBAO_PRICE_HOLIDAYS", "2026-12-25")
    assert price_factor(when) == 1
    assert flash_cost(1000, 20, 800, 1) == 29600
    ledger = CostLedger(tmp_path)
    run = ModelRun(NS(self_id=9, group_id=2), "normal")
    run.user_id = 7
    attempt = ledger.reserve(run, "deepseek-flash", "simple", (1000, 200), when=when)
    ledger.settle(attempt, None, failed=True)
    assert ledger.report(when)["details"][0]["unknown"] == 1
    usage = NS(prompt_tokens=1000, completion_tokens=20, prompt_cache_hit_tokens=800)
    ledger.settle(attempt, usage)
    ledger.settle(attempt, usage)
    report = ledger.report(when)
    assert report["today"] == pytest.approx(.000296)
    assert report["details"][0]["calls"] == 1
    ledger.report(when + timedelta(days=92))
    with ledger.connection() as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0
        assert db.execute("SELECT attempts FROM monthly").fetchone()[0] == 1


def test_concurrent_reservations_do_not_multiply_budget(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setenv("XUEBAO_BUDGET_ENFORCE", "1")
    monkeypatch.setenv("XUEBAO_BUDGET_UID", ".01")
    ledger = CostLedger(tmp_path)
    when = datetime(2026, 12, 26, 9, tzinfo=BOT_TIMEZONE)

    def reserve(gid):
        run = ModelRun(NS(self_id=9, group_id=gid), "normal")
        run.user_id = 7
        try:
            return ledger.reserve(run, "deepseek-flash", "simple", (6000, 0), when=when)
        except BudgetExceeded:
            return None

    with ThreadPoolExecutor(4) as pool:
        assert len([v for v in pool.map(reserve, range(1, 8)) if v]) == 1


@pytest.mark.asyncio
async def test_stream_and_attempt_limit(tmp_path):
    run = ModelRun(None, "private")
    run.ledger = CostLedger(tmp_path)
    usage = NS(prompt_tokens=10, completion_tokens=20, prompt_cache_hit_tokens=5)
    client = NS(chat=NS(completions=NS(create=lambda **_: [NS(usage=usage), NS(usage=usage)])))
    with model_run(run):
        for _ in range(10):
            assert len(list(await create_completion(client, model="deepseek-flash", stream=True))) == 2
        with pytest.raises(BudgetExceeded):
            await create_completion(client, model="deepseek-flash")
    assert (run.requests, run.prompt_tokens, run.completion_tokens) == (10, 100, 200)
    assert run.ledger.report()["details"][0]["calls"] == 10
    run.ledger.save_balance(.7, True)
    with pytest.raises(BudgetExceeded):
        run.ledger.reserve(run, "deepseek-flash", "interject", (1, 2))


@pytest.mark.asyncio
async def test_transient_read_retry_and_unknown_write():
    called = []
    async def fail(name, args):
        called.append(name)
        return {"success": False, "retryable": True}
    execution = Execution()
    await execution.invoke(fail, "read", {}, readonly=True)
    await execution.invoke(fail, "write", {})
    assert called == ["read"] * 3 + ["write"]
    execution.calls = 16
    result = await execution.invoke(fail, "write", {})
    assert result["not_submitted"] and len(called) == 4


@pytest.mark.asyncio
async def test_read_parallelism_and_order(monkeypatch):
    from src.services._ai.tool_execution import tool_registry
    active = peak = 0
    class Runner(ToolExecutionMixin):
        msg_list = []
        def add_messages(self, records):
            self.msg_list.extend(records)

    async def execute(name, args, context):
        nonlocal active, peak
        active += 1
        peak = max(active, peak)
        if name == "write":
            assert active == 1
        await asyncio.sleep((10 - args["n"]) * .001)
        active -= 1
        return {"success": True, "message": str(args["n"])}

    monkeypatch.setattr(tool_registry, "get_tool", lambda name: NS(category=name, points_cost=0))
    monkeypatch.setattr(tool_registry, "execute_tool", execute)
    calls = [NS(id=str(n), function=NS(name="write" if n == 5 else "query", arguments='{"n":%d}' % n)) for n in range(9)]
    runner = Runner()
    await runner._execute_tool_calls(NS(content="", tool_calls=calls), {})
    assert peak == 4
    assert [r["tool_call_id"] for r in runner.msg_list[1:]] == [str(i) for i in range(9)]


@pytest.mark.asyncio
async def test_real_subject_filter_and_local_retrieval(tmp_path, monkeypatch):
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    monkeypatch.setattr(runtime, "_memory_store", store)
    memory = runtime.MemoryDatabase(tmp_path / "memory.db")
    monkeypatch.setattr(runtime, "_memory_db", memory)
    ctx = dict(group_id=12, user_id=7, self_id=99)
    other = dict(ctx, user_id=8)
    try:
        value = await runtime.remember_memory("我喜欢种菜", "preference", 7, ctx)
        key = value["data"]["memory_id"]
        assert not (await runtime.remember_memory("假资料", "fact", 8, ctx))["success"]
        assert (await runtime.search_memories("农场", 3, ctx))["data"]["results"]
        assert not (await runtime.search_memories("", 3, other))["data"]["results"]
        assert not (await runtime.update_memory(key, "别人的内容", other))["success"]
        assert not (await runtime.forget_memory(key, other))["success"]
        assert (await runtime.forget_memory(key, ctx))["success"]
    finally:
        store.close()
        memory.conn.close()


def test_usage_habit_distinct_days_and_expiry(tmp_path):
    from src.support.db import GroupDatabase
    db = GroupDatabase(group_id=3, data_root=tmp_path)
    try:
        for d in range(1, 4):
            for _ in range(3):
                runtime.record_use(db, 99, 7, d, "农场", today=f"2026-12-0{d}")
        assert not runtime.recent_use(db, 99, 8, today="2026-12-04")
        assert "3、3、3天" in runtime.recent_use(db, 99, 7, today="2026-12-04")[0]["content"]
        assert "经常" not in runtime.recent_use(db, 99, 7, today="2027-01-04")[0]["content"]
        assert not runtime.recent_use(db, 99, 7, today="2027-04-01")
    finally:
        db.conn.close()


@pytest.mark.asyncio
async def test_images_ephemeral_order_and_no_unrelated_media():
    msg = Message("上面") + MessageSegment.image("https://example.org/a.png") + MessageSegment.text("下面")
    ctx = {"event": NS(get_message=lambda: msg), "image_registry": {"old": "https://example.org/b.png"}}
    parts = await native_content(ctx, "deepseek-flash", None)
    assert [v["type"] for v in parts][-3:] == ["text", "image_url", "text"]
    assert "b.png" not in str(parts)
    old = [{"role": "user", "content": "原文"}]
    new = attach_native(old, parts)
    assert old[0]["content"] == "原文" and isinstance(new[0]["content"], list)


@pytest.mark.parametrize("audio", [True, False])
def test_local_video_uses_late_frames_and_checks_track(tmp_path, audio):
    import shutil
    import subprocess
    from PIL import Image
    from src.services._vision.describe_api import VisionDescribeApiMixin
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("未安装 ffmpeg 或 ffprobe")
    path, preview = tmp_path / "clip.mkv", tmp_path / "preview.jpg"
    args = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=64x48:d=6",
            "-f", "lavfi", "-i", "color=blue:s=64x48:d=6"]
    if audio:
        args += ["-f", "lavfi", "-i", "anullsrc=d=12"]
    subprocess.run([*args, "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[out]", "-map", "[out]",
                    *(["-map", "2:a"] if audio else []), "-c:v", "ffv1", str(path)], check=True, timeout=20)
    evidence = VisionDescribeApiMixin._sample_video(path, "后半段声音", preview)
    assert ("数字静音" if audio else "没有音轨") in evidence
    with Image.open(preview) as img:
        assert img.getpixel((10, 10))[2] > 220
    with pytest.raises(ValueError, match="超出"):
        VisionDescribeApiMixin._sample_video(path, "1分23秒", preview)

@pytest.mark.asyncio
async def test_group_learning_controls_recheck_and_scope(tmp_path, monkeypatch):
    from src.services._memory import controls
    from src.support.db import GroupDatabase
    from unittest.mock import Mock
    db = GroupDatabase(22, tmp_path)
    store = SQLiteLangGraphStore(tmp_path / "memory.db")
    summaries = runtime.MemoryDatabase(tmp_path / "memory.db")
    monkeypatch.setattr(runtime, "_memory_store", store)
    monkeypatch.setattr(runtime, "_memory_db", summaries)
    group = NS(db=db)
    event = NS(group_id=22, user_id=7, self_id=9)
    context = dict(vars(event), group_db=db)
    manager = NS(get_group=lambda *a, **k: group)
    proposals = []

    async def capture(g, ev, subject, detail, execute):
        proposals.append(execute)
    monkeypatch.setattr(controls, "offer", capture)

    async def act(text):
        assert await controls.control(manager, event, Mock(), text)
        return proposals.pop()

    for uid in (7, 8):
        assert (await runtime.remember_memory("喜欢农场", "preference", uid, dict(context, user_id=uid)))["success"]
        runtime.record_use(db, 9, uid, 1, "农场")
    pending = await act("暂停我的长期记忆")
    assert runtime.recent_use(db, 9, 7)
    await pending()
    assert not runtime.recent_use(db, 9, 7) and runtime.recent_use(db, 9, 8)
    assert not (await runtime.search_memories("农场", 5, context))["success"]
    assert not (await runtime.remember_memory("喜欢游戏", "fact", 7, context))["success"]
    await (await act("恢复我的长期记忆"))()
    forget = await act("忘记我的使用记录")
    runtime.record_use(db, 9, 7, 2, "农场")
    assert "变化" in (await forget())["message"]
    assert runtime.recent_use(db, 9, 7)
    await (await act("禁止再记住喜欢农场"))()
    assert not (await runtime.remember_memory("喜欢农场。", "preference", 7, context))["success"]
    assert not (await runtime.search_memories("农场", 5, context))["data"]["results"]
    assert (await runtime.search_memories("农场", 5, dict(context, user_id=8)))["data"]["results"]
    await (await act("忘记我的使用记录"))()
    assert not runtime.recent_use(db, 9, 7) and runtime.recent_use(db, 9, 8)
    db.conn.close()
    store.close()
    summaries.close()


@pytest.mark.asyncio
async def test_meme_consent_dedup_cooldown_and_quota(tmp_path, monkeypatch):
    import base64
    import io
    from PIL import Image
    from unittest.mock import AsyncMock
    from src.services._meme_library import automatic
    from src.services._meme_library.store import MemeLibraryStore
    from src.support.core import Services
    data = {}
    library = MemeLibraryStore(tmp_path, 123)
    service = NS(library=library, group=NS(group_id=123), enabled=True,
                 get_state_entry=lambda a,b: data.get((a,b)),
                 put_state_entry=lambda a,b,c: data.update({(a,b): c}), _send_library_item=AsyncMock())
    stream = io.BytesIO()
    Image.new("RGB", (24, 24)).save(stream, format="PNG")
    url = "data:image/png;base64," + base64.b64encode(stream.getvalue()).decode()
    judge = AsyncMock(return_value={"caption": "开心大笑", "reaction": "大笑"})
    monkeypatch.setattr(automatic, "classify", judge)
    await automatic.collect(service, None, 7, url)
    judge.assert_not_called()
    data["automation", "collect"] = True
    data["automation", "collect:7"] = False
    await automatic.collect(service, None, 7, url)
    judge.assert_not_called()
    data["automation", "collect:7"] = True
    await asyncio.gather(*(automatic.collect(service, None, 7, url) for _ in range(8)))
    assert library.stats()["items"] == 1 and judge.await_count == 1
    context = dict(event=NS(group_id=123, user_id=8, self_id=9), group_db=object(), message="哈哈哈",
                   service_manager=NS(_service_classes={Services.Meme: object()}, get_service=AsyncMock(return_value=service)))
    for _ in range(4):
        await automatic.react(context, "哈哈")
    assert service._send_library_item.await_count == 1
    item = service._send_library_item.await_args.args[0]
    data["blocked_digest", item.sha256] = True
    assert library.delete(item.id)
    await automatic.collect(service, None, 7, url)
    assert judge.await_count == 1
    now = datetime(2026,12,27,18,tzinfo=BOT_TIMEZONE).timestamp()
    for rows in ([[now,8]]*5, [[now-4000,7]]*5, [[now-4000,8]]*20):
        data["automation", "recent"] = rows
        assert not automatic.eligible(service, 7, 1, now)
    data["automation", "recent"] = []
    assert automatic.eligible(service, 7, 8*1024**2, now)
    assert not automatic.eligible(service, 7, 8*1024**2+1, now)
    library.conn.close()

@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["failed", "pending", "missing_data", "success", "invalid"])
async def test_plan_skips_dependent_only(monkeypatch, outcome):
    import json
    from src.services._ai.tool_execution import tool_registry
    visited = []

    class Runner(ToolExecutionMixin):
        msg_list = []
        def add_messages(self, records):
            self.msg_list.extend(records)

    async def execute(name, args, context):
        visited.append((name, args))
        if name == "query":
            return {"success": outcome != "failed", "pending": outcome == "pending",
                    "delivered": True, "data": {} if outcome == "missing_data" else {"value": 3}}
        return {"success": True}

    monkeypatch.setattr(tool_registry, "get_tool", lambda name: NS(category=name, points_cost=0))
    monkeypatch.setattr(tool_registry, "execute_tool", execute)
    calls = []
    for number, name in enumerate(["query", "write", "independent"], 1):
        step = {"goal": name, "after": [number if outcome == "invalid" else 1] if number == 2 else [],
                "requires": "data" if number == 1 else "success"}
        calls.append(NS(id=str(number), function=NS(name=name, arguments=json.dumps({"_step": step}))))
    result = await Runner()._execute_tool_calls(NS(content="", tool_calls=calls), {})
    expected = [] if outcome == "invalid" else ["query", *(["write"] if outcome == "success" else []), "independent"]
    assert visited == [(name, {}) for name in expected]
    assert result["any_failed"] is (outcome != "success")


@pytest.mark.asyncio
async def test_audit_pauses_known_ordinary_only():
    from unittest.mock import AsyncMock, Mock
    from src.services._schedule.policy import audit_periodic
    tasks = {str(uid): {"task_type": "weekly", "enabled": True, "creator_user_id": uid,
                       "task_kind": "tool"} for uid in range(4)}
    def change(key, enabled):
        tasks[key] = dict(tasks[key], enabled=enabled)
    service = NS(_list_scheduler_tasks=lambda: dict(tasks),
                 group=NS(get_group_member_info=AsyncMock(side_effect=lambda uid:
                     {1: {"role": "admin"}, 2: {"role": "member"}, 3: {}}[uid])),
                 _set_tool_job_enabled=change, put_state_entry=Mock())
    report = await audit_periodic(service)
    assert report == {"paused": ["2"], "privileged": ["1"], "unknown": ["0", "3"]}
    assert not (await audit_periodic(service))["paused"]
    service.put_state_entry.assert_called_once()

@pytest.mark.asyncio
async def test_artist_only_uses_credit_not_wake_word(monkeypatch):
    from src.services._ai import task_context

    async def unavailable(*args):
        pytest.fail("作者明确且候选有证据时不需要再调模型")
    monkeypatch.setattr(task_context, "_ask", unavailable)
    args = {"song_id": 11}
    context = {"message": "雪豹点仓本裕基的一首曲子",
               "_music_search_results": [{"id": 11, "title": "雪豹", "extras": ["其他人"]},
                                         {"id": 12, "title": "样例", "extras": ["倉本裕基"]}]}
    assert not await task_context.select_song(context, args, unavailable)
    assert args["song_id"] == 12
    assert task_context.song_request("雪豹，点一首《雪豹》") == "点一首《雪豹》"
    assert not task_context.artist_request("雪豹点仓本裕基的《指定曲目》")


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True])
async def test_qq_shared_upload_uses_only_current_group_cache(tmp_path, monkeypatch, fail):
    from src.support.group import upload_group_attachment
    from pathlib import Path
    monkeypatch.chdir(tmp_path)
    source = tmp_path / "cache" / "example.txt"
    source.parent.mkdir()
    source.write_bytes(b"sample")
    calls = []
    async def upload_group_file(**kwargs):
        path = Path(kwargs["file"])
        calls.append(path)
        assert path.is_relative_to(tmp_path / "data/group_management/123/temp")
        assert path.read_bytes() == b"sample"
        assert kwargs["name"] == "原文件.txt"
        if fail:
            raise TimeoutError()
    bot = NS(upload_group_file=upload_group_file)
    task = upload_group_attachment(bot, 123, str(source), "原文件.txt")
    if fail:
        with pytest.raises(TimeoutError):
            await task
    else:
        await task
    assert len(calls) == 1 and not calls[0].exists() and source.is_file()


@pytest.mark.asyncio
async def test_qq_image_download_is_ephemeral_and_scoped(monkeypatch):
    from src.services._meme_library import media
    from PIL import Image
    import io
    body = io.BytesIO()
    Image.new("RGB", (12, 12)).save(body, "PNG")
    seen = []

    async def read(url, *, allow_redirects):
        seen.append((url, allow_redirects))
        return body.getvalue()

    monkeypatch.setattr(media, "_read_remote_image", read)
    url = "https://gchat.qpic.cn/current?secret=abc"
    old = Message(MessageSegment.image("https://gchat.qpic.cn/other"))
    event = NS(group_id=12, reply=NS(group_id=13, message_id=54, message=old),
               get_message=lambda: Message(MessageSegment.image(url)))
    parts = await native_content({"event": event}, "deepseek-flash", None)
    assert seen == [(url, False)]
    assert "secret" not in str(parts) and "data:image/png;base64," in str(parts)


def test_progress_media_and_final_answer_are_distinct():
    from src.support.tool_delivery import capture_delivery, record_delivery, has_answer, outstanding_answer
    with capture_delivery() as receipts:
        record_delivery({"message_id": 1}, message=Message("正在处理，请稍等…"))
        result = {"success": True, "delivery": receipts, "message": "执行成功"}
        assert not has_answer(result)
        assert "没能核实" in outstanding_answer(result)
        record_delivery({"message_id": 2}, message=Message(MessageSegment.image("tmp.png")))
        assert not has_answer(result)
        assert "图片" in outstanding_answer(result)
        result["message"] = "最快的作物还要 32 秒成熟。"
        assert "32 秒" in outstanding_answer(result)
        record_delivery({"message_id": 3}, message=Message(result["message"]))
        assert has_answer(result) and not outstanding_answer(result)


def test_delivery_completion_rejects_pending_media_progress_and_partial():
    from src.support.tool_delivery import (
        answered_directly,
        delivery_complete,
        has_answer,
        outstanding_answer,
    )

    text_row = {"has_text": True, "progress": False, "media": []}
    progress_row = {"has_text": True, "progress": True, "media": []}
    media_row = {"has_text": False, "progress": False, "media": ["image"]}
    cases = [
        {"success": False, "pending": True, "answered": True, "delivery": [text_row]},
        {"success": False, "waiting_confirmation": True, "answered": True, "delivery": [text_row]},
        {"success": True, "delivered": True, "delivery": [media_row]},
        {"success": True, "delivered": True, "delivery": [progress_row]},
        {"success": True, "partial": True, "answered": True, "delivery": [text_row]},
    ]
    for result in cases:
        assert not has_answer(result)
        assert not delivery_complete(result)
        assert not answered_directly(result)
    assert "仍在处理" in outstanding_answer(cases[0])
    assert "尚未完成" in outstanding_answer(cases[0])
    assert "等待确认" in outstanding_answer(cases[1])
    assert "图片已发出" in outstanding_answer(cases[2])
    assert "没能核实" in outstanding_answer(cases[3])
    assert "只完成了一部分" in outstanding_answer(cases[4])

    complete = {
        "success": True,
        "answered": True,
        "delivered": True,
        "message": "已经办好。",
        "delivery": [text_row],
    }
    assert has_answer(complete)
    assert delivery_complete(complete)
    assert answered_directly(complete)
    assert outstanding_answer(complete) == ""
    assert delivery_complete({"success": True, "answered": True})
    assert not delivery_complete({"success": True, "answered": True, "delivered": False})


def test_task_receipts_do_not_retain_raw_data():
    from src.services._ai.conversation_state import _tool_receipts
    result = {"delivered": True, "data": {"name": "测试", "url": "secret", "args": "secret"},
              "delivery": [{"message_id": 5, "data": "secret"}]}
    rows = _tool_receipts([{"name": "multincm_get_song_url", "result": result},
                           {"name": "search_memories", "result": result}])
    assert "secret" not in str(rows)
    assert rows[0]["result"]["data"] == {"name": "测试"}
    assert rows[1]["result"]["delivery"] == [{"message_id": 5}]
    assert "data" not in rows[1]["result"]


@pytest.mark.asyncio
async def test_identified_farm_history_is_read_only_and_forgettable(tmp_path):
    from datetime import datetime, timedelta
    from src.support.db import GroupDatabase
    from src.support.timezone import BOT_TIMEZONE
    from src.services.farm import Identity, Runtime
    farm = Runtime(tmp_path / "farm", deployment="xuebao", framework="nonebot")
    await farm.store.initialize()
    db = GroupDatabase(22, tmp_path)
    who = Identity("xuebao", "9:22", "qq", "7")
    now = datetime.now(BOT_TIMEZONE)
    try:
        farm.service.clock = lambda: int((now - timedelta(days=91)).timestamp())
        await farm.service.register(who, "用户", "init")
        for n in (3, 2, 1):
            farm.service.clock = lambda: int((now - timedelta(days=n)).timestamp())
            await farm.service.buy(who, "牧草", 1, f"buy-{n}")
        before = await farm.service.snapshot(who)
        usage = runtime.recent_use(db, 9, 7)
        assert len(usage) == 1 and "3、3、3天" in usage[0]["content"]
        assert "经营账" in usage[0]["source"]
        assert not runtime.recent_use(db, 9, 8)
        assert not runtime.recent_use(db, 10, 7)
        runtime.limit_farm_history(db, 9, 7, forget=True)
        assert not runtime.recent_use(db, 9, 7)
        assert await farm.service.snapshot(who) == before
    finally:
        db.conn.close()
        await farm.store.close()


@pytest.mark.asyncio
async def test_once_reminder_callback_is_not_replayed(tmp_path, monkeypatch):
    from src.support.db import GroupDatabase
    from src.support.core import Services
    from src.services._schedule import policy
    from unittest.mock import AsyncMock
    db = GroupDatabase(22, tmp_path)
    group = NS(group_id=22, db=db)
    send = AsyncMock()
    monkeypatch.setattr(policy, "notify", send)
    try:
        key = Services.Schedule.value, "scheduler", "m1"
        row = dict(task_id="m1", callback_id="cb", message="看书",
                   task_type="once", schedule="2026-12-27 19:00", enabled=False)
        db.upsert_service_state_entry(*key, row)
        await policy.deliver_reminder(group, "cb", "旧内容")
        send.assert_not_called()
        for _ in range(2):
            await policy.deliver_reminder(group, "cb", "看书")
        send.assert_awaited_once()
        db.delete_service_state_entry(*key)
        await policy.deliver_reminder(group, "cb", "看书")
        send.assert_awaited_once()
    finally:
        db.conn.close()


@pytest.mark.asyncio
async def test_shared_name_is_opt_in_scoped_and_revocable(tmp_path, monkeypatch):
    from src.support.db import GroupDatabase
    from src.services._memory import controls
    from unittest.mock import AsyncMock, Mock
    groups = {gid: NS(db=GroupDatabase(gid, tmp_path), gateway=NS(get_group_member_info=AsyncMock(
        return_value={"role": "member", "user_id": 7})), send_msg=AsyncMock()) for gid in (21, 22, 23)}
    store = SQLiteLangGraphStore(tmp_path / "store.db")
    summaries = runtime.MemoryDatabase(tmp_path / "memory.db")
    monkeypatch.setattr(runtime, "_memory_store", store)
    monkeypatch.setattr(runtime, "_memory_db", summaries)
    manager = NS(get_group=lambda group_id, **kw: groups[group_id])
    event = NS(self_id=9, group_id=21, user_id=7)
    approvals = []

    async def capture(group, ev, subject, detail, execute):
        approvals.append(execute)

    def read(gid, uid=7):
        state = NS(db=groups[gid].db, group_id=gid)
        assistant = NS(self_id=9, server_type="group", server_id=gid, _conversation_state=state)
        return runtime.build_memory_context(assistant, "怎么称呼我", user_id=uid)["memories"]

    monkeypatch.setattr(controls, "offer", capture)
    try:
        assert await controls.control(manager, event, Mock(), "本群和群22都叫我小海")
        assert not read(22)
        await approvals.pop()()
        assert "小海" in str(read(21)) and "小海" in str(read(22))
        assert "21" not in str(read(22)) and not read(23) and not read(22, 8)
        event.group_id = 22
        assert await controls.control(manager, event, Mock(), "撤销本群和群21的共用称呼")
        await approvals.pop()()
        assert not read(21) and not read(22)
    finally:
        summaries.close()
        store.close()
        for group in groups.values():
            group.db.conn.close()


def test_confirmation_survives_process_cache_loss_without_replay(tmp_path):
    from src.support.db import GroupDatabase
    from src.support.authorization import _consume_authorization
    ev = NS(user_id=7, self_id=9, group_id=21, message_id=900)
    for expected in (True, False):
        db = GroupDatabase(21, tmp_path)
        try:
            assert _consume_authorization(NS(group=NS(db=db), event=ev, subject="开局")) is expected
        finally:
            db.conn.close()


@pytest.mark.asyncio
async def test_stale_qq_link_refreshes_only_the_original_image(monkeypatch):
    from src.services._meme_library import media
    from PIL import Image
    import io
    body = io.BytesIO()
    Image.new("RGB", (8, 8)).save(body, "PNG")
    old, new = "https://gchat.qpic.cn/old", "https://gchat.qpic.cn/new"
    reads = []

    async def read(url, *, allow_redirects):
        assert not allow_redirects
        reads.append(url)
        if url == old:
            raise media.ImageSourceError("过期")
        return body.getvalue()

    async def get_msg(message_id):
        assert message_id == 30
        return dict(message_id=30, group_id=12, sender=dict(user_id=11),
                    message=Message([MessageSegment("image", {"url": new, "file": new})]))

    monkeypatch.setattr(media, "_read_remote_image", read)
    event = NS(group_id=12, message_id=30, user_id=11, get_message=lambda: Message(MessageSegment.image(old)))
    parts = await native_content({"event": event, "bot": NS(get_msg=get_msg)}, "deepseek-flash", None)
    assert reads == [old, new] and "data:image/png;" in str(parts)


@pytest.mark.asyncio
async def test_balance_protection_keeps_foreground_and_counts_inflight(tmp_path, monkeypatch):
    monkeypatch.delenv("XUEBAO_BUDGET_ENFORCE", raising=False)
    ledger = CostLedger(tmp_path)
    run = ModelRun(None, "normal")
    run.ledger = ledger
    params = {}
    def capture(**kwargs):
        params.update(kwargs)
        return NS(usage=NS(prompt_tokens=1, completion_tokens=1, prompt_cache_hit_tokens=0))
    client = NS(chat=NS(completions=NS(create=capture)))
    ledger.save_balance(1, True)
    with model_run(run):
        await create_completion(client, model="deepseek-flash", extra_body={"thinking": {"type": "enabled"}})
    assert params["extra_body"]["thinking"]["type"] == "disabled"
    ledger.save_balance(.01, True)
    when = datetime(2026, 12, 26, 9, tzinfo=BOT_TIMEZONE)
    ledger.reserve(run, "deepseek-flash", "simple", (6000, 0), when=when)
    with pytest.raises(BudgetExceeded):
        ledger.reserve(ModelRun(None, "normal"), "deepseek-flash", "simple", (6000, 0), when=when)
    ledger.save_balance(10, False)
    with pytest.raises(BudgetExceeded):
        ledger.reserve(run, "deepseek-flash", "simple", (10, 0))
