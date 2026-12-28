"""统一判断带参数指令的参数状态。"""

import re
import shlex

from nonebot.adapters.onebot.v11 import GroupMessageEvent, Message, MessageSegment


COMMAND_EXAMPLES = {
    "set_rate_limit": "/设置限频 20",
    "add_blacklist": "/拉黑 @张三",
    "remove_blacklist": "/解除黑名单 @张三",
    "speak": "/说 你好呀，今天也要开心",
    "generate_image_cmd": "/生成图片 一只在雪山下奔跑的雪豹",
    "handle_approval": "/审批活动 12 通过",
    "join_activity": "/我要参加 12",
    "approve_activity": "/通过活动 12",
    "enroll_activity": "/报名活动 12",
    "transcribe_command": "回复一段音频并发送：/扒谱",
    "set_bison_proxy": "/设置Bison代理 http://127.0.0.1:7890",
    "rank": "/B话榜",
    "kkb": "/查看B话 @张三",
    "farm_shop": "/种子商店 1",
    "farm_details": "/农场详述 1",
    "seeds": "/我的种子 1",
    "crops": "/我的作物 1",
    "reclaim": "/开垦农场 条件",
    "buy_seed": "/购买种子 牧草 3",
    "sow": "/播种 牧草 2",
    "sell": "/出售作物 牧草 2",
    "upgrade": "/土地升级 2",
    "math_game_menu": "/24点 启动",
    "chinese_wordle": "/汉字Wordle 全力以赴",
    "english_wordle": "/英语Wordle apple",
    "search_memes": "/表情包搜索 猫猫",
    "meme_info": "/表情包详情 123",
    "generate_meme": "回复两张表情包并发送：/生成表情包",
    "search_stored_memes": "/表情库搜索 无语",
    "add_stored_meme": "回复一张表情图片并发送：/表情库添加 无语 猫猫 疑惑",
    "delete_stored_meme": "/表情库删除 12",
    "send_stored_meme": "/表情库发送 12",
    "download_song_command": "回复歌曲卡片并发送：/下载歌曲",
    "set_target_user": "/设置提醒目标 @张三",
    "collect_task": "/收集任务 1",
    "view_task": "/任务查看 1",
    "save_goal": "/目标 math 2026-07-03 1 2026-07-10 5 完成高等数学第一章",
    "set_answer_cmd": "/设置入群答案 请回答群规第三条",
    "set_affinity": "/设置好感度 @张三 80",
    "turtle_soup_menu": "/海龟汤 启动",
    "generate_music_command": "/生成音乐 一首轻快的雪豹主题流行歌",
    "generate_instrumental_command": "/生成纯音乐 雪山清晨的钢琴曲",
    "generate_lyrics_command": "/写歌词 雪豹、草原和月光",
    "draw_tarot": "/塔罗牌 愚者",
    "tarot_reading": "/塔罗牌解读 愚者",
    "set_title": "/设置头衔 雪豹观察员",
    "equip_achievement": "/佩戴成就 雪豹之友",
    "set_auto_title_level": "/设置头衔等级门槛 20",
    "show_command_usage": "/指令用法 购买种子",
    "start_topic_vote": "/发起议题 发布群公告：本周六 20:00 暂停群活动",
    "start_kick_vote": "/发起放逐 12345678 连续刷屏",
    "start_ban_vote": "/发起禁言 12345678 1h 连续刷屏",
    "start_general_vote": "/发起投票 本群周六是否参加友谊赛",
    "show_reputation": "/声望",
    "equip_reputation_title": "/佩戴声望头衔",
    "show_community_governance": "/群管理",
    "explain_term_review_support": "/支持换届",
    "register_admin_candidate": "/竞选管理员",
    "explain_dispute_support": "/支持结束争议",
    "community_admin_mute": "/管理员禁言 12345678 2小时 刷屏",
    "community_admin_kick": "/管理员放逐 12345678 连续刷屏",
    "search_bilibili_videos": "/B站搜索 雪豹 纪录片",
    "download_bilibili_search_result": "/B站下载 1",
    "set_honor_owner": "/设置荣誉群主 @张三",
    "add_elder": "/添加元老 @张三",
    "remove_elder": "/移除元老 @张三",
    "create_honor_owner_election": "/发起荣誉群主选举 @张三",
    "create_elder_election": "/发起元老选举 @张三",
    "create_honor_owner_impeachment": "/发起弹劾荣誉群主 @张三",
    "create_elder_impeachment": "/发起弹劾元老 @张三",
    "create_elder_reboot": "/发起重组元老会",
    "create_emergency_protection": "/发起紧急防护 群内出现紧急风险，需要临时保护",
    "create_formal_discipline": "/发起正式处分 @张三 连续违规",
    "daily_management": "/日常管理 警告 @张三 刷屏",
    "create_formal_discipline_review": "/申请处分复核 123 申请补充证据",
    "create_governance_proposal": "/发起提案 群活动规则调整",
    "review_governance_proposal": "/审查提案 123 通过",
    "correct_governance_proposal": "/补正提案 123 补充执行时间和预算",
    "request_governance_proposal_review": "/申请提案复核 123 程序异议",
    "create_voter_roster_confirmation": "/发起名册确认 123",
    "create_roster_objection": "/名册异议 123 成员资格有误",
    "show_governance_vote_result": "/治理投票结果 123",
    "register_governance_delivery": "/登记送达 123 @张三 群消息",
    "register_governance_fallback_supplement": "/补录备援 123 机器人离线期间已人工通知",
    "register_governance_anonymous_audit": "/登记匿名审计 123 开始",
    "register_governance_elder_council_record": "/登记元老会议事 123 已讨论并形成决议",
    "create_migration_succession": "/发起迁移承接 备份群 123456789",
    "register_backup_first": "/登记备份群先行 123456789 紧急启用",
    "register_technical_custodian": "/登记技术保管人 @张三 群主账号和服务器权限",
    "create_technical_handover_request": "/发起技术交接 @李四",
    "designate_temporary_proxy": "/指定临时代理 @张三",
    "create_vacancy_dispute_vote": "/发起职权争议表决 荣誉群主长期失联",
    "support_governance_case": "/联署治理案件 123 支持",
    "advance_governance_case": "/推进治理案件 123",
    "governance_ban": "/治理禁言 @张三 60",
    "governance_kick": "/治理放逐 @张三",
    "werewolf_menu": "/雪豹杀 启动",
    "start_who_is_spy": "/谁是卧底 6 AI",
    "wordcloud_history": "/历史词云 2026-11-01~2026-11-20",
    "daily_schedule_enable": "/开启词云每日定时发送 20:00",
}


