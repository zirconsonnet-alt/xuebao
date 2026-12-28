"""仅分流明确的功能请求。自由文本留给各业务自己的消息入口。"""

import asyncio
import re
from datetime import datetime, timedelta
from time import monotonic, time

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment, PrivateMessageEvent
from .natural_commands import message_request, plain
from src.support.core import Services
from src.support.timezone import BOT_TIMEZONE


class _StopOnce:
    """所有本地入口共用的传播停止守卫，底层 matcher 最多停止一次。"""

    def __init__(self, matcher):
        self._matcher = matcher
        self._stopped = False

    def stop_propagation(self):
        if self._stopped:
            return
        self._stopped = True
        if self._matcher is not None:
            self._matcher.stop_propagation()

    def __getattr__(self, name):
        return getattr(self._matcher, name)


_LOOKUP = {
    "签到": (Services.SignIn, "sign_in"),
    "我的等级": (Services.SignIn, "show_personal_center"),
    "连续签到天数": (Services.SignIn, "show_personal_center"),
    "签到状态": (Services.SignIn, "show_personal_center"),
    "签到倍率": (Services.SignIn, "show_affinity"),
    "我的积分": (Services.SignIn, "show_personal_center"),
    "积分余额": (Services.SignIn, "show_personal_center"),
    "我的余额": (Services.SignIn, "show_personal_center"),
    "换回声望头衔": (Services.Vote, "equip_reputation_title"),
    "卸下成就头衔": (Services.Title, "unequip_achievement"),
    "我的成就": (Services.Title, "show_achievements"),
    "我的好感度": (Services.SignIn, "show_affinity"),
    "个人中心": (Services.SignIn, "show_personal_center"),
    "农场库存": (Services.Farm, "crops"),
    "我的作物": (Services.Farm, "crops"),
    "我的种子": (Services.Farm, "seeds"),
    "农场地块": (Services.Farm, "farm_plots"),
    "种子商店": (Services.Farm, "farm_shop"),
    "我的农场": (Services.Farm, "my_farm"),
    "我的提醒": (Services.Schedule, "list_scheduled_tasks"),
    "今天的词云": (Services.Wordcloud, "wordcloud_today"),
    "今日词云": (Services.Wordcloud, "wordcloud_today"),
    "词云定时发送状态": (Services.Wordcloud, "daily_schedule_status"),
    "取消每日词云": (Services.Wordcloud, "daily_schedule_disable"),
    "关闭每日词云": (Services.Wordcloud, "daily_schedule_disable"),
    "学习日志": (Services.Reminder, "edit_reminder_tasks"),
    "编辑学习日志": (Services.Reminder, "edit_reminder_tasks"),
}
_SWITCHES = {
    "工具": ("toggle_tools", "tools_enable"), "工具调用": ("toggle_tools", "tools_enable"),
    "语音": ("toggle_voice", "voice_enable"), "BGM": ("toggle_bgm", "music_enable"),
    "思考模式": ("toggle_thinking", "thinking_enable"), "限频": ("toggle_rate_limit", "rate_limit_enable"),
}
_GROUP = re.compile(r"(?:群号?|在群?)\s*(\d{5,12})\s*(?:群|的|里)?")
_PRIVATE = {"签到", "我的等级", "连续签到天数", "签到状态", "签到倍率", "我的积分", "我的余额", "积分余额", "我的好感度", "我的农场", "我的成就",
            "我的种子", "我的作物", "农场地块", "农场库存", "我的提醒", "个人中心", "我的声望", "我的头衔"}


_group_choices = {}


