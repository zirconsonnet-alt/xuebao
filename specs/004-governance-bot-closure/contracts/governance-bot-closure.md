# Contract: 机器人治理闭环补齐

This contract describes the expected runtime behavior for commands/status surfaces added or extended by this feature. Command names may be wired through the existing bot command registration style, but their user-visible behavior must satisfy these contracts.

## `治理状态`

**Purpose**: Extend current governance status with closure obligations.

**Input**: No arguments.

**Required output**:

- Open governance cases with due or overdue procedural nodes.
- Periodic obligations due within the configured window or already overdue.
- Delivery failures requiring alternate channel or manual supplement.
- Anonymous audit records approaching disposal or requiring extension/deletion/anonymization.
- Elder council matters timed out, lacking quorum, or transferred by rule.
- Manual platform handoff items that the robot cannot perform automatically.

**Must not**:

- Reveal anonymous vote direction.
- Expose raw sensitive evidence.
- Claim a high-risk effect is valid when minimum verifiable conditions are missing.

## `治理巡检 [案件ID]`

**Purpose**: Explicitly scan all governance closure obligations, or one case when an identifier is provided.

**Input**:

- Optional `案件ID`.

**Required behavior**:

- Calculate deadlines and periodic obligations from current governance cases and stored records.
- Classify each due item as remind-only, auto-progress allowed, blocked, or handoff-required.
- Record reminder/progression/blocking summaries in audit logs.
- Avoid duplicate reminders for the same due item within the same reminder window.

**Required output**:

- Count of scanned cases.
- Due/overdue item summaries.
- Items automatically progressed with basis.
- Items blocked by missing minimum verifiable conditions.
- Items requiring human handoff.

## `登记送达 <案件ID> <对象> <方式> <结果> [说明]`

**Purpose**: Record delivery attempts and alternate contact routes.

**Required behavior**:

- Validate that `方式` is one of allowed delivery or backup-channel summaries.
- Store attempt time, operator, result, and optional failure reason.
- Compute deemed-delivered time when the method has a constitution-defined deemed-delivery rule.
- Require a follow-up or review channel when the target cannot receive group notice and the case affects defense/review rights.

**Required output**:

- Delivery record identifier or case summary.
- Deemed-delivered time when applicable.
- Remaining delivery or follow-up requirements.

## `补录备援 <案件ID或事项> <类型> <主持人> <见证人> <摘要>`

**Purpose**: Supplement manual fallback records after robot failure or safety mode.

**Required behavior**:

- Record fallback type, host, witnesses/auditors, affected records, and privacy level.
- Mark records needing later robot reconciliation.
- Preserve anonymous vote and sensitive evidence restrictions.

**Required output**:

- Supplement accepted/rejected status.
- Items still needing review, ratification, or formal procedure.

## `登记匿名审计 <案件ID> <原因> <审计人> [保存至/处理]`

**Purpose**: Track anonymous vote audit opening, extension, and disposal.

**Required behavior**:

- Accept only constitution-recognized audit reasons.
- Require authorized auditors or automatic robot audit context.
- Store retention deadline and extension reason when extended.
- Support final disposal states: deleted or irreversibly anonymized.

**Required output**:

- Public audit summary without personal vote direction.
- Retention/disposal deadline.
- Whether the audit can change the vote result or only confirms no effect.

## `登记元老会议事 <案件ID或事项> <事项类型> <参与/回避/表态摘要> <结论或期限>`

**Purpose**: Record elder council collective actions, timeouts, and transfers.

**Required behavior**:

- Distinguish individual elder statements from valid collective decisions.
- Store participants, recusals, votes/no response, threshold, conclusion, reason, article references, and review path.
- Detect timeout/no quorum outcomes and surface the next valid transfer path.

**Required output**:

- Whether the record is a valid collective decision, timeout, supplement request, or transfer.
- Required next actor when transfer applies.
- Review or bypass route.

## Error Contract

All closure commands must return a concise actionable error when:

- Required identifiers are missing or unknown.
- Minimum verifiable conditions are not met.
- A user requests a forbidden high-risk automatic effect.
- The command would expose anonymous vote direction or restricted evidence.
- The record type requires formal vote, review, ratification, or human handoff instead of robot-only execution.
