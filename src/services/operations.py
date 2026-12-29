"""服务入口与专用工具共用的操作边界。仅公开显式列出的业务。"""

import inspect
import re

from nonebot.adapters.onebot.v11 import Message, MessageSegment
from nonebot.permission import Permission
from nonebot.rule import Rule

from src.support.authorization import offer
from .natural_commands import SERVICE_PAGES, interpret, is_functional_request
from .command_arguments import COMMUNITY_ADMIN

PROPOSAL_FIELDS = {"action_type": "类型", "target": "目标", "content": "内容", "reason": "理由", "duration_seconds": "时长（秒）"}

QUERY = set("查看议题 声望 群管理 好感度 个人中心 雪豹成就 查看定时任务 词云每日定时发送状态 查看限频 表情包列表 表情包搜索 表情包详情 表情库 表情库搜索 提醒状态 任务查看 Suno额度 我的农场 农场地块 农场详述 种子商店 我的种子 我的作物 农场帮助 B话榜 看看B话 我的活动".split())
QUERY.update(prefix + item for item in ("词云", "B话榜") for prefix in ("今日", "昨日", "本周", "上周", "本月", "上月", "年度", "历史"))
INSTANT = set("说 签到 塔罗牌 今日运势 塔罗牌解读 塔罗占卜 表情库发送 表情包 随机表情包 识别图片 B站搜索 B站下载 写歌词 支持换届 支持结束争议".split())
# 生成或处理音频后必然尝试写入群文件的操作由业务方法在最终提交点复用 offer 预演，
# 避免分发层重复确认，也允许方法先核实音频源等条件。
SELF_CONFIRMING_PUBLIC_FILE_COMMANDS = {"生成音乐", "生成纯音乐", "扒谱"}
PLAY = set("雪豹杀 24点 海龟汤 谁是卧底 报名卧底 开始卧底 逻辑Bingo 汉字Wordle 英语Wordle 农场".split())
PERSONAL = set("设置头衔 佩戴成就 卸下成就 佩戴声望头衔 我要参加 报名活动 问题解决 日志 任务收集 目标".split())
PUBLIC = set("整理文件 删除重名文件 修改文件服务背景 设置欢迎内容 设置入群答案 创建活动申请 审批活动 发起活动 通过活动 发起议题 竞选管理员 管理员禁言 管理员放逐 设置头衔等级门槛 重置点赞列表 自动表情回复 自动点赞 设置词云形状 删除词云形状 开启词云每日定时发送 关闭词云每日定时发送 重置对话 语音开关 BGM开关 聊天模式 工具开关 思考模式 限频开关 设置限频 拉黑 解除黑名单 表情库添加 表情库删除 设置好感度 绑定提醒用户 下载歌曲 结束卧底".split())
ADMIN = PUBLIC - set("创建活动申请 发起议题 竞选管理员 结束卧底 下载歌曲".split())
# 这些动作在得到最终参数、库存、房间或真实任务后再预演。
SPECIAL = set("添加定时消息 删除定时任务 切换定时任务 生成图片 开通农场 购买种子 播种 收获 清理枯株 出售作物 开垦农场 土地升级".split())
TOOLS = {
    "bison_subscribe": "添加订阅", "bison_unsubscribe": "取消订阅",
    "multincm_upload_song": "上传歌曲到群文件", "update_long_term_memory": "修改记忆",
    "forget_long_term_memory": "删除记忆", "create_reminder": "创建提醒",
    "schedule_tool_call": "创建定时任务", "cancel_scheduled_tool_job": "删除定时任务",
    "manage_reminder": "调整定时任务", "generate_image": "生成图片",
}
TOOL_ADMIN = {"bison_subscribe", "bison_unsubscribe"}
BOUND = {
    "generate_image": "生成图片", "describe_image": "识别图片", "start_logic_bingo": "逻辑Bingo",
    "start_who_is_spy": "谁是卧底", "start_werewolf_game": "雪豹杀", "start_math24_game": "24点",
    "start_turtle_soup": "海龟汤", "play_turtle_soup": "海龟汤", "start_chinese_wordle": "汉字Wordle", "start_english_wordle": "英语Wordle",
    "create_reminder": "添加定时消息", "list_reminders": "查看定时任务", "schedule_tool_call": "添加定时消息",
    "cancel_scheduled_tool_job": "删除定时任务", "multincm_upload_song": "下载歌曲",
    "draw_tarot_card": "塔罗牌", "tarot_fortune": "今日运势", "tarot_reading": "塔罗牌解读",
    "audio2midi_transcribe": "扒谱", "suno_generate_music": "生成音乐", "suno_generate_lyrics": "写歌词",
    "list_memes": "表情包列表", "search_memes": "表情包搜索", "generate_meme": "表情包", "send_meme": "表情库发送",
}