async def private_request(manager, bot, event, *, submission=None):
    from src.support.authorization import scope
    from .feature_catalog import feature_for_action, feature_enabled
    from .feature_hierarchy import command_enabled
    submission = submission or message_request(event, resolve_commands=False)
    value = submission.text
    key = scope(event)
    choice = _current(_group_choices, key)
    requested = _GROUP.findall(value)
    value = _GROUP.sub("", value).strip()
    if choice:
        previous, eligible = choice
        if value in {"算了", "取消", "退出"} and not requested:
            _group_choices.pop(key, None)
            await bot.send_private_msg(user_id=event.user_id, message="已取消选群。")
            return True
        if not requested and value.isdigit() and value in eligible:
            requested, value = [value], ""
        if not value and len(requested) == 1 and requested[0] in eligible:
            value = previous
    if value not in _PRIVATE:
        return False

    async def send(message):
        await bot.send_private_msg(user_id=event.user_id, message=message)
        return True

    if len(requested) > 1:
        return await send("请指定一个目标群。")
    try:
        ids = [int(requested[0])] if requested else [int(row["group_id"]) for row in await bot.get_group_list()]
    except Exception:
        return await send("无法核实群列表，请稍后再试。")
    groups = {}
    for gid in ids:
        try:
            info = await bot.get_group_member_info(group_id=gid, user_id=event.user_id, no_cache=True)
        except Exception:
            continue
        if int(info.get("user_id", 0)) == event.user_id:
            groups[gid] = info
    if not groups:
        return await send("无法核实你在目标群的成员资格。")
    if len(groups) > 1:
        eligible = tuple(str(gid) for gid in groups)
        _group_choices[key] = (monotonic()+300, (value, eligible))
        return await send("请指定群号，可直接回复 " + "、".join(eligible) + "。")
    _group_choices.pop(key, None)
    gid, member = next(iter(groups.items()))
    kind, action = _LOOKUP.get(value, (Services.SignIn, "show_personal_center"))
    service = await manager.get_service(gid, kind, self_id=event.self_id)
    feature = feature_for_action(kind, action)
    if not service.enabled or not service.is_feature_enabled(action) or (feature and (
            not feature_enabled(service.group, feature, manager) or not command_enabled(service.group, feature, action))):
        return await send("目标群未启用该功能。")
    uid = event.user_id
    if value == "我的头衔":
        return await send(f"群 {gid} · 当前头衔 {member.get('title') or '无'}")
    if kind == Services.Farm:
        from .farm import get_farm_runtime
        runtime = await get_farm_runtime()
        view = {"my_farm": "farm", "farm_plots": "plot_ids"}.get(action, action)
        result = await runtime.execute(view, "", bot_id=f"{event.self_id}:{gid}", platform="qq",
                                       user_id=uid, message_id=event.message_id, display_name=member.get("nickname", "群友"))
        return await send(MessageSegment.image(bytes(result)) if isinstance(result, (bytes, bytearray)) else MessageSegment.text(str(result)))
    if kind == Services.Schedule:
        rows = [f"{task_id} · {item['description']} · {item['schedule']}"
                for task_id, item in service._list_scheduler_tasks().items() if item.get("creator_user_id") == uid]
        return await send(MessageSegment.text("\n".join(rows) or "该群没有你的提醒。"))
    from .personal_center import collect_personal_center_data, render_personal_center, render_achievement_center
    name = member.get("card") or member.get("nickname") or str(uid)
    if kind == Services.Title:
        image = await asyncio.to_thread(render_achievement_center, user_id=uid, display_name=name)
        return await send(MessageSegment.image(image))
    receipt = None
    if value == "签到":
        from .sign_in import SignInUseCase
        now = datetime.now(BOT_TIMEZONE)
        if not service.group.db.has_sign_in(user_id=uid, sign_date=now.date().isoformat()):
            receipt = SignInUseCase().execute(db=service.group.db, group_id=gid, user_id=uid, now=now)
    data = await asyncio.to_thread(collect_personal_center_data, group=service.group, user_id=uid,
                                   display_name=name, sign_in_result=receipt)
    return await send(MessageSegment.image(await asyncio.to_thread(render_personal_center, data)))