def example_for_command(command, feature=None):
    handler_name = getattr(command, "handler_name", "")
    if handler_name in COMMAND_EXAMPLES:
        return COMMAND_EXAMPLES[handler_name]
    if not getattr(command, "need_arg", False):
        return f"/{command.cmd}"
    example = str(getattr(feature, "example", "") or "").strip()
    if example.startswith("/"):
        return example
    return f"/{command.cmd} 示例"


def _positive_int(value):
    return bool(re.fullmatch(r"\d+", str(value or ""))) and int(value) > 0


def inspect_argument(command, text):
    value = str(text or "").strip()
    if not value:
        return "missing"
    cmd = str(getattr(command, "cmd", ""))
    try:
        parts = shlex.split(value)
    except ValueError:
        return "invalid"

    if cmd == "种子商店":
        return "valid" if len(parts) == 1 and _positive_int(parts[0]) else "invalid"
    if cmd == "购买种子":
        return (
            "valid"
            if len(parts) == 2 and _positive_int(parts[1])
            else "invalid"
        )
    if cmd == "播种":
        return (
            "valid"
            if len(parts) in {1, 2}
            and (len(parts) == 1 or _positive_int(parts[1]))
            else "invalid"
        )
    if cmd == "出售作物":
        return (
            "valid"
            if len(parts) in {1, 2}
            and (len(parts) == 1 or _positive_int(parts[1]))
            else "invalid"
        )
    if cmd == "土地升级":
        return (
            "valid"
            if len(parts) in {1, 2}
            and _positive_int(parts[0])
            and (len(parts) == 1 or parts[1] == "条件")
            else "invalid"
        )
    if cmd in {"设置限频", "设置头衔等级门槛"}:
        return "valid" if len(parts) == 1 and _positive_int(parts[0]) else "invalid"
    if cmd in {"汉字Wordle", "英语Wordle"}:
        return "valid" if value else "missing"
    if cmd == "表情库添加":
        return "valid" if bool(parts) else "missing"
    if cmd in {"表情库删除", "表情库发送"}:
        return "valid" if len(parts) == 1 and _positive_int(parts[0]) else "invalid"
    if cmd == "表情库搜索":
        return "valid" if bool(value) else "missing"
    if cmd in {"塔罗牌", "塔罗牌解读"}:
        try:
            from .tarot import load_tarot_data

            cards, _urls = load_tarot_data()
            names = {
                str(card.get("name_cn") or "").strip().lower()
                for card in cards.values()
            }
            return "valid" if value.lower() in names else "invalid"
        except Exception:
            return "valid"
    if cmd in {"拉黑", "解除黑名单"}:
        return (
            "valid"
            if re.search(r"(?:QQ[:：]?|qq=)?\d{5,12}", value)
            or re.search(r"\[CQ:at,qq=\d+", value)
            else "invalid"
        )
    return "valid"