def category(cmd, action="", arg=""):
    if action in {"enable_service", "disable_service"}:
        return 6
    if cmd in SELF_CONFIRMING_PUBLIC_FILE_COMMANDS:
        return 6
    if cmd in QUERY or action == "service_entry":
        return 1
    if cmd in INSTANT or cmd in SERVICE_PAGES:
        return 2
    if cmd in PLAY:
        return 6 if re.fullmatch(r"(?:强制)?(?:结束|放弃|终止|结束游戏|结束整局)", arg) else 3
    if cmd in PERSONAL or cmd in {"添加定时消息", "切换定时任务", "删除定时任务", "开通农场"}:
        return 4
    if cmd in SPECIAL:
        return 5
    return 6 if cmd in PUBLIC else 7


def functional(text):
    return is_functional_request(text)


def discussion(text):
    return bool(re.search(r"^(?:雪豹[，, ]*)?(?:他说|她说|他要|她要|有人说|如果|假如|比如|举个例子|听说)|(?:不要|别再|先不|先别|不用|不想|只是问问|怎么|如何|多少钱|多少积分|会怎样|会不会|要是|假设)", text.strip()))


async def admin(group, event, *, community=False):
    if not event or not getattr(event, "group_id", None):
        return False
    try:
        info = await group.get_group_member_info(event.user_id)
    except Exception:
        return False
    if info.get("role") in {"owner", "admin"}:
        return True
    if community:
        from .community_governance import is_effective_community_admin
        return is_effective_community_admin(group, event.user_id)
    return False


async def check_native(meta, bot, event):
    for name, cls in (("permission", Permission), ("rule", Rule)):
        raw = meta.get(name)
        if raw:
            check = raw if isinstance(raw, cls) else cls(raw)
            if not bot or not event:
                return False
            if not await check(bot, event, *([{}] if name == "rule" else [])):
                return False
    return True


def normalize_command_result(result, deliveries=None):
    """统一原生服务命令的业务结果与真实发送记录，不能把已发送结果误判成失败。"""
    delivered = bool(deliveries)
    if isinstance(result, dict):
        if "success" in result:
            return result
        if "status" in result:
            if result.get("status"):
                message = str(result.get("message") or "")
                if message in {"", "matcher_flow_finished"}:
                    message = "原业务已执行并发送结果。" if delivered else "原业务已执行完成。"
                return {"success": True, "terminal": True, "delivered": delivered, "message": message}
            return {
                "success": False,
                "terminal": True,
                "delivered": delivered,
                "message": str(result.get("error") or "操作未完成。"),
            }
    if delivered:
        return {"success": True, "terminal": True, "delivered": True, "message": "原业务已执行并发送结果。"}
    return {"success": False, "terminal": True, "message": "已交由原业务处理，以实际回复为准，不能声称已完成。"}