_drafts = {}
_recent = {}
_achievements = {}


def _draft_entry_key(event):
    from src.support.authorization import scope
    return ":".join(map(str, scope(event)))


def _remember_draft(event, content, db):
    from src.support.authorization import scope
    key = scope(event)
    _drafts[key] = (monotonic() + 300, content)
    if db is not None and hasattr(db, "upsert_service_state_entry"):
        db.upsert_service_state_entry("local_interactions", "draft", _draft_entry_key(event), {
            "self_id": str(event.self_id),
            "group_id": int(getattr(event, "group_id", 0) or 0),
            "user_id": int(event.user_id),
            "content": content,
            "expires_at": time() + 300,
            "request_message_id": int(getattr(event, "message_id", 0) or 0),
        })


def _clear_draft(event, db):
    from src.support.authorization import scope
    _drafts.pop(scope(event), None)
    if db is not None and hasattr(db, "delete_service_state_entry"):
        db.delete_service_state_entry("local_interactions", "draft", _draft_entry_key(event))


def _load_draft(event, db):
    from src.support.authorization import scope
    key = scope(event)
    content = _current(_drafts, key)
    if content is not None or db is None or not hasattr(db, "get_service_state_entry"):
        return content
    row = db.get_service_state_entry("local_interactions", "draft", _draft_entry_key(event))
    if not isinstance(row, dict):
        return None
    try:
        if (
            str(row.get("self_id")) != str(event.self_id)
            or int(row.get("group_id") or 0) != int(getattr(event, "group_id", 0) or 0)
            or int(row.get("user_id") or 0) != int(event.user_id)
        ):
            _clear_draft(event, db)
            return None
        remaining = float(row.get("expires_at") or 0) - time()
        content = str(row.get("content") or "")
        if remaining <= 0 or not content:
            _clear_draft(event, db)
            return None
    except (TypeError, ValueError):
        _clear_draft(event, db)
        return None
    _drafts[key] = (monotonic() + remaining, content)
    return content


def peek_draft(db, *, self_id, group_id, user_id, limit=1):
    """只读列出当前成员仍有效的提醒待补充草稿，不恢复执行闭包。"""
    if not hasattr(db, "list_service_state_entries"):
        return []
    expected = f"{self_id}:{int(group_id or 0)}:{int(user_id or 0)}"
    now = time()
    result = []
    try:
        rows = db.list_service_state_entries("local_interactions", "draft")
    except Exception:
        return []
    for row in rows:
        if str(row.get("entry_key") or "") != expected:
            continue
        value = row.get("value") if isinstance(row, dict) else None
        if not isinstance(value, dict):
            continue
        try:
            if (
                str(value.get("self_id")) != str(self_id)
                or int(value.get("group_id") or 0) != int(group_id or 0)
                or int(value.get("user_id") or 0) != int(user_id or 0)
            ):
                continue
        except (TypeError, ValueError):
            continue
        content = str(value.get("content") or "").strip()
        try:
            remaining = float(value.get("expires_at") or 0) - now
        except (TypeError, ValueError):
            continue
        if not content or remaining <= 0:
            continue
        result.append({
            "kind": "reminder_draft",
            "subject": "提醒待补充",
            "preview": f"提醒内容「{content[:180]}」，等待本人补充提醒时间，尚未创建任务。",
            "expires_in": int(remaining),
            "request_message_id": int(value.get("request_message_id") or 0),
        })
        if len(result) >= max(1, int(limit or 1)):
            break
    return result


def remember_achievements(event, choices, receipt):
    from src.support.authorization import scope
    key = scope(event)
    if choices:
        mid = receipt.get("message_id") if isinstance(receipt, dict) else None
        _achievements[key] = (monotonic()+300, (tuple(choices), mid))
    else:
        _achievements.pop(key, None)



