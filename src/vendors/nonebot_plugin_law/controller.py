import traceback
from typing import TYPE_CHECKING, Optional

from arclet.alconna import Alconna
from nonebot.adapters.onebot.v11 import GroupMessageEvent
from nonebot_plugin_alconna import on_alconna

from src.services.group_action_proposals import (
    GroupActionProposal,
    build_group_action_proposal,
    execute_group_action_proposal,
    validate_group_action_proposal,
)
from src.services.private_votes import (
    ActivePrivateVote,
    group_has_active_mutes,
    register_private_vote,
    unregister_private_vote,
)

from .manager import VoteManager
from .metadata import (
    VoteMetadataFacade,
    _build_idempotency_key,
    _build_session_key,
    _record_side_effect_audit,
    _reserve_side_effect,
)
from .runtime import (
    _collect_topic,
    build_vote_handler,
    wait_for_condition,
)
from .strategies import Strategy, TopicStrategy
from .use_cases import (
    AwardHonorForTopicVoteUseCase,
    CreateTopicAndChargeUseCase,
)

if TYPE_CHECKING:
    from src.support.group import GroupContext


class VoteController:
    def __init__(
        self,
        group: "GroupContext",
        strategy: Strategy,
        metadata: VoteMetadataFacade,
        *,
        proposal: Optional[GroupActionProposal] = None,
    ):
        self.group = group
        self.strategy = strategy
        self.vote_manager = VoteManager()
        self.metadata = metadata
        self.proposal = proposal

    async def vote(self, event: GroupMessageEvent):
        session_key = _build_session_key(
            self.group.group_id,
            "vote_active",
            "group",
        )
        self.vote_manager.configure_session(
            vote_repo=self.metadata.vote_repo,
            session_key=session_key,
        )
        session_started = False
        matcher = None
        private_vote_id = None
        topic = {}
        topic_id = 0
        snapshot_finalized = False
        try:
            self.metadata.cleanup_expired_sessions()
            existing = self.metadata.get_session(session_key)
            if existing and existing.is_active():
                await self.group.send_msg("本群已有投票活动正在进行！")
                return

            if self.group.is_voting:
                await self.group.send_msg("本群已有投票活动正在进行！")
                return

            proposal = self.proposal
            if proposal is None:
                topic = await _collect_topic(
                    self.strategy,
                    self.group,
                    event,
                    self.vote_manager,
                )
                if not topic:
                    return
                proposal, error = build_group_action_proposal(
                    raw_text=str(topic.get("content") or ""),
                )
                if proposal is None:
                    await self.group.send_msg(f"❌ {error}")
                    return
                self.proposal = proposal

            validation_error = await validate_group_action_proposal(
                self.group,
                proposal,
            )
            if validation_error:
                await self.group.send_msg(f"❌ {validation_error}")
                return

            idempotency_key = _build_idempotency_key(
                event,
                "vote_start",
                session_key,
            )
            if not self.metadata.start_vote_session(
                actor_id=event.user_id,
                session_key=session_key,
                flow="group_action_proposal",
                ttl_seconds=600,
                idempotency_key=idempotency_key,
                initial_data={
                    "strategy": self.strategy.__class__.__name__,
                    "proposal": proposal.to_dict(),
                },
                audit_context={
                    "strategy": self.strategy.__class__.__name__,
                    "action_type": proposal.action_type,
                },
            ):
                return
            session_started = True
            self.start_vote()

            eco = CreateTopicAndChargeUseCase(cost_points=0).execute(
                db=self.group.db,
                group_id=self.group.group_id,
                user_id=event.user_id,
                content=proposal.summary,
            )
            if eco.topic_id is None:
                await self.group.send_msg("❌ 议题创建失败，请稍后重试。")
                self.metadata.cancel_session(session_key)
                session_started = False
                return
            topic_id = int(eco.topic_id)
            snapshot_created = self.group.db.create_topic_action_snapshot(
                topic_id=topic_id,
                proposal=proposal,
            )
            if not snapshot_created:
                snapshot = self.group.db.get_topic_action_snapshot(topic_id)
                if snapshot:
                    await self.group.send_msg(
                        f"ℹ️ 相同议题已存在（#{topic_id}，"
                        f"状态：{snapshot['status']}）。"
                    )
                else:
                    await self.group.send_msg(
                        f"ℹ️ 相同议题已存在（#{topic_id}）。"
                    )
                self.metadata.cancel_session(session_key)
                session_started = False
                return

            topic = {
                "content": proposal.summary,
                "topic_id": topic_id,
                "user_id": event.user_id,
                "session_key": session_key,
                "action_type": proposal.action_type,
            }
            self._patch_session(
                session_key,
                step=1,
                patch_data={
                    "topic": topic,
                    "proposal": proposal.to_dict(),
                },
            )
            await self.group.send_msg(
                f"✅ 议题已创建（#{topic_id}）：{proposal.summary}"
            )

            vote_time = 60 * 60
            self._patch_session(
                session_key,
                step=2,
                patch_data={"vote_time": vote_time},
                ttl_seconds=vote_time + 300,
            )

            if not self.vote_manager.options:
                self.strategy.setup_options(self.vote_manager)

            def _award(_user_id: int, _choice: int) -> bool:
                result = AwardHonorForTopicVoteUseCase(
                    honor_per_vote=1
                ).execute(
                    db=self.group.db,
                    group_id=self.group.group_id,
                    user_id=_user_id,
                    topic_id=topic_id,
                    choice=_choice,
                )
                return result.awarded

            private_vote_id = session_key
            register_private_vote(
                ActivePrivateVote(
                    vote_id=private_vote_id,
                    group_id=self.group.group_id,
                    title=proposal.summary,
                    options={
                        idx: info["option"]
                        for idx, info in self.vote_manager.options.items()
                    },
                    vote_manager=self.vote_manager,
                    on_vote_success=_award,
                )
            )
            await self.group.send_msg(
                self._build_vote_prompt(
                    proposal,
                    vote_time,
                    has_active_mutes=await group_has_active_mutes(
                        self.group
                    ),
                )
            )
            matcher = on_alconna(Alconna(r"re:^\d+$"))

            matcher.append_handler(
                build_vote_handler(
                    self.vote_manager,
                    self.group,
                    on_vote_success=_award,
                )
            )
            await wait_for_condition(
                lambda: (
                    len(self.vote_manager.voted_users)
                    < self.strategy.get_full()
                ),
                vote_time,
            )

            passed = self.strategy.passed(self.vote_manager)
            action_result = None
            side_effect_applied = None
            if passed:
                if _reserve_side_effect(
                    self.metadata,
                    action="topic_action_execute",
                    session_key=session_key,
                    actor_id=event.user_id,
                    subject_type="topic",
                    subject_id=str(topic_id),
                ):
                    action_result = await execute_group_action_proposal(
                        self.group,
                        proposal,
                    )
                    side_effect_applied = action_result.success
                    self.group.db.set_topic_action_status(
                        topic_id=topic_id,
                        status=(
                            "executed"
                            if action_result.success
                            else "failed"
                        ),
                        message=action_result.message,
                    )
                    snapshot_finalized = True
                    _record_side_effect_audit(
                        self.metadata,
                        actor_id=event.user_id,
                        action="topic_action_execute",
                        session_key=session_key,
                        subject_type="topic",
                        subject_id=str(topic_id),
                        result=(
                            "success"
                            if action_result.success
                            else "failure"
                        ),
                        context={
                            "action_type": proposal.action_type,
                            "target_id": proposal.target_id,
                            "voters": len(self.vote_manager.voted_users),
                            "message": action_result.message,
                        },
                    )
                else:
                    side_effect_applied = False
            else:
                self.group.db.set_topic_action_status(
                    topic_id=topic_id,
                    status="rejected",
                    message="投票未通过",
                )
                snapshot_finalized = True

            result = self._build_result_text(
                proposal,
                passed=passed,
                side_effect_applied=side_effect_applied,
                action_message=(
                    action_result.message if action_result else ""
                ),
            )
            await matcher.send(result)
            matcher.destroy()
            matcher = None
            self._finish_vote_session(
                session_key,
                actor_id=event.user_id,
                audit_context={
                    "action_type": proposal.action_type,
                    "voters": len(self.vote_manager.voted_users),
                    "options": self.vote_manager.get_results(),
                },
            )
            session_started = False
        except Exception as exc:
            traceback.print_exc()
            if topic_id and not snapshot_finalized:
                self.group.db.set_topic_action_status(
                    topic_id=topic_id,
                    status="failed",
                    message="投票或动作执行异常",
                )
            if session_started:
                self.metadata.record_audit_event(
                    actor_id=event.user_id,
                    action="vote_error",
                    subject_type="vote",
                    subject_id=session_key,
                    session_key=session_key,
                    result="failure",
                    context={"error": str(exc)},
                )
        finally:
            if matcher is not None:
                try:
                    matcher.destroy()
                except Exception:
                    pass
            if session_started:
                self._finish_vote_session(
                    session_key,
                    actor_id=event.user_id,
                    audit_context={"result": "interrupted"},
                )
            if private_vote_id:
                unregister_private_vote(private_vote_id)
            self.end_vote()

    def _patch_session(
        self,
        session_key: str,
        *,
        step: int,
        patch_data,
        ttl_seconds=None,
    ) -> None:
        session = self.metadata.get_session(session_key)
        if not session:
            return
        self.metadata.update_session_step(
            session_key=session_key,
            step=step,
            patch_data=patch_data,
            expected_version=session.version,
            ttl_seconds=ttl_seconds,
        )

    def _finish_vote_session(
        self,
        session_key: str,
        *,
        actor_id: int,
        audit_context,
    ) -> None:
        try:
            self.metadata.finish_vote_session(
                actor_id=actor_id,
                session_key=session_key,
                audit_context=audit_context,
            )
        except Exception:
            traceback.print_exc()

    def _build_vote_prompt(
        self,
        proposal: GroupActionProposal,
        vote_time: int,
        *,
        has_active_mutes: bool = False,
    ) -> str:
        lines = [
            f"🗳️ 议题：{proposal.summary}",
            f"通过后动作：{proposal.label}",
        ]
        if proposal.target_id:
            target_label = (
                "目标消息"
                if proposal.action_type == "essence.set"
                else "目标成员"
            )
            lines.append(f"{target_label}：{proposal.target_id}")
        if proposal.content and proposal.action_type != "topic.record":
            lines.append(f"执行内容：{proposal.content[:300]}")
        if proposal.reason:
            lines.append(f"理由：{proposal.reason[:300]}")
        if proposal.duration_seconds:
            lines.append(f"禁言时长：{proposal.duration_seconds} 秒")
        lines.extend(
            [
                "1. 同意；2. 不同意。",
                "也可以私聊雪豹发送“投票 1”或“投票 2”。",
                f"投票持续 {vote_time} 秒，"
                f"至少 {self.strategy.get_full()} 人参与才有效。",
                "投票通过后雪豹只会执行上方已冻结的动作，不会追加其他操作。",
            ]
        )
        if has_active_mutes:
            lines.append("已禁言群友可以私信雪豹投票。")
        return "\n".join(lines)

    def _build_result_text(
        self,
        proposal: GroupActionProposal,
        *,
        passed: bool,
        side_effect_applied,
        action_message: str,
    ) -> str:
        lines = [f"议题：{proposal.summary}", "票型："]
        for idx, option in self.vote_manager.options.items():
            lines.append(
                f"{idx}. {option['option']}：{option['votes']}票"
            )
        if not passed:
            lines.append("最终结果：议题未通过，未执行任何群操作。")
            return "\n".join(lines)
        if side_effect_applied is True:
            lines.append(f"最终结果：议题通过；{action_message}。")
        elif side_effect_applied is False:
            lines.append("最终结果：该议题动作已经执行过，本次未重复执行。")
        else:
            lines.append(
                f"最终结果：议题通过，但动作未执行。{action_message}"
            )
        return "\n".join(lines)

    def start_vote(self):
        self.group.set_voting(True)

    def end_vote(self):
        self.group.set_voting(False)