async def invoke_command(manager, service_type, action, arguments, context):
    from .registry import run_service, _resolve_service_action_meta
    from .command_arguments import allows_empty, inspect_argument, resolve_member_argument
    event = context.get("event")
    scheduled = bool(context.get("_scheduled_job_id"))
    if not event and not scheduled:
        return {"success": False, "message": "缺少真实消息，无法执行。"}
    command = next((item for item in manager.get_service_commands(service_type) if item.handler_name == action), None)
    if not command or category(command.cmd, action) == 7:
        return {"success": False, "message": "这个操作仅可在专用入口办理。"}
    method = getattr(manager._service_classes[service_type], action)
    meta = _resolve_service_action_meta(manager._service_classes[service_type], action, method)
    if not meta or not meta.get("visible", True):
        return {"success": False, "message": "无可用入口。"}
    text = str(arguments.get("arg_text") or "").strip()
    source = context.get("message") or ""
    if not scheduled and hasattr(event, "get_message"):
        source = event.get_message().extract_plain_text().strip() or source
    if scheduled:
        intent = None
    elif "_request" in context:
        intent = context["_request"]
    else:
        intent = interpret(source, addressed=True)
    if intent and intent.command == command.cmd:
        if intent.tool:
            from src.support.core import tool_registry
            payload = {"action": intent.argument} if intent.argument else {}
            return await tool_registry.execute_tool(intent.tool, payload, {**context, "service_manager": manager})
        text = text or intent.argument
    if category(command.cmd, action) in {3, 4, 5, 6} or command.cmd == "签到":
        if (discussion(source) or
                command.cmd == "签到" and re.search(r"看|查|签过|签到[了吗没]|能否|是否", source)):
            return {"success": False, "message": "仅讨论或询问，未执行操作。"}
    if scheduled:
        from ._schedule.capabilities import get_tool_schedule_capability
        if category(command.cmd, action) != 1 or not get_tool_schedule_capability(context["_scheduled_target"])["enabled"]:
            return {"success": False, "message": "不可定时执行。"}
        from types import SimpleNamespace
        event = SimpleNamespace(**{key: context.get(key) for key in ("user_id", "self_id", "group_id", "message_id")}, reply=None, get_message=Message)
    kwargs = {"event": event, "bot": context.get("bot"), "matcher": context.get("matcher")}
    if not kwargs["matcher"]:
        from nonebot.matcher import current_matcher
        kwargs["matcher"] = current_matcher.get(None)
    if action.startswith("toggle_"):
        if intent and intent.command == command.cmd and intent.desired is not None:
            kwargs["_desired"] = intent.desired
        elif isinstance(arguments.get("desired"), bool):
            kwargs["_desired"] = arguments["desired"]
    proposal = {}
    if action == "start_topic_vote":
        proposal = {key: arguments[key] for key in PROPOSAL_FIELDS if arguments.get(key)}
        kwargs.update(proposal)
    if command.cmd in {"创建活动申请", "发起活动"}:
        fields = arguments.get("activity") or {}
        kwargs["fields"] = {key: str(value).strip() for key, value in fields.items() if value}
    if "arg" in inspect.signature(method).parameters:
        arg = Message(MessageSegment.text(text)) if text else Message()
        for seg in event.get_message():
            if seg.type in {"image", "record", "video", "file", "forward", "at"} and str(seg.data.get("qq")) != str(event.self_id):
                arg.append(seg)
        cmd = command.cmd
        if cmd == "表情库添加" and not any(seg.type == "image" for seg in arg):
            for url in (context.get("image_registry") or {}).values():
                if isinstance(url, str) and url:
                    arg.append(MessageSegment.image(url))
                    break
        try:
            arg = resolve_member_argument(cmd, arg, event)
        except ValueError as error:
            return {"success": False, "message": str(error)}
        text = arg.extract_plain_text().strip()
        optional = allows_empty(cmd, event, arg) or proposal
        if inspect_argument(command, text) == "invalid" or (not text and command.need_arg and not optional):
            return {"success": False, "message": f"请补充或核对{command.cmd}的参数。{command.desc}"}
        kwargs["arg"] = arg
    result = await run_service(group_id=event.group_id, service_enum=service_type, action=action, _manager=manager, **kwargs)
    from src.support.tool_delivery import current_deliveries
    return normalize_command_result(result, current_deliveries())