_HOUR = r"([零一二两三四五六七八九十\d]{1,3})(?:点|:|：)(半|\d{1,2}分?)?"
_TIME = re.compile(r"(今天|明天|后天|明晚|明早|每天|每周[一二三四五六日天])?(上午|下午|晚上|早上|中午)?" + _HOUR)


def reminder_time(text, *, previous=None, now=None):
    parsed = _TIME.fullmatch(text.strip())
    if not parsed:
        return None
    now = now or datetime.now(BOT_TIMEZONE)
    day, period, number, minutes = parsed.groups()
    if not day and not previous:
        return None
    digits = "零一二三四五六七八九"
    number = number.replace("两", "二")
    if number.isdigit():
        hour = int(number)
    elif "十" in number:
        left, _, right = number.partition("十")
        if len(left) > 1 or len(right) > 1 or "十" in right or any(x not in digits for x in left + right):
            return None
        hour = (digits.index(left) if left else 1)*10 + (digits.index(right) if right else 0)
    elif len(number) == 1:
        hour = digits.index(number)
    else:
        return None
    minute = 30 if minutes == "半" else int((minutes or "0").rstrip("分"))
    if previous and not period and not day:
        if int(previous["time"].split()[-1].split(":")[0]) >= 12:
            period = "下午"
    if (period in {"晚上", "下午", "中午"} or day == "明晚") and hour < 12:
        hour += 12
    if not (0 <= hour < 24 and 0 <= minute < 60):
        return None
    value = f"{hour:02}:{minute:02}"
    if not day:
        prefix = previous["time"].rpartition(" ")[0]
        return dict(time=(prefix + " " + value).strip(), task_type=previous["task_type"])
    if day == "每天":
        return dict(time=value, task_type="daily")
    if day.startswith("每周"):
        weekday = "一二三四五六日".index(day[-1].replace("天", "日"))
        return dict(time=f"{weekday} {value}", task_type="weekly")
    date = now.date() + timedelta(days={"今天": 0, "后天": 2}.get(day, 1))
    return dict(time=f"{date} {value}", task_type="once")


def _recent_task_payload(event, task_id, expires_at):
    return {
        "self_id": str(getattr(event, "self_id", "")),
        "group_id": int(getattr(event, "group_id", 0) or 0),
        "user_id": int(getattr(event, "user_id", 0) or 0),
        "task_id": str(task_id),
        "expires_at": float(expires_at),
    }


def remember_task(event, task_id, db=None):
    from src.support.authorization import scope
    expires_at = time() + 300
    _recent[scope(event)] = (monotonic() + 300, task_id)
    if db is not None and hasattr(db, "upsert_service_state_entry"):
        try:
            db.upsert_service_state_entry(
                "local_interactions",
                "recent_task",
                _draft_entry_key(event),
                _recent_task_payload(event, task_id, expires_at),
            )
        except Exception:
            pass


def forget_task(event, db=None):
    from src.support.authorization import scope
    _recent.pop(scope(event), None)
    if db is not None and hasattr(db, "delete_service_state_entry"):
        try:
            db.delete_service_state_entry(
                "local_interactions",
                "recent_task",
                _draft_entry_key(event),
            )
        except Exception:
            pass


def _current(table, key):
    row = table.get(key)
    if row and row[0] > monotonic():
        return row[1]
    table.pop(key, None)
    return None


def _current_recent_task(event, db):
    from src.support.authorization import scope
    key = scope(event)
    task_id = _current(_recent, key)
    if task_id or db is None or not hasattr(db, "get_service_state_entry"):
        return task_id
    try:
        row = db.get_service_state_entry(
            "local_interactions",
            "recent_task",
            _draft_entry_key(event),
        )
    except Exception:
        return None
    if not isinstance(row, dict):
        return None
    if (
        str(row.get("self_id")) != str(getattr(event, "self_id", ""))
        or int(row.get("group_id") or 0) != int(getattr(event, "group_id", 0) or 0)
        or int(row.get("user_id") or 0) != int(getattr(event, "user_id", 0) or 0)
    ):
        return None
    expires_at = float(row.get("expires_at") or 0)
    task_id = str(row.get("task_id") or "")
    if not task_id or expires_at <= time():
        if hasattr(db, "delete_service_state_entry"):
            try:
                db.delete_service_state_entry(
                    "local_interactions",
                    "recent_task",
                    _draft_entry_key(event),
                )
            except Exception:
                pass
        return None
    _recent[key] = (monotonic() + max(1, int(expires_at - time())), task_id)
    return task_id