COMMUNITY_ADMIN = {"管理员禁言", "管理员放逐"}


def resolve_member_argument(cmd, arg, event):
    """从真实消息段取得目标。剔除对机器人的称呼，拒绝冲突或多目标。"""
    if cmd not in COMMUNITY_ADMIN | {"设置好感度", "绑定提醒用户", "拉黑", "解除黑名单", "看看B话"}:
        return arg
    arg = Message(seg for seg in arg if seg.type != "at" or str(seg.data.get("qq")) != str(getattr(event, "self_id", None)))
    text = arg.extract_plain_text().strip()
    members = [str(seg.data.get("qq")) for seg in arg if seg.type == "at"]
    if len(members) > 1 or members and not members[0].isdecimal():
        raise ValueError("请只指定一位成员。")
    if cmd == "设置好感度":
        if not members or not text.isdecimal() or len(text) > 3 or int(text) > 100:
            raise ValueError("请 @ 一位成员，并指定 0 到 100 的好感度。")
    elif members:
        explicit = re.match(r"^(\d{5,12})(?:\s|$)", text)
        if explicit and explicit[1] != members[0]:
            raise ValueError("目标成员不一致，请重新指定。")
        if cmd in COMMUNITY_ADMIN:
            text = text if explicit else f"{members[0]} {text}".strip()
            arg = Message(MessageSegment.text(text))
        elif cmd != "看看B话":
            if text and text != members[0]:
                raise ValueError("请只指定一位成员。")
            arg = Message(MessageSegment.at(members[0]))
    return arg


def allows_empty(cmd, event, arg):
    if cmd.endswith(("榜", "词云")) or cmd in {
        "谁是卧底", "英语Wordle", "汉字Wordle", "种子商店", "我的种子", "我的作物",
        "开启词云每日定时发送", "塔罗牌", "开垦农场", "说",
    }:
        return True
    if getattr(event, "reply", None) and cmd in {"扒谱", "下载歌曲", "表情库添加"}:
        return True
    if cmd in {"看看B话", "拉黑", "解除黑名单", "绑定提醒用户"}:
        return any(seg.type == "at" for seg in arg)
    return cmd in {"扒谱", "表情库添加"} and any(seg.type in {"record", "file", "video", "image"} for seg in arg)