async def register_preview(service, event, meta, action, kwargs, execute):
    cmd = meta["cmd"]
    raw_arg = kwargs.get("arg", "")
    arg = raw_arg.extract_plain_text().strip() if cmd == "表情库添加" and isinstance(raw_arg, Message) else str(raw_arg).strip()
    if cmd == "表情库添加" and isinstance(raw_arg, Message) and any(seg.type == "image" for seg in raw_arg):
        arg = (arg + " [图片]").strip()
    risk = category(cmd, action, arg)
    if cmd == "结束卧底":
        from .who_is_spy import get_spy_manager
        rooms = get_spy_manager()
        room = rooms.game_for(event.group_id) or rooms.lobby_for(event.group_id)
        if room is None or event.user_id != room.host_id:
            await service.group.send_msg("只有当前房间的发起者可以结束。")
            return {"status": False, "error": "not_host"}
        stop = execute

        async def execute():
            if (rooms.game_for(event.group_id) or rooms.lobby_for(event.group_id)) is not room:
                return {"message": "房间已变化，未结束新对局。"}
            return await stop()
    if cmd in {"汉字Wordle", "英语Wordle"} and risk == 6:
        from .wordle import CHINESE_MODE, ENGLISH_MODE
        mode = CHINESE_MODE if cmd == "汉字Wordle" else ENGLISH_MODE
        snapshot = service.store.load(event.group_id, mode)
        if not snapshot:
            return None
        end = execute

        async def execute():
            if service.store.load(event.group_id, mode) != snapshot:
                return {"message": "对局已变化，请重新确认。"}
            return await end()
    if (
        risk not in {4, 6}
        or cmd in SPECIAL
        or cmd in SELF_CONFIRMING_PUBLIC_FILE_COMMANDS
        or cmd in {"创建活动申请", "发起活动", "设置欢迎内容", "日志", "任务收集", "问题解决", "设置词云形状", "修改文件服务背景"}
    ):
        return None
    if action in {"enable_service", "disable_service"} and bool(service.enabled) == (action == "enable_service"):
        await service.group.send_msg("当前已是目标状态，无需变更。")
        return {"status": False, "error": "unchanged"}
    if action.startswith("toggle_"):
        from .local_interactions import _SWITCHES
        fields = {method: key for method, key in _SWITCHES.values()}
        fields["toggle_group_mode"] = "participation_mode"
        field = fields.get(action)
        if field:
            before = getattr(service, field)
            current = before == "natural" if field == "participation_mode" else bool(before)
            if field == "thinking_enable" and before == "auto":
                current = None
            if current is not None and kwargs.get("_desired") == current:
                await service.group.send_msg("当前已是目标状态，无需变更。")
                return {"status": False, "error": "unchanged"}
            after = ("安静" if before == "natural" else "自然") if field == "participation_mode" else ("关闭" if before else "开启")
            if field == "thinking_enable" and current is None:
                after = "开启" if kwargs.get("_desired", True) else "关闭"
            arg = f"调整为{after}"
            apply = execute

            async def execute():
                if getattr(service, field) != before:
                    return {"message": "设置已变化，未反向切换。"}
                return await apply()

    if cmd == "开启词云每日定时发送":
        arg = arg or service.daily_schedule_time or "22:00"
        if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", arg):
            await service.group.send_msg("请填写有效的发送时间，例如 20:00。")
            return {"status": False, "error": "invalid_time"}
        if service.daily_schedule_enabled and service.daily_schedule_time == arg:
            await service.group.send_msg(f"已设置每天 {arg} 发送词云。")
            return {"status": False, "error": "unchanged"}
        kwargs["arg"] = Message(MessageSegment.text(arg))
    if cmd == "删除重名文件":
        files = await service.duplicate_files()
        if not files:
            await service.group.send_msg("群友作品文件夹没有重名文件。")
            return {"status": False, "error": "unchanged"}
        kwargs["expected"] = files
        arg = f"群友作品中按文件名重复的 {len(files)} 项（未比对内容）\n" + "\n".join(f"{name} · {fid}" for fid, name in files)
    if cmd in {"设置头衔", "佩戴成就", "卸下成就", "佩戴声望头衔"}:
        from src.support.reputation import adapt_group_title, reputation_title, strip_reputation_badge
        from src.support.achievements import achievement_by_title, has_achievement

        async def title_change():
            if (await service.group.get_group_member_info(event.self_id)).get("role") != "owner":
                return None
            info = await service.group.get_group_member_info(event.user_id)
            current = info.get("title") or ""
            honor = service.group.db.get_balance(user_id=event.user_id, currency="honor")
            if cmd == "佩戴声望头衔":
                return (current, reputation_title(honor)) if honor >= 5 else None
            if cmd == "卸下成就":
                return (current, "") if achievement_by_title(strip_reputation_badge(current)) else None
            title = strip_reputation_badge(kwargs["arg"].extract_plain_text())
            achievement = achievement_by_title(title)
            if not title or cmd == "佩戴成就" and not achievement:
                return None
            if achievement and not has_achievement(event.user_id, achievement.achievement_id):
                return None
            if cmd == "佩戴成就":
                title = achievement.title
            return current, adapt_group_title(title, honor)[0]

        change = await title_change()
        if not change:
            await service.group.send_msg("无法更换头衔，请检查雪豹群主权限、已解锁成就和声望条件。")
            return {"status": False, "error": "title_unavailable"}
        arg = f"当前头衔「{change[0] or '无'}」→「{change[1] or '无'}」"
        apply_title = execute

        async def execute():
            if await title_change() != change:
                return {"message": "头衔、声望或资格已变化，请重新确认。"}
            return await apply_title()
    if action == "start_topic_vote":
        arg = "\n".join([arg, *(f"{label} · {kwargs[key]}" for key, label in PROPOSAL_FIELDS.items() if kwargs.get(key))])
    target = f"群 {event.group_id} · 操作者 {event.user_id}"
    reply_id = getattr(getattr(event, "reply", None), "message_id", None)
    if reply_id:
        target += f" · 引用消息 {reply_id}"
    return await offer(service.group, event, cmd, f"{target}\n{meta.get('desc') or cmd}\n{arg}".strip(), execute)