async def reminder_turn(manager, bot, event, matcher, stop_guard, text, group):
    from src.support.authorization import candidates, scope
    from src.support.core import tool_registry
    key = scope(event)
    db = getattr(group, "db", None)
    pending = candidates(event)
    if text.startswith(("改", "换成", "只画")):
        if len(pending) > 1:
            stop_guard.stop_propagation()
            await group.send_msg("请引用要修改的预演。")
            return True
        if pending and pending[0][1].revise:
            result = await pending[0][1].revise(event, text)
            if result is not None:
                stop_guard.stop_propagation()
                if not result.get("delivered"):
                    await group.send_msg(result["message"])
                return True
        return False
    if text in {"取消刚才那个", "删掉刚才的提醒", "取消刚才的提醒"}:
        if pending or not (task_id := _current_recent_task(event, db)):
            return False
        tool = "manage_reminder"
        args = {"operation": "delete", "task_id": task_id}
    else:
        draft = _load_draft(event, db)
        if draft and text in {"算了", "取消", "退出"} and not pending:
            _clear_draft(event, db)
            stop_guard.stop_propagation()
            await group.send_msg("已放弃未完成的提醒。")
            return True
        if draft and (when := reminder_time(text)):
            content = draft
        else:
            head, sep, tail = text.partition("提醒我")
            if not sep or not tail.strip() or head and not reminder_time(head):
                return False
            content, when = tail.strip(), reminder_time(head)
        if not when:
            if _TIME.search(content):
                return False
            _remember_draft(event, content, db)
            stop_guard.stop_propagation()
            await group.send_msg("什么时候提醒你？")
            return True
        tool = "create_reminder"
        args = dict(message=content, **when)
        _clear_draft(event, db)
    stop_guard.stop_propagation()
    result = await tool_registry.execute_tool(tool, args, {
        "service_manager": manager, "bot": bot, "event": event, "matcher": matcher, "message": text,
        "self_id": event.self_id, "user_id": event.user_id, "group_id": event.group_id, "message_id": event.message_id,
    })
    if not result.get("delivered"):
        await group.send_msg(result["message"])
    return True