def needs_arguments(service, command):
    # 这些参数虽有 CommandArg 默认值，但提交预演前必须拿到实际内容。
    return command.cmd in {"拉黑", "解除黑名单", "设置限频", "生成图片"} or service._should_prompt_for_arg(command)


def followup_argument(cmd, event):
    """只将当前业务的明确补充转为参数，保留原始媒体和引用事件。"""
    from .natural_commands import interpret
    from .menu_navigation import menu_choice

    message = event.get_message()
    raw = message.extract_plain_text().strip()
    if raw.startswith(("/", "／", "*")):
        return None
    request = interpret(raw, addressed=True)
    if request:
        if request.command != cmd or request.tool:
            return None
        message = Message(MessageSegment.text(request.argument)) if request.argument else Message()
        message.extend(seg for seg in event.get_message() if seg.type != "text")
        return message
    if raw and menu_choice(raw, arguments=True):
        return message
    if not raw and (message or getattr(event, "reply", None)) and allows_empty(cmd, event, message):
        return message
    return None


async def prepare_argument(
    manager,
    group,
    event,
    service,
    command,
    arg,
    service_enum,
    *, call_kwargs=None,
):
    if not getattr(command, "need_arg", False):
        return arg
    value = (
        arg.extract_plain_text().strip()
        if isinstance(arg, Message)
        else str(arg or "").strip()
    )
    cmd = getattr(command, "cmd", "")
    if cmd in {"种子商店", "我的种子", "我的作物", "农场详述", "开垦农场"}:
        # 由农场回复具体页码或条件用法，同时保留本人的追问上下文。
        return Message(value)
    message = arg if isinstance(arg, Message) else Message(MessageSegment.text(value))
    status = inspect_argument(command, value)
    if status == "missing" and allows_empty(cmd, event, message):
        status = "valid"
    farm_action = cmd in {"购买种子", "播种", "出售作物", "土地升级"}
    if farm_action and status != "valid" and isinstance(event, GroupMessageEvent):
        from .farm import _note
        _note(event, f"玩家请求 /{cmd} {value[:200]}，参数缺失或有误，未执行。")
    should_prompt = status == "missing" and needs_arguments(service, command)
    if should_prompt:
        from . import menu_navigation as ui

        hint = f"请输入「{command.cmd}」的参数。"
        if farm_action:
            hint = f"请回复「{cmd}」的参数，例如「{example_for_command(command).partition(' ')[2]}」。提交前会请你确认。"
        await group.send_msg(
            f"{hint}\n"
            "发送 help 查看完整用法，发送 退出 取消。"
        )
        selected = await ui.wait_menu_event(
            event,
            arguments=True,
            command=cmd,
            timeout=60,
        )
        if selected is None:
            return None
        message = followup_argument(cmd, selected)
        if message is None:
            return None
        if call_kwargs is not None:
            call_kwargs["event"] = selected
        value = message.extract_plain_text().strip()
        if value in {"退出", "取消"}:
            await group.send_msg(f"已取消「{cmd}」。")
            return None
        if value.lower() in {"help", "帮助"} or value.endswith(("help", "帮助")):
            await _send_help(
                manager,
                group,
                event,
                command,
                service_enum,
            )
            return None
        status = inspect_argument(command, value)
        if status == "missing" and allows_empty(cmd, selected, message):
            status = "valid"
    if status == "invalid" or (should_prompt and status == "missing"):
        await _send_help(
            manager,
            group,
            event,
            command,
            service_enum,
        )
        return None
    try:
        return resolve_member_argument(cmd, message, event)
    except ValueError as error:
        await group.send_msg(str(error))
        return None


async def _send_help(manager, group, event, command, service_enum):
    from .feature_catalog import feature_for_action
    from .help_navigation import send_feature_help_record

    feature = feature_for_action(
        service_enum,
        command.handler_name,
    )
    if feature is not None:
        await send_feature_help_record(
            manager,
            group,
            event,
            feature,
            command=command,
        )


__all__ = ["inspect_argument", "prepare_argument"]