async def recall(group, event):
    reply = event.reply
    if not reply:
        return await group.send_msg("请引用需要撤回的消息。")
    author = getattr(reply.sender, "user_id", None)
    owned = author == event.user_id
    if author == event.self_id:
        owned = any(seg.type == "at" and str(seg.data.get("qq")) == str(event.user_id) for seg in reply.message)
    if not owned and not await admin(group, event):
        return await group.send_msg("仅可撤回自己的消息或给自己的雪豹回复。")

    async def execute():
        if not owned and not await admin(group, event):
            return {"message": "权限已变化，未撤回。"}
        await group.delete_msg(reply.message_id)

    return await offer(group, event, "撤回消息", f"群 {event.group_id} · 发送人 {author} · 消息 {reply.message_id}", execute)


def unsafe_arguments(name, args):
    protected = {"bot", "event", "matcher", "self_id", "user_id", "group_id", "sender",
                 "reply_text", "reply_message_id", "reply_message_obj", "message_id", "image_registry",
                 "video_registry", "service_manager", "ai_assistant", "member_role", "confirmed",
                 "confirm", "authorized", "creator_user_id", "permission", "role", "message"}
    if name in {"get_user_info", "describe_user_avatar"}:
        protected.discard("user_id")
    if name in {"get_image_generation_progress", "suno_get_generation_progress", "inspect_message_media"}:
        protected.discard("message_id")
    if name in {"create_reminder", "manage_reminder"}:
        protected.discard("message")
    return any(key in protected or key.startswith("_") for key in args)