async def _group_request(manager, bot, event, matcher, stop_guard, submission):
    from .registry import run_service
    from .feature_hierarchy import resolve_entry, set_entry_enabled, send_entry_help
    from .natural_commands import dispatch
    value = submission.text
    if re.fullmatch(
        r"(?:雪豹[,， ]*)?(?:"
        r"(?:这次|本次)(?:回复|回答)?(?:请|要)?(?:简短|简短点|简洁点|短一点)(?:回复|回答)?|"
        r"今天(?:先)?(?:别|不要|别给我|不要给我)发图"
        r")[。！!]?",
        value,
    ):
        from ._memory.runtime import record_temporary_preference

        group = manager.get_group(event.group_id, self_id=event.self_id)
        recorded = record_temporary_preference(
            value,
            {
                "self_id": event.self_id,
                "group_id": event.group_id,
                "user_id": event.user_id,
                "group_db": getattr(group, "db", None),
            },
        )
        if recorded:
            stop_guard.stop_propagation()
            await group.send_msg(recorded["message"])
            return True
    if "海龟汤" in value and re.search("缺少信息|逻辑不通|有问题|重复了|复核|隔离|恢复海龟汤题目", value):
        from src.vendors.nonebot_plugin_sp.question_bank import review
        if await review(manager, event, stop_guard, value):
            return True
    if ("共用称呼" in value or "共用偏好" in value or "都叫我" in value or "都记得" in value
            or value.startswith(("暂停", "恢复", "忘记", "清空", "禁止再记住", "不再学习", "不要再记住", "取消本群", "撤销本群"))):
        from ._memory.controls import control
        if await control(manager, event, stop_guard, value):
            return True
    if "表情" in value or "收藏我的图片" in value or "别给我发" in value or "不要再给我发" in value:
        from ._meme_library.automatic import control
        if await control(manager, event, stop_guard, value):
            return True
    request = submission.request
    if request and request.command == "识别图片" and (event.reply or any(s.type == "image" for s in event.get_message())):
        return False
    if not value and not request:
        return False
    if not request and re.match(r"^(?:雪豹[，, ]*)?(?:请|帮我|麻烦)*(?:看看|查看|查询|查一下|看一下)(?:删除|取消|清空|开启|关闭|关掉|报名|恢复|重置)", event.get_message().extract_plain_text().strip()):
        return False
    change = re.fullmatch(r"(打开|开启|恢复|关闭|关掉)(.{1,20})", value)
    daily_cloud = re.fullmatch(r"(每天.{1,12}?)(?:自动)?(?:发|发送|推送)(?:一下|一份)?(?:本群|今日|今天的)?词云", value)
    study = re.fullmatch(r"(收集|提交|查看|看)?第?([一二三四五六1-6])个?学习周期(?:的)?(?:任务|记录)", value)
    participation = re.fullmatch(r"(?:把聊天模式)?(?:设置为|切换到|切换成|开启|改成|进入|恢复)(安静|自然)(?:聊天)?模式", value)
    help_match = re.fullmatch(r"(.{1,15})(?:怎么玩|怎么用|怎么操作)[?？]?", value)
    word = re.fullmatch(r"(?:我猜|我猜是|提交答案)[：: ]*([a-zA-Z]{4,12}|[\u4e00-\u9fff]{4})", value)
    from src.support.authorization import candidates, scope
    wear = re.fullmatch(r"(?:戴上|换上|佩戴)(.{1,16})", value)
    key = scope(event)
    page = _current(_achievements, key) if wear else None
    gid, sid = event.group_id, event.self_id
    group = None
    draft = _current(_drafts, key)
    if draft is None:
        try:
            candidate_group = manager.get_group(gid, self_id=sid)
            group = candidate_group
            draft = _load_draft(event, getattr(candidate_group, "db", None))
        except Exception:
            draft = None
    followup = (page or draft is not None or "提醒我" in value or value in {"取消刚才那个", "删掉刚才的提醒", "取消刚才的提醒"}
                or value.startswith(("改", "换成", "只画")) and candidates(event))
    if not (request or daily_cloud or study or participation or followup or change or help_match or word or value in _LOOKUP or value in {"撤回这条", "撤回这条消息", "给个提示", "结束这局猜词"}):
        return False
    if group is None:
        group = manager.get_group(gid, self_id=sid)
    ai = await manager.get_service(gid, Services.AI, self_id=sid)

    async def execute(kind, action, arg=None):
        stop_guard.stop_propagation()
        kwargs = {} if arg is None else {"arg": Message(MessageSegment.text(arg))}
        await run_service(group_id=gid, service_enum=kind, action=action, event=event,
                          bot=bot, matcher=matcher, _manager=manager, **kwargs)
        return True

    if change and change[1] != "关闭" and change[1] != "关掉":
        if change[2].lower() in {"ai", "ai服务", "雪豹", "ai助手"} and not ai.enabled:
            return await execute(Services.AI, "enable_service")
        if change[2] in {"工具", "工具调用"} and ai.enabled and not ai.tools_enable:
            return await execute(Services.AI, "toggle_tools")
    if not ai.enabled or not ai.tools_enable:
        return False
    if daily_cloud:
        when = reminder_time(daily_cloud[1])
        if not when:
            stop_guard.stop_propagation()
            await group.send_msg("请指定每天发送词云的时间，例如每天晚上八点发词云。")
            return True
        return await execute(Services.Wordcloud, "daily_schedule_enable", when["time"])
    if participation:
        if ai.participation_mode == ("quiet" if participation[1] == "安静" else "natural"):
            stop_guard.stop_propagation()
            await group.send_msg(f"当前已是{participation[1]}模式。")
            return True
        return await execute(Services.AI, "toggle_group_mode")
    if study:
        action = "collect_task" if study[1] in {"收集", "提交"} else "view_task"
        return await execute(Services.Reminder, action, study[2])
    if page:
        from .menu_navigation import menu_choice
        titles, receipt = page
        reply = getattr(event, "reply", None)
        if reply and receipt != reply.message_id:
            return False
        index = menu_choice(wear[1], titles)
        if index.isdigit() and 0 < int(index) <= len(titles):
            return await execute(Services.Title, "equip_achievement", titles[int(index)-1])
    if followup and await reminder_turn(manager, bot, event, matcher, stop_guard, value, group):
        return True
    if value in _LOOKUP:
        return await execute(*_LOOKUP[value])
    if value in {"撤回这条", "撤回这条消息"} and event.reply:
        from .operations import recall
        stop_guard.stop_propagation()
        await recall(group, event)
        return True
    if word or value in {"给个提示", "结束这局猜词"}:
        from .wordle import CHINESE_MODE, ENGLISH_MODE
        service = await manager.get_service(gid, Services.Wordle, self_id=sid)
        modes = [(CHINESE_MODE, "chinese_wordle"), (ENGLISH_MODE, "english_wordle")]
        if word:
            modes = [modes[int(word[1].isascii())]]
        active = [action for mode, action in modes if service.store.load(gid, mode)]
        if len(active) == 1:
            return await execute(Services.Wordle, active[0], word[1] if word else "提示" if value == "给个提示" else "结束")
        if len(active) > 1:
            stop_guard.stop_propagation()
            await group.send_msg("你指的是汉字还是英语猜词？")
            return True
        return False
    if change and change[2] in _SWITCHES:
        action, field = _SWITCHES[change[2]]
        if field == "thinking_enable" and getattr(ai, field) == "auto":
            stop_guard.stop_propagation()
            await run_service(group_id=gid, service_enum=Services.AI, action=action, event=event, bot=bot,
                              matcher=matcher, _manager=manager, _desired=change[1] in {"开启", "打开", "恢复"})
            return True
        if bool(getattr(ai, field)) == (change[1] in {"关闭", "关掉"}):
            return await execute(Services.AI, action)
        stop_guard.stop_propagation()
        await group.send_msg("已经是目标状态。")
        return True
    if request:
        return await dispatch(manager, bot, event, matcher, group, request,
                             on_match=stop_guard.stop_propagation)
    if not change and not help_match:
        return False
    entry = resolve_entry(change[2] if change else help_match[1], manager)
    if not entry:
        return False
    stop_guard.stop_propagation()
    if help_match:
        await send_entry_help(manager, group, event, entry)
    elif change[1] == "打开":
        from .menu_navigation import open_service_navigation
        await open_service_navigation(manager, event, matcher, entry.feature.service if entry.feature else entry.category, detach=True)
    else:
        _, message = await set_entry_enabled(manager, group, event, entry, change[1] in {"开启", "恢复"})
        await group.send_msg(message)
    return True


