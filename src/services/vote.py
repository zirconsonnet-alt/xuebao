import re
import traceback
from typing import Optional

from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent, Message

from src.support.core import Services
from src.vendors.nonebot_plugin_law.controller import VoteController
from src.vendors.nonebot_plugin_law.manager import VoteManager
from src.vendors.nonebot_plugin_law.metadata import VoteMetadataFacade, finish_vote_session, start_vote_session
from src.vendors.nonebot_plugin_law.runtime import build_vote_handler, wait_for_condition
from src.vendors.nonebot_plugin_law.service import (
    GOVERNANCE_DEFAULT_CONFIG,
    GovernanceManager,
    build_governance_manager,
    build_vote_metadata_facade,
)
from src.vendors.nonebot_plugin_law.strategies import (
    BanStrategy,
    GeneralStrategy,
    KickStrategy,
    SetStrategy,
    Strategy,
    TopicStrategy,
)
from src.vendors.nonebot_plugin_law.use_cases import (
    ApproveTopicAndRefreshNoticeUseCase,
    AwardHonorForTopicVoteUseCase,
    CreateTopicAndChargeUseCase,
)
from .group_action_proposals import (
    build_group_action_proposal,
    proposal_tool_parameter_descriptions,
)
from .reputation import (
    apply_reputation_group_title,
    reputation_summary,
)
from src.support.reputation import TOPIC_PROPOSAL_REPUTATION
from .community_governance import (
    format_community_status,
    perform_community_admin_action,
    register_community_candidate,
)
from .base import BaseService, config_property, service_action


PROPOSAL_ARG_DESCRIPTION, PROPOSAL_PARAMETER_DESCRIPTIONS = (
    proposal_tool_parameter_descriptions()
)