async def guard_tool(registry, tool, args, context, *, approved=False):
    from src.support.core import service_bridge, Services
    from .feature_catalog import feature_for_action
    from .feature_hierarchy import command_enabled
    name = tool.name
    manager, gid = context.get("service_manager"), context.get("group_id")
    event = context.get("event")
    if unsafe_arguments(name, args) and name not in {"start_turtle_soup", "plan_farm", "query_farm"}:
        return {"success": False, "message": "参数包含受保护的身份或授权字段。"}
    if event:
        # 标准私聊事件没有 group_id 字段；显式按 0 归一化，不能把群事件和私聊身份混用。
        event_group = int(getattr(event, "group_id", 0) or 0)
        context_group = int(context.get("group_id") or 0)
        mismatch = event_group != context_group or any(
            getattr(event, key, None) != context.get(key) for key in ("user_id", "self_id")
        )
        if mismatch:
            return {"success": False, "message": "消息来源与执行身份不一致。"}
    if context.get("_scheduled_job_id"):
        from ._schedule.capabilities import get_tool_schedule_capability
        if not get_tool_schedule_capability(name, tool=tool)["enabled"]:
            return {"success": False, "message": "该操作不允许定时执行。"}
        context["_scheduled_target"] = name
    meta = service_bridge._service_tools.get(name)
    if manager and gid and meta and hasattr(manager, "_service_classes"):
        from .registry import _resolve_service_action_meta, _check_action_permissions
        kind = Services(meta.service_type)
        service = await manager.get_service(gid, kind, self_id=context.get("self_id"))
        if not service.enabled:
            return {"success": False, "message": "本群未启用该服务。"}
        binding = BOUND.get(name)
        if binding:
            command = next((c for c in manager.get_service_commands(kind) if c.cmd == binding), None)
            if command:
                cls = manager._service_classes[kind]
                method = getattr(cls, command.handler_name)
                native = _resolve_service_action_meta(cls, command.handler_name, method)
                feature = feature_for_action(kind, command.handler_name)
                if (feature and not command_enabled(service.group, feature, command)) or not service.is_feature_enabled(command.handler_name, default=True):
                    return {"success": False, "message": "该功能已关闭。"}
                allowed, reason = await _check_action_permissions(service, action_meta=native, event=event)
                if not allowed or not await check_native(native, context.get("bot"), event):
                    return {"success": False, "message": reason or "不满足原生权限或条件。"}
        if hasattr(service, "check_service_availability"):
            ok, reason = await service.check_service_availability(action=meta.method_name, action_meta=None, event=event)
            if not ok:
                return {"success": False, "message": reason or "服务不可用。"}
    if name not in TOOLS:
        if name.startswith("start_") and discussion(context.get("message") or ""):
            return {"success": False, "message": "讨论或询问不会开局。"}
        return None
    if context.get("_scheduled_job_id") and name == "generate_image" and context.get("_authorized_cost") == tool.points_cost:
        return None
    if not event:
        if name == "generate_image" and context.get("group_db") and context["group_db"].get_balance(user_id=context["user_id"], currency="points") < tool.points_cost:
            return {"success": False, "message": "积分不足，未提交。"}
        return {"success": False, "message": "缺少本人原始消息，未执行。"}
    group = manager.get_group(gid, self_id=event.self_id) if manager and gid else context.get("bot")
    if not group or discussion(context.get("message") or ""):
        return {"success": False, "message": "没有明确执行委托。"}
    if name in TOOL_ADMIN and not await admin(group, event):
        import nonebot
        if str(event.user_id) not in nonebot.get_driver().config.superusers:
            return {"success": False, "message": "需要订阅管理权限。"}
    if approved:
        return None
    import copy
    frozen = copy.deepcopy(args)
    preview = f"群 {gid} · 用户 {event.user_id}\n" if gid else "本人私聊\n"
    labels = {"time": "时间", "message": "内容", "prompt": "画面", "task_type": "周期", "operation": "操作",
              "task_id": "任务", "platform": "平台", "target": "目标", "cats": "分类", "tags": "标签",
              "price": "每次积分", "max_runs": "次数上限", "budget": "积分上限", "expires": "截止时间",
              "tool_name": "定时业务", "tool_arguments": "执行内容"}
    values = {"daily": "每天", "weekly": "每周", "once": "单次", "delete": "删除", "pause": "暂停", "resume": "恢复"}
    preview += "\n".join(f"{labels.get(k, k)} · {values.get(v, v) if k in ('task_type', 'operation') and isinstance(v, str) else v}"
                         for k, v in frozen.items() if v is not None)
    task_snapshot = None
    if name in {"manage_reminder", "cancel_scheduled_tool_job"}:
        schedule = await manager.get_service(gid, Services.Schedule, self_id=event.self_id)
        task_id = args.get("task_id") or args.get("job_id")
        tasks = schedule._list_scheduler_tasks()
        if task_id not in tasks:
            task_id = f"scheduled_tool_{task_id}"
        task_snapshot = tasks.get(task_id)
        if not task_snapshot or not await schedule.can_manage(task_snapshot, event.user_id):
            return {"success": False, "message": "找不到有权管理的任务。"}
        preview += f"\n当前 {task_snapshot.get('description')} · {task_snapshot.get('schedule')}"
    count = 1
    if name == "generate_image":
        if not str(args.get("prompt") or "").strip():
            return {"success": False, "message": "缺少绘画内容。"}
        count = int(context.get("_image_count", 1))
        variants = copy.deepcopy(context.get("_image_variants") or [frozen])[:count]
        if len(variants) > 1:
            preview += "\n" + "\n".join(f"第 {i} 张 · {item}" for i, item in enumerate(variants[1:], 2))
        cost = count * tool.points_cost
        balance = group.db.get_balance(user_id=event.user_id, currency="points")
        if count < 1 or balance < cost:
            return {"success": False, "message": f"张数无效或积分不足，当前 {balance}，需要 {cost}。"}
        preview += f"\n共 {count} 张，由 {event.user_id} 支付 {cost} 积分，余额 {balance} → {balance-cost}。"
    if name == "schedule_tool_call":
        from ._schedule.capabilities import get_tool_schedule_capability
        target = args.get("tool_name")
        if not get_tool_schedule_capability(target)["enabled"]:
            return {"success": False, "message": "该业务禁止定时执行。"}
        if target == "generate_image":
            from ._schedule.capabilities import paid_terms
            terms = paid_terms(args)
            if not terms:
                return {"success": False, "message": "请明确每次费用、次数、总积分上限和截止时间。"}
            preview += f"\n付款人 {event.user_id}，每次 {terms['price']} 积分。"

    async def execute():
        if not getattr(tool, "name", None) or registry.get_tool(name) is not tool:
            return {"message": "工具状态已变化，请重新确认。"}
        if gid and manager and hasattr(manager, "_service_classes"):
            ai = await manager.get_service(gid, Services.AI, self_id=event.self_id)
            if not ai.enabled or not ai.tools_enable:
                return {"message": "工具已关闭，未执行。"}
        if task_snapshot and schedule._list_scheduler_tasks().get(task_id) != task_snapshot:
            return {"message": "任务已变化，请重新确认。"}
        if name == "generate_image" and tool.points_cost * count != cost:
            return {"message": "费用已变化，请重新确认。"}
        if name == "generate_image" and group.db.get_balance(user_id=event.user_id, currency="points") < cost:
            return {"message": "余额不足，未提交。"}
        for index in range(count):
            local = dict(context, _points_charges={}, _image_index=index, _tool_call_id="")
            item = variants[index % len(variants)] if name == "generate_image" else frozen
            result = await registry.execute_tool(name, item, local, _approved=True)
            if not result.get("success"):
                if index:
                    result["message"] = f"已受理 {index}/{count} 项。" + result.get("message", "")
                return result
        if name == "create_reminder" and (result.get("data") or {}).get("task_id"):
            from .local_interactions import remember_task
            remember_task(event, result["data"]["task_id"], getattr(group, "db", None))
        elif name == "manage_reminder" and args.get("operation") == "delete":
            from .local_interactions import forget_task
            forget_task(event, getattr(group, "db", None))
        return result

    async def revise(next_event, text):
        args = dict(frozen)
        local = dict(context, event=next_event, message_id=next_event.message_id, message=text)
        if name == "generate_image":
            match = re.fullmatch(r"(?:改成?|换成|只画)(?:画)?([一二两三四五六七八九十]|\d+)张", text)
            if not match:
                return None
            number = match[1].replace("两", "二")
            local["_image_count"] = int(number) if number.isdigit() else "零一二三四五六七八九十".index(number)
        elif name == "create_reminder":
            from .local_interactions import reminder_time
            value = re.sub(r"^(?:改成?|换成)", "", text)
            when = reminder_time(value, previous={"time": args["time"], "task_type": args.get("task_type", "once")})
            if not when:
                return None
            args.update(when)
        else:
            return None
        return await registry.execute_tool(name, args, local)

    return await offer(group, event, TOOLS[name], preview, execute, revise=revise if name in {"create_reminder", "generate_image"} else None)