async def group_request(manager, bot, event, matcher, *, submission=None):
    submission = submission or message_request(event, resolve_commands=hasattr(manager, "_service_classes"))
    stop_guard = _StopOnce(matcher)
    handled = await _group_request(manager, bot, event, matcher, stop_guard, submission)
    if handled:
        stop_guard.stop_propagation()
    return handled


async def submit_request(
    manager,
    bot,
    event,
    matcher,
    *,
    submission=None,
    law_sender=None,
    private_manager_getter=None,
):
    """单条消息的统一提交入口：只分类一次，只停止一次传播。"""
    if getattr(event, "user_id", None) == getattr(event, "self_id", None):
        return False
    submission = submission or message_request(event, resolve_commands=hasattr(manager, "_service_classes"))
    stop_guard = _StopOnce(matcher)
    is_group = isinstance(event, GroupMessageEvent) or (
        not isinstance(event, PrivateMessageEvent) and getattr(event, "group_id", None) is not None
    )
    document = law_document(submission.text)
    if document:
        if is_group:
            ai = await manager.get_service(event.group_id, Services.AI, self_id=event.self_id)
            if not ai.enabled or not ai.tools_enable:
                return False
        if law_sender is None:
            return False
        stop_guard.stop_propagation()
        await law_sender(matcher, bot, event, document)
        return True
    if is_group:
        handled = await _group_request(manager, bot, event, matcher, stop_guard, submission)
    else:
        setting = private_setting(submission.text)
        if setting:
            if private_manager_getter is None:
                from src.app import get_private_ai_manager as private_manager_getter
            assistant = private_manager_getter().get_private_server(event.user_id, event.self_id)
            stop_guard.stop_propagation()
            await change_private_setting(bot, event, assistant, setting)
            return True
        handled = await private_request(manager, bot, event, submission=submission)
    if handled:
        stop_guard.stop_propagation()
    return handled