class VoteService(BaseService):
    service_type = Services.Vote
    allowed_governance_group_ids = {1034063784}
    command_usage_examples = {
        "设置荣誉群主": "@成员",
        "添加元老": "@成员",
        "移除元老": "@成员",
        "发起荣誉群主选举": "@成员 愿意履职并接受监督",
        "发起元老选举": "@成员 候选理由",
        "发起弹劾荣誉群主": "严重失职 事实与理由",
        "发起弹劾元老": "@成员 严重失职 事实与理由",
        "发起重组元老会": "制度性失灵 事实与理由",
        "发起紧急防护": "@成员 临时禁言 1h 紧急理由",
        "发起正式处分": "@成员 长期禁言 7d 事实与理由",
        "日常管理": "@成员 警告 理由",
        "申请处分复核": "12 关键证据失实 复核理由",
        "发起提案": "普通议题案 标题 | 目的和理由 | 具体文本或措施 | 生效时间/期限/失效条件 | 否",
        "发起议题": "发布群公告：本周六 20:00 暂停群活动",
        "审查提案": "12 通过",
        "补正提案": "12 标题 | 目的和理由 | 具体文本或措施 | 生效时间/期限/失效条件 | 否",
        "申请提案复核": "12 程序错误说明",
        "查看议题": "",
        "发起活跃确认": "周期确认",
        "发起名册确认": "12 | 宪制修订案",
        "名册异议": "34 @成员 资格争议理由",
        "治理投票结果": "12",
        "治理巡检": "12",
        "登记送达": "12 @成员 群公告 已发送 复核渠道：群内申辩",
        "补录备援": "12 投票 临时主持人 见证人A,见证人B 摘要",
        "登记匿名审计": "12 重复投票 审计人A 保存至2026-05-07",
        "登记元老会议事": "12 提案审查 参与/回避/表态摘要 结论",
        "发起迁移承接": "群主失联 | 新群取得方式 | 权限安排 | 记录保全 | 72h",
        "登记备份群先行": "原群阻断 | 备份群取得方式 | 临时主持人 | 72h",
        "登记技术保管人": "@成员 | 平台账号 | owner/admin | 机器人密钥保管摘要 | 配合交接 | 群内复核",
        "发起技术交接": "12 | 权限交接原因 | 24h | 公开摘要",
        "指定临时代理": "@成员 说明",
        "发起职权争议表决": "标题 | 争议事实与请求裁决 | 具体裁决文本或措施 | 生效时间/期限/失效条件 | 否",
        "联署治理案件": "12",
        "推进治理案件": "12",
        "治理禁言": "@成员 1h 理由",
        "治理放逐": "@成员 理由",
        "群管理": "",
        "支持换届": "",
        "竞选管理员": "",
        "支持结束争议": "",
        "声望": "",
        "佩戴声望头衔": "",
        "管理员禁言": "12345678 2小时 刷屏",
        "管理员放逐": "12345678 连续刷屏",
    }
    default_config = {
        "enabled": True,
        "min_voters_topic": 5,
        "min_voters_kick": 5,
        "min_voters_ban": 3,
        "governance_closure_scan_enabled": False,
        "governance_closure_scan_time": "09:00",
        **GOVERNANCE_DEFAULT_CONFIG,
    }
    enabled = config_property("enabled")
    min_voters_topic = config_property("min_voters_topic")
    min_voters_kick = config_property("min_voters_kick")
    min_voters_ban = config_property("min_voters_ban")
    governance_closure_scan_enabled = config_property("governance_closure_scan_enabled")
    governance_closure_scan_time = config_property("governance_closure_scan_time")

    async def toggle_service(
        self,
        enable: bool,
        service_name: Optional[str] = None,
        check_admin: bool = True,
        notify: bool = True,
    ):
        if not enable:
            if notify:
                await self.group.send_msg("治理功能属于核心功能，不能关闭。")
            return False
        return await super().toggle_service(
            enable,
            service_name=service_name,
            check_admin=check_admin,
            notify=notify,
        )

    @service_action(
        cmd="发起议题",
        aliases={"群议题", "创建议题"},
        desc=(
            "创建统一群议题。可承载群公告、放逐、禁言、精华、"
            "管理员和头衔等动作；投票通过后才执行冻结的群操作。"
        ),
        need_arg=True,
        tool_callable=True,
        tool_arg_description=PROPOSAL_ARG_DESCRIPTION,
        tool_parameter_descriptions=PROPOSAL_PARAMETER_DESCRIPTIONS,
    )
    async def start_topic_vote(
        self,
        event: GroupMessageEvent,
        arg: Message,
        action_type: str = "",
        target: str = "",
        content: str = "",
        reason: str = "",
        duration_seconds: int = 0,
    ):
        await self._start_action_proposal(
            event,
            arg=arg,
            action_type=action_type,
            target=target,
            content=content,
            reason=reason,
            duration_seconds=duration_seconds,
        )

    async def _start_action_proposal(
        self,
        event: GroupMessageEvent,
        *,
        arg: Message,
        action_type: str = "",
        target: str = "",
        content: str = "",
        reason: str = "",
        duration_seconds: int = 0,
    ):
        try:
            proposal, error = build_group_action_proposal(
                action_type=action_type,
                target=target,
                content=content,
                reason=reason,
                duration_seconds=duration_seconds,
                raw_text=arg.extract_plain_text(),
            )
            if proposal is None:
                await self.group.send_msg(f"❌ {error}")
                return
            reputation = self.group.db.get_balance(
                user_id=event.user_id,
                currency="honor",
            )
            if reputation < TOPIC_PROPOSAL_REPUTATION:
                await self.group.send_msg(
                    f"提出议题至少需要 {TOPIC_PROPOSAL_REPUTATION} 声望，"
                    f"你当前有 {reputation}。"
                )
                return
            if not await self._ensure_motion_initiation_allowed(
                event,
                action_label=f"发起议题：{proposal.label}",
            ):
                return
            metadata = self._build_metadata_facade()
            vote_controller = VoteController(
                self.group,
                TopicStrategy(),
                metadata,
                proposal=proposal,
            )
            await vote_controller.vote(event)
        except Exception as exc:
            print(exc)
            traceback.print_exc()

    @service_action(
        cmd="发起放逐",
        desc="兼容入口：转为统一放逐议题",
        need_arg=True,
        visible=False,
    )
    async def start_kick_vote(self, event: GroupMessageEvent, arg: Message):
        await self._start_action_proposal(
            event,
            arg=arg,
            action_type="member.kick",
        )

    @service_action(
        cmd="发起禁言",
        desc="兼容入口：转为统一禁言议题",
        need_arg=True,
        visible=False,
    )
    async def start_ban_vote(self, event: GroupMessageEvent, arg: Message):
        await self._start_action_proposal(
            event,
            arg=arg,
            action_type="member.mute",
        )

    @service_action(
        cmd="发起投票",
        desc="兼容入口：转为统一记录议题",
        need_arg=True,
        visible=False,
    )
    async def start_general_vote(self, event: GroupMessageEvent, arg: Message):
        await self._start_action_proposal(
            event,
            arg=arg,
            action_type="topic.record",
        )

    @service_action(cmd="治理初始化", desc="导入群法律模板并初始化治理成员")
    async def initialize_governance(self, event: GroupMessageEvent):
        await self._run_governance("initialize", event)

    @service_action(cmd="同步治理成员", desc="同步群成员档案与平台管理员信息")
    async def sync_governance_members(self, event: GroupMessageEvent):
        await self._run_governance("sync_members_command", event)

    @service_action(cmd="查看治理状态", desc="查看荣誉群主、元老会、冻结与活跃案件")
    async def show_governance_status(self, event: GroupMessageEvent):
        await self._run_governance("show_status", event)

    @service_action(cmd="指令用法", desc="查询任意服务指令的示例聊天记录", need_arg=True, allow_when_disabled=True)
    async def show_command_usage(self, event: GroupMessageEvent, arg: Message):
        await self.group.send_msg(self._build_command_usage_text(arg.extract_plain_text()))

    @service_action(
        cmd="查看议题",
        aliases={"群议题", "已通过议题", "议题列表"},
        desc="查看本群已通过且未废除的议题",
        allow_when_disabled=True,
    )
    async def list_topics(self, event: GroupMessageEvent):
        snapshots = self.group.db.list_topic_action_snapshots(limit=20)
        if not snapshots:
            legacy_topics = self.group.db.get_all_topics()
            if not legacy_topics:
                await self.group.send_msg("当前暂无议题记录。")
                return
            lines = ["本群议题记录："]
            for topic in legacy_topics[:20]:
                topic_id = int(topic.get("topic_id") or 0)
                content = str(topic.get("content") or "").strip()
                lines.append(f"#{topic_id} [旧记录] {content}")
            await self.group.send_msg("\n".join(lines))
            return
        status_labels = {
            "voting": "投票中",
            "executed": "已执行",
            "failed": "执行失败",
            "rejected": "未通过",
            "cancelled": "已取消",
            "stale": "已失效",
        }
        lines = ["本群议题记录："]
        for topic in snapshots:
            topic_id = int(topic.get("topic_id") or 0)
            summary = str(topic.get("summary") or "").strip()
            status = status_labels.get(
                str(topic.get("status") or ""),
                str(topic.get("status") or ""),
            )
            lines.append(f"#{topic_id} [{status}] {summary}")
        await self.group.send_msg("\n".join(lines))

    @service_action(
        cmd="声望",
        aliases={"查看声望", "我的声望"},
        desc="查看自己的声望、头衔和下一档差距",
        tool_callable=True,
        allow_when_disabled=True,
    )
    async def show_reputation(self, event: GroupMessageEvent):
        await self.group.send_msg(
            reputation_summary(self.group, event.user_id)
        )

    @service_action(
        cmd="佩戴声望头衔",
        desc="按当前声望佩戴对应的群头衔",
        allow_when_disabled=True,
    )
    async def equip_reputation_title(self, event: GroupMessageEvent):
        ok, message = await apply_reputation_group_title(
            self.group,
            event.user_id,
        )
        await self.group.send_msg(
            f"{'✅' if ok else '❌'} {message}"
        )

    @service_action(
        cmd="群管理",
        aliases={"管理员列表", "查看管理员"},
        desc="查看当前管理员、任期和换届状态",
        tool_callable=True,
        allow_when_disabled=True,
    )
    async def show_community_governance(
        self,
        event: GroupMessageEvent,
        bot: Bot,
    ):
        from .community_governance import ensure_community_term

        try:
            await ensure_community_term(bot, self.group)
            await self.group.send_msg(
                format_community_status(self.group)
            )
        except Exception:
            await self.group.send_msg("群管理数据暂时不可用，请稍后重试。")

    @service_action(
        cmd="支持换届",
        desc="达到门槛后开启管理员换届选举；实际支持请私聊雪豹",
        allow_when_disabled=True,
    )
    async def explain_term_review_support(self, event: GroupMessageEvent):
        await self.group.send_msg(
            "请私聊雪豹发送“支持换届”。"
            "私聊记录会计入本群换届支持人数。"
        )

    @service_action(
        cmd="竞选管理员",
        desc="在换届意见征集期登记管理员竞选",
        allow_when_disabled=True,
    )
    async def register_admin_candidate(self, event: GroupMessageEvent):
        try:
            message = await register_community_candidate(
                self.group,
                event.user_id,
            )
        except Exception:
            message = "竞选登记失败，请稍后重试。"
        await self.group.send_msg(message)

    @service_action(
        cmd="支持结束争议",
        desc="达到门槛后提前结束管理员争议；实际支持请私聊雪豹",
        allow_when_disabled=True,
    )
    async def explain_dispute_support(self, event: GroupMessageEvent):
        await self.group.send_msg(
            "请私聊雪豹发送“支持结束争议”。"
        )

    @service_action(
        cmd="管理员禁言",
        desc="管理员禁言；超过 24 小时进入 1 小时争议期",
        need_arg=True,
        tool_callable=True,
        tool_arg_description=(
            "格式：成员QQ 时长 理由。时长支持秒、分钟、小时、天。"
        ),
    )
    async def community_admin_mute(
        self,
        event: GroupMessageEvent,
        bot: Bot,
        arg: Message,
    ):
        target_id, duration_seconds, reason = self._parse_admin_action_arg(
            arg.extract_plain_text()
        )
        if target_id <= 0 or duration_seconds <= 0:
            await self.group.send_msg(
                "格式：管理员禁言 QQ 时长 理由，例如："
                "管理员禁言 12345678 2小时 刷屏"
            )
            return
        ok, message = await perform_community_admin_action(
            bot,
            self.group,
            admin_id=event.user_id,
            target_id=target_id,
            action_type="mute",
            duration_seconds=duration_seconds,
        )
        if reason:
            message = f"{message}（理由：{reason}）"
        await self.group.send_msg(message)

    @service_action(
        cmd="管理员放逐",
        desc="管理员放逐成员并进入 1 小时争议期",
        need_arg=True,
        tool_callable=True,
        tool_arg_description="格式：成员QQ 理由。",
    )
    async def community_admin_kick(
        self,
        event: GroupMessageEvent,
        bot: Bot,
        arg: Message,
    ):
        target_id, _duration, reason = self._parse_admin_action_arg(
            arg.extract_plain_text()
        )
        if target_id <= 0:
            await self.group.send_msg(
                "格式：管理员放逐 QQ 理由，例如："
                "管理员放逐 12345678 连续刷屏"
            )
            return
        ok, message = await perform_community_admin_action(
            bot,
            self.group,
            admin_id=event.user_id,
            target_id=target_id,
            action_type="kick",
        )
        if reason:
            message = f"{message}（理由：{reason}）"
        await self.group.send_msg(message)

    @staticmethod
    def _parse_admin_action_arg(value: str) -> tuple[int, int, str]:
        text = str(value or "").strip()
        match = re.search(r"\d{5,12}", text)
        target_id = int(match.group(0)) if match else 0
        duration_match = re.search(
            r"(\d+)\s*(秒|s|分钟|分|m|小时|时|h|天|d)",
            text,
            re.IGNORECASE,
        )
        duration_seconds = 0
        if duration_match:
            amount = int(duration_match.group(1))
            unit = duration_match.group(2).lower()
            if unit in {"秒", "s"}:
                duration_seconds = amount
            elif unit in {"分钟", "分", "m"}:
                duration_seconds = amount * 60
            elif unit in {"小时", "时", "h"}:
                duration_seconds = amount * 3600
            else:
                duration_seconds = amount * 86400
        reason = text
        if match:
            reason = reason.replace(match.group(0), "", 1)
        if duration_match:
            reason = reason.replace(duration_match.group(0), "", 1)
        return target_id, duration_seconds, reason.strip()

    @service_action(cmd="设置荣誉群主", desc="设置唯一荣誉群主并同步平台管理员", need_arg=True)
    async def set_honor_owner(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("set_honor_owner_command", event, arg)

    @service_action(cmd="添加元老", desc="手动添加元老会成员", need_arg=True)
    async def add_elder(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("add_elder_command", event, arg)

    @service_action(cmd="移除元老", desc="手动移除元老会成员", need_arg=True)
    async def remove_elder(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("remove_elder_command", event, arg)

    @service_action(cmd="发起荣誉群主选举", desc="对候选人发起荣誉群主公投", need_arg=True)
    async def create_honor_owner_election(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_honor_owner_election_command", event, arg)

    @service_action(cmd="发起元老选举", desc="对候选人发起元老补选或换届提名", need_arg=True)
    async def create_elder_election(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_elder_election_command", event, arg)

    @service_action(cmd="发起弹劾荣誉群主", desc="元老会发起荣誉群主弹劾", need_arg=True)
    async def create_honor_owner_impeachment(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_honor_owner_impeachment_command", event, arg)

    @service_action(cmd="发起弹劾元老", desc="群成员发起元老弹劾", need_arg=True)
    async def create_elder_impeachment(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_elder_impeachment_command", event, arg)

    @service_action(cmd="发起重组元老会", desc="发起重组元老会民主动议", need_arg=True)
    async def create_elder_reboot(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_elder_reboot_command", event, arg)

    @service_action(cmd="发起紧急防护", desc="发起紧急防护联署", need_arg=True)
    async def create_emergency_protection(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_emergency_protection_command", event, arg)

    @service_action(cmd="发起正式处分", desc="发起正式处分申请或联署立案", need_arg=True)
    async def create_formal_discipline(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_formal_discipline_command", event, arg)

    @service_action(cmd="日常管理", desc="执行提醒、警告、短期禁言或提案动议限制", need_arg=True)
    async def daily_management(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("daily_management_command", event, arg)

    @service_action(cmd="申请处分复核", desc="对已公示的正式处分结果申请复核", need_arg=True)
    async def create_formal_discipline_review(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_formal_discipline_review_command", event, arg)

    @service_action(cmd="发起提案", desc="发起普通议题、基础治理条例、宪制修订或临时措施提案", need_arg=True)
    async def create_governance_proposal(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_proposal_command", event, arg)

    @service_action(cmd="审查提案", desc="元老会对提案作通过、补正或程序性驳回决定", need_arg=True)
    async def review_governance_proposal(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("review_proposal_command", event, arg)

    @service_action(cmd="补正提案", desc="按补正要求重新提交提案内容", need_arg=True)
    async def correct_governance_proposal(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("correct_proposal_command", event, arg)

    @service_action(cmd="申请提案复核", desc="对提案程序错误提出复核请求并留痕", need_arg=True)
    async def request_governance_proposal_review(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("request_proposal_review_command", event, arg)

    @service_action(cmd="发起活跃确认", desc="发起周期性活跃确认并生成活跃名册摘要")
    async def create_active_confirmation(self, event: GroupMessageEvent):
        await self._run_governance("create_active_confirmation_command", event)

    @service_action(cmd="发起名册确认", desc="为重大事项投票发起名册确认", need_arg=True)
    async def create_voter_roster_confirmation(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_voter_roster_confirmation_command", event, arg)

    @service_action(cmd="名册异议", desc="登记名册确认期内的资格异议", need_arg=True)
    async def create_roster_objection(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_roster_objection_command", event, arg)

    @service_action(cmd="治理投票结果", desc="查看治理投票统一计算摘要", need_arg=True)
    async def show_governance_vote_result(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("show_governance_vote_result_command", event, arg)

    @service_action(cmd="治理巡检", desc="巡检治理程序期限和闭环提醒", need_arg=False)
    async def scan_governance_closure(self, event: GroupMessageEvent, arg: Message = None):
        await self._run_governance("closure_scan_command", event, arg)

    @service_action(cmd="登记送达", desc="登记治理程序送达尝试", need_arg=True)
    async def register_governance_delivery(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("register_delivery_command", event, arg)

    @service_action(cmd="补录备援", desc="补录机器人失效期间的人工备援摘要", need_arg=True)
    async def register_governance_fallback_supplement(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("register_fallback_supplement_command", event, arg)

    @service_action(cmd="登记匿名审计", desc="登记匿名投票审计生命周期", need_arg=True)
    async def register_governance_anonymous_audit(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("register_anonymous_audit_command", event, arg)

    @service_action(cmd="登记元老会议事", desc="登记元老会议事留痕", need_arg=True)
    async def register_governance_elder_council_record(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("register_elder_council_record_command", event, arg)

    @service_action(cmd="发起迁移承接", desc="发起迁移、备份群承接或正当性转移案件", need_arg=True)
    async def create_migration_succession(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_migration_succession_command", event, arg)

    @service_action(cmd="登记备份群先行", desc="登记紧急备份群先行和后续追认安排", need_arg=True)
    async def register_backup_first(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("register_backup_first_command", event, arg)

    @service_action(cmd="登记技术保管人", desc="登记平台权限和关键保管范围", need_arg=True)
    async def register_technical_custodian(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("register_technical_custodian_command", event, arg)

    @service_action(cmd="发起技术交接", desc="发起技术保管交接请求", need_arg=True)
    async def create_technical_handover_request(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_technical_handover_request_command", event, arg)

    @service_action(cmd="指定临时代理", desc="在荣誉群主空缺期指定一名元老担任临时程序代理", need_arg=True)
    async def designate_temporary_proxy(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("designate_temporary_proxy_command", event, arg)

    @service_action(cmd="发起职权争议表决", desc="在机器人临时自治期将荣誉群主职权争议直达全体表决", need_arg=True)
    async def create_vacancy_dispute_vote(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("create_vacancy_dispute_vote_command", event, arg)

    @service_action(cmd="联署治理案件", desc="联署一个治理案件", need_arg=True)
    async def support_governance_case(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("support_case_command", event, arg)

    @service_action(cmd="推进治理案件", desc="推进已满足条件的治理案件", need_arg=True)
    async def advance_governance_case(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("advance_case_command", event, arg)

    @service_action(cmd="查看治理案件", desc="查看最近治理案件")
    async def list_governance_cases(self, event: GroupMessageEvent):
        await self._run_governance("list_cases_command", event)

    @service_action(cmd="治理禁言", desc="荣誉群主或元老会紧急代理执行禁言", need_arg=True)
    async def governance_ban(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("govern_ban_command", event, arg)

    @service_action(cmd="治理放逐", desc="荣誉群主执行治理放逐", need_arg=True)
    async def governance_kick(self, event: GroupMessageEvent, arg: Message):
        await self._run_governance("govern_kick_command", event, arg)

    def _build_metadata_facade(self) -> VoteMetadataFacade:
        return build_vote_metadata_facade(self.group)

    def _build_governance_manager(self) -> GovernanceManager:
        self._ensure_governance_closure_scan_runtime()
        return build_governance_manager(self)

    def _ensure_governance_closure_scan_runtime(self) -> None:
        if getattr(self, "_governance_closure_scan_runtime_ready", False):
            return
        self._governance_closure_scan_runtime_ready = True
        callback_id = f"governance_closure_scan_{self.group.group_id}"
        task_id = f"governance_closure_scan_task_{self.group.group_id}"

        async def closure_scan_callback():
            manager = build_governance_manager(self)
            result = await manager.scan_governance_closure(actor_id=getattr(self.group, "self_id", None))
            has_items = any(
                result.get(key)
                for key in ("due_items", "advanced_items", "blocked_items", "handoff_items", "periodic_items")
            )
            if has_items:
                await self.group.send_msg(manager._format_closure_scan_result(result))

        try:
            from src.support.scheduled_tasks import register_runtime_callback, upsert_runtime_task

            register_runtime_callback(callback_id, closure_scan_callback)
            upsert_runtime_task(
                task_id=task_id,
                task_type="daily",
                schedule=str(self.governance_closure_scan_time or "09:00"),
                callback_id=callback_id,
                enabled=bool(self.governance_closure_scan_enabled),
                group_id=self.group.group_id,
                description="治理闭环周期巡检",
            )
        except Exception:
            traceback.print_exc()

    def _build_command_usage_text(self, raw_query: str) -> str:
        from difflib import get_close_matches

        from src.services import registry

        query = self._normalize_command_query(raw_query)
        if not query:
            return "请输入要查询的指令，例如：/指令用法 设置荣誉群主"

        indexed_commands = []
        for service_type in registry.service_manager.get_all_service_types():
            for command in registry.service_manager.get_service_commands(service_type):
                indexed_commands.append((service_type, command))

        matches = [
            (service_type, command)
            for service_type, command in indexed_commands
            if query == command.cmd or query.startswith(f"{command.cmd} ")
        ]
        if not matches:
            command_names = [command.cmd for _, command in indexed_commands]
            suggestions = get_close_matches(query.split()[0], command_names, n=3, cutoff=0.45)
            hint = f"\n你可能想查：{', '.join(suggestions)}" if suggestions else ""
            return f"未找到指令：{raw_query.strip() or query}{hint}\n示例：/指令用法 设置荣誉群主"

        service_type, command = max(matches, key=lambda item: len(item[1].cmd))
        example_arg = self.command_usage_examples.get(command.cmd, "测试参数" if command.need_arg else "")
        example = f"/{command.cmd}"
        if command.need_arg and example_arg:
            example += f" {example_arg}"

        lines = [
            f"【{command.cmd}】",
            f"服务：{service_type.chinese_name}",
        ]
        if command.desc:
            lines.append(f"用途：{command.desc}")
        lines.extend(
            [
                f"需要参数：{'是' if command.need_arg else '否'}",
                "示例聊天记录：",
                f"群友：{example}",
                f"机器人：开始处理【{command.desc or command.cmd}】",
            ]
        )
        return "\n".join(lines)

    @staticmethod
    def _normalize_command_query(raw_query: str) -> str:
        text = str(raw_query or "").strip()
        while text.startswith("/"):
            text = text[1:].lstrip()
        return text

    async def check_service_availability(self, *, action: str, action_meta=None, event=None) -> tuple[bool, str]:
        if action == "disable_service":
            return True, ""

        group_id = int(getattr(event, "group_id", getattr(self.group, "group_id", 0)) or 0)
        if group_id not in self.allowed_governance_group_ids:
            allowed_groups = "、".join(str(item) for item in sorted(self.allowed_governance_group_ids))
            return (
                False,
                f"⛔ 群法律治理插件仅允许在授权群使用。当前授权群：{allowed_groups}。",
            )

        bot_id = getattr(event, "self_id", None)
        if bot_id in (None, ""):
            try:
                bot_id = self.group.self_id
            except Exception:
                bot_id = None
        if bot_id in (None, ""):
            return False, "⛔ 无法确认机器人是否为群主，群法律治理插件暂不可用。"

        try:
            bot_member = await self.group.get_group_member_info(int(bot_id))
        except Exception:
            return False, "⛔ 无法确认机器人是否为群主，群法律治理插件暂不可用。"
        if str((bot_member or {}).get("role") or "").lower() != "owner":
            return (
                False,
                "⛔ 群议题、管理员换届、争议表决和声望功能"
                "仅在雪豹为群主的群生效。",
            )
        return True, ""

    async def _ensure_motion_initiation_allowed(self, event: GroupMessageEvent, *, action_label: str) -> bool:
        manager = self._build_governance_manager()
        allowed, denied_reason = manager.ensure_motion_initiation_permission(
            event.user_id,
            action_label=action_label,
        )
        if allowed:
            return True
        await self.group.send_msg(denied_reason)
        return False

    async def _run_governance(self, method_name: str, *args):
        try:
            manager = self._build_governance_manager()
            if method_name not in {"initialize", "sync_members_command", "advance_case_command", "closure_scan_command"}:
                governance_event = next(
                    (arg for arg in args if hasattr(arg, "group_id") and hasattr(arg, "user_id")),
                    None,
                )
                await manager.auto_advance_due_cases(
                    trigger=f"service:{method_name}",
                    actor_id=getattr(governance_event, "user_id", None),
                )
            method = getattr(manager, method_name)
            await method(*args)
        except Exception as exc:
            print(exc)
            traceback.print_exc()


_COMPACT_VISIBLE_ACTIONS = {
    "start_topic_vote",
    "list_topics",
    "show_reputation",
    "equip_reputation_title",
    "show_community_governance",
    "explain_term_review_support",
    "register_admin_candidate",
    "explain_dispute_support",
    "community_admin_mute",
    "community_admin_kick",
}

for _action_name in dir(VoteService):
    _method = getattr(VoteService, _action_name, None)
    _meta = getattr(_method, "__service_action__", None)
    if _meta is not None and _action_name not in _COMPACT_VISIBLE_ACTIONS:
        _meta["visible"] = False


__all__ = [
    "ApproveTopicAndRefreshNoticeUseCase",
    "AwardHonorForTopicVoteUseCase",
    "BanStrategy",
    "CreateTopicAndChargeUseCase",
    "GeneralStrategy",
    "KickStrategy",
    "SetStrategy",
    "Strategy",
    "TopicStrategy",
    "VoteController",
    "VoteManager",
    "VoteMetadataFacade",
    "VoteService",
    "build_vote_handler",
    "finish_vote_session",
    "start_vote_session",
    "wait_for_condition",
    "GovernanceManager",
]