async def catalog(context):
    from .feature_catalog import feature_for_action, feature_enabled
    from .feature_hierarchy import command_enabled
    from .registry import _check_action_permissions, _resolve_service_action_meta
    manager, event = context.get("service_manager"), context.get("event")
    if not manager or not getattr(event, "group_id", None):
        return
    group = manager.get_group(event.group_id, self_id=event.self_id)
    operator = await admin(group, event)
    for kind, cls in manager._service_classes.items():
        # 治理模块另有授权群和机器人群主资格限制。整个目录只核实一次。
        if hasattr(cls, "allowed_governance_group_ids"):
            governance = await manager.get_service(event.group_id, kind, self_id=event.self_id)
            if hasattr(governance, "check_service_availability"):
                available, _ = await governance.check_service_availability(action="service_entry", event=event)
                if not available:
                    continue
        for command in manager.get_service_commands(kind):
            action = command.handler_name
            if category(command.cmd, action) == 7:
                continue
            feature = feature_for_action(kind, action)
            if feature and not command.allow_when_disabled and (
                not feature_enabled(group, feature, manager) or not command_enabled(group, feature, action)
            ):
                continue
            meta = _resolve_service_action_meta(cls, action, getattr(cls, action))
            if not meta or not meta.get("visible", True):
                continue
            if command.cmd in ADMIN or meta.get("require_admin") or meta.get("require_owner"):
                if not operator and not (command.cmd in COMMUNITY_ADMIN and await admin(group, event, community=True)):
                    continue
                service = await manager.get_service(event.group_id, kind, self_id=event.self_id)
                allowed, _ = await _check_action_permissions(service, action_meta=meta, event=event)
                if not allowed:
                    continue
            if not await check_native(meta, context.get("bot"), event):
                continue
            yield kind, command, meta, feature


