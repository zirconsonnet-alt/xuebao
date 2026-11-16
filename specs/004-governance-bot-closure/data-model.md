# Data Model: 机器人治理闭环补齐

## 程序期限记录

Represents a deadline or timed procedural obligation attached to a governance case.

**Fields**:

- `case_id`: governance case identifier.
- `case_type`: existing governance case type.
- `node`: procedural node, such as review, discussion, response, defense, vote, result audit, correction, or handoff.
- `due_at`: deadline timestamp.
- `source_article`: law article or appendix reference.
- `minimum_conditions`: verifiable requirements that must be satisfied before automatic progression.
- `status`: `pending`, `due_soon`, `due`, `advanced`, `blocked`, `handoff_required`, `closed`.
- `last_reminded_at`: latest reminder timestamp.
- `action_summary`: latest reminder, progression, blocking, or handoff summary.

**Validation**:

- A deadline cannot auto-create sanction, freeze, migration, transfer, or final member-rights effects unless an already valid vote, confirmation, or formal procedure exists.
- Missing minimum verifiable conditions must produce `blocked`, not `advanced`.

## 周期义务记录

Represents recurring governance duties such as active confirmation, major roster confirmation, technical custodian registration refresh, backup channel status, and unresolved review windows.

**Fields**:

- `obligation_type`: active confirmation, major roster confirmation, technical custodian registration, backup channel check, pending review, anonymous audit disposal, or other closure category.
- `scope`: group-level or case-level.
- `last_completed_at`: latest completion timestamp.
- `next_due_at`: next due timestamp.
- `status`: `current`, `due_soon`, `overdue`, `prompted`, `refreshed`.
- `responsible_role`: robot, honor owner, elder council, technical custodian, temporary host, or all voting members.
- `last_prompted_at`: latest prompt timestamp.

**Validation**:

- Periodic prompts cannot change member rights or governance structure by themselves.
- The robot must expose overdue duties in status output until completion or valid supersession.

## 送达记录

Represents attempts to notify a member or participant through allowed channels.

**Fields**:

- `case_id`: related governance case.
- `recipient`: target member or role.
- `method`: group announcement, mention, bot private message, platform private chat, approved backup channel, or manual fallback summary.
- `sent_at`: attempt timestamp.
- `deemed_delivered_at`: computed delivery timestamp when applicable.
- `result`: sent, delivered, failed, alternate_recorded, unavailable.
- `failure_reason`: optional reason for failed attempts.
- `followup_channel`: available defense, review, evidence, or contact channel.
- `operator`: robot, host, elder member, auditor, or manual recorder.

**Validation**:

- A failed delivery must record attempt method, time, result, and reason.
- If the target cannot receive group messages due removal, mute, or platform fault, at least one available follow-up channel must be recorded when procedurally required.

## 人工备援补录记录

Represents manual fallback actions performed while the robot is unavailable or in safety mode.

**Fields**:

- `case_id` or `matter`: related case or matter summary.
- `fallback_type`: roster, vote, notice, sanction summary, review, emergency action, migration/ark notice, or other manual supplement.
- `host`: temporary host or recorder.
- `witnesses`: verifiable witnesses or auditors.
- `started_at`: fallback start timestamp.
- `recorded_at`: supplement timestamp.
- `summary`: minimal procedural summary.
- `affected_records`: affected roster, vote, notice, or execution records.
- `privacy_level`: public summary, limited summary, or restricted evidence summary.
- `review_channel`: objection or review route.

**Validation**:

- Anonymous vote direction and sensitive evidence are not publicly exposed through backup supplements.
- Backup supplements cannot by themselves validate a high-risk action that requires vote, confirmation, review, or ratification.

## 匿名审计生命周期记录

Represents audit and retention metadata for anonymous votes.

**Fields**:

- `case_id`: related vote or case.
- `vote_id`: vote identifier when distinct from case.
- `audit_reason`: suspected duplicate vote, identity dispute, bot fault, tally error, or result-affecting procedural dispute.
- `auditors`: authorized auditors or automatic robot audit.
- `opened_at`: audit opening timestamp.
- `retention_until`: scheduled deletion/anonymization timestamp.
- `extension_reason`: optional reason for extended retention.
- `status`: `retention_active`, `review_extended`, `due_for_disposal`, `anonymized`, `deleted`, `closed`.
- `public_summary`: statistics and outcome without personal vote direction.

**Validation**:

- Public output may include statistics, calculation, error category, impact, and conclusion only.
- Raw anonymous vote direction cannot be exposed to ordinary members, candidates, impeached persons, sanctioned persons, or unrelated parties.

## 元老会议事记录

Represents collective elder council procedural decisions and timeouts.

**Fields**:

- `matter`: case or governance matter.
- `matter_type`: proposal review, complaint, daily management review, emergency proxy, impeachment start, high-risk procedure judgment, authorization confirmation, or ark/technical custody confirmation.
- `initiator`: initiator or submitting party.
- `participants`: participating elder members.
- `recusals`: recused members and reason summary.
- `votes`: approve, reject, abstain, no response, or written confirmation summary.
- `threshold`: required collective threshold.
- `result`: accepted, rejected, supplement_required, transferred, timed_out, no_quorum.
- `reason_summary`: concise reason and article reference.
- `recorded_at`: decision or timeout timestamp.
- `review_channel`: review or bypass path.

**Validation**:

- Single elder member statements are not treated as council decisions unless the constitution explicitly allows that action.
- Timeout transfers must record the next actor/order and cannot erase existing minority opinions.

## 闭环巡检摘要

Represents a generated status view of open closure obligations.

**Fields**:

- `generated_at`: scan timestamp.
- `case_count`: scanned case count.
- `due_items`: due or overdue items.
- `blocked_items`: items blocked by missing minimum conditions.
- `handoff_items`: manual or external platform actions required.
- `privacy_warnings`: records that must remain summarized or restricted.

**Validation**:

- The summary must not reveal anonymous vote direction or sensitive evidence.
- The summary must distinguish valid automatic progression from human handoff.