def law_document(value):
    text = value.lower().replace(" ", "")
    text = re.sub(r"^(?:发给我|发一下|发|来一份|给一份)(?:一份|一下)?", "", text)
    return {
        "群规原文": "laws", "群规全文": "laws", "完整群规": "laws", "完整的群规": "laws",
        "整份群规": "laws", "群规完整版": "laws", "群规的全文": "laws",
        "简明群规": "brief", "群规简明版": "brief", "简明版群规": "brief",
        "群规faq全文": "faq", "群规faq原文": "faq", "faq原文": "faq", "faq全文": "faq",
    }.get(text)


def private_setting(text):
    if text in {"开启语音", "语音开关", "打开语音", "关闭语音", "关掉语音",
                "开启语音回复", "关闭语音回复", "切换到文字回复", "切换到语音回复"}:
        return "voice_enable", None if text == "语音开关" else not (text.startswith("关") or "文字" in text)
    if text in {"重置对话", "重置私聊对话"}:
        return "clear", None
    match = re.fullmatch(r"(?:把你的|把|设置|修改|更改)?小名(?:改成|换成|设为|叫|是|[ ：:])+(.+)", text)
    if match and match[1].strip():
        return "nickname", match[1].strip()


async def change_private_setting(bot, event, assistant, setting):
    from src.support.authorization import offer, send
    if event.user_id in assistant.black_list:
        return
    field, value = setting
    before = getattr(assistant, field, None)
    if field == "clear":
        subject, preview = "重置私聊对话", "清空当前私聊的对话上下文。"
    else:
        if field == "voice_enable":
            value = not before if value is None else value
            subject, preview = "私聊回复方式", "切换为语音回复" if value else "切换为文字回复"
        else:
            subject, preview = "私聊小名", f"「{before or '无'}」→「{value}」"
        if before == value:
            return await send(bot, event, "当前已是该设置。")

    async def execute():
        if event.user_id in assistant.black_list or getattr(assistant, field, None) != before:
            return {"message": "状态已变化，未修改。"}
        if field == "clear":
            await assistant.clear_conversation()
            return
        setattr(assistant, field, value)
        return {"message": f"已更新{subject}。"}

    return await offer(bot, event, subject, preview, execute)