def register_operations():
    from src.support.core import ToolDefinition, tool_registry

    async def discover(args, context):
        from .command_arguments import example_for_command
        from ._ai.task_policy import _terms
        raw = str(args.get("query", "")).strip()
        intent = interpret(raw, addressed=True)
        words = _terms(raw)
        matches = []
        async for kind, command, meta, feature in catalog(context):
            name = command.cmd
            label = " ".join([name, *(meta.get("aliases") or ()), command.desc or "", feature.title if feature else ""]).lower()
            score = sum(5 if key in name.lower() else 2 if key in label else 0 for key in words)
            if intent and intent.command == name:
                score += 100
            elif raw.lower() == name.lower():
                score += 80
            elif raw.lower() in {alias.lower() for alias in meta.get("aliases") or ()}:
                score += 40
            if not score:
                continue
            from ._schedule.capabilities import get_tool_schedule_capability
            tool_name = meta.get("tool_name") or f"{kind.value}_{command.handler_name}"
            schedulable = get_tool_schedule_capability(tool_name)["enabled"]
            matches.append((score, {
                "action_id": f"{kind.value}.{command.handler_name}", "name": name, "description": command.desc,
                "arguments": example_for_command(command, feature) if command.need_arg else "",
                "category": category(name, command.handler_name), "scope": "当前群",
                "schedule_tool": tool_name if schedulable else None,
            }))
        matches.sort(key=lambda pair: -pair[0])
        return {"success": True, "data": [item for _, item in matches[:12]], "message": "仅供发现，未执行。"}

    async def perform(args, context):
        async for kind, command, meta, feature in catalog(context):
            if args.get("action_id") == f"{kind.value}.{command.handler_name}":
                return await invoke_command(context["service_manager"], kind, command.handler_name, args, context)
        return {"success": False, "message": "没有符合当前权限和功能状态的操作。"}

    for name, description, handler, fields in [
        ("discover_operations", "查询可办理业务和用法。可传用户原话或关键词，如 积分 签到、榜单、活动。", discover, ["query"]),
        ("perform_operation", "用户明确要求办理时，使用已发现的 action_id。arg_text 仅填写业务参数，不得拼接指令。", perform, ["action_id", "arg_text"]),
    ]:
        properties = {key: {"type": "string"} for key in fields}
        if name == "perform_operation":
            properties["desired"] = {"type": "boolean", "description": "用户要求开关达到的状态，开启或自然模式为真，关闭或安静模式为假"}
            for key, label in PROPOSAL_FIELDS.items():
                properties[key] = {"type": "integer" if key == "duration_seconds" else "string",
                                   "description": f"仅发起议题时使用，{label}"}
            properties["activity"] = {"type": "object", "description": "申请活动时仅填用户已给出的字段",
                "properties": {key: {"type": "string"} for key in ("活动名称", "参与要求", "活动内容", "活动时长", "活动奖励")},
                "additionalProperties": False}
        tool_registry.register(ToolDefinition(name=name, description=description, handler=handler, category="menu",
            parameters={"type": "object", "properties": properties,
                        "required": fields[:1], "additionalProperties": False}))
