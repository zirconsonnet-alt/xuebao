# Data Model: 治理运行时补缺

## 活跃确认记录

表示一次周期性或重大事项前置的活跃确认流程。

**Fields**:

- `case_id`: 对应 `governance_cases.case_id`。
- `case_type`: `active_confirmation`。
- `scope`: `periodic` 或 `major_procedure`。
- `started_at` / `ends_at`: 确认起止时间。
- `candidate_member_ids`: 本次待确认成员。
- `already_active_member_ids`: 近 30 日已有可核验活动者。
- `confirmed_member_ids`: 期内完成确认者。
- `deferred_threshold_member_ids`: 暂缓计入投票人数门槛分母者。
- `recovered_member_ids`: 确认期或投票期恢复者。
- `summary_ref`: 公示摘要引用。

**Validation Rules**:

- 暂缓计入不等于禁权，不能删除成员身份。
- 恢复确认必须记录恢复时间，用于判断是否触发重新公示或顺延。
- 周期性确认不得覆盖重大事项单独名册确认的门槛快照。

**State Transitions**:

```text
active -> confirmation_open -> closed
active -> cancelled
```

## 选民名册确认案件

表示某次重大事项投票前的名册确认流程。

**Fields**:

- `case_id`: 对应 `governance_cases.case_id`。
- `case_type`: `voter_roster_confirmation`。
- `linked_case_id`: 关联的表决、弹劾、重组、处分、迁移或追认案件。
- `procedure_type`: 重大事项类型。
- `notice_roster_snapshot_at`: 投票公告前 12 小时名册快照时间。
- `roster_member_ids`: 名册成员。
- `roster_count_a`: 公告前名册人数 A。
- `deferred_count_b`: 暂缓计入人数 B。
- `excluded_count_x`: 依法不计入本案基数人数 X。
- `threshold_denominator`: `A - B - X`。
- `publicity_started_at` / `publicity_ends_at`: 公示期。
- `objection_ends_at`: 异议期。
- `objections`: 资格异议列表。
- `disputed_member_ids`: 投票前无法核验完毕的争议成员。
- `extension_notice`: 重新公示或顺延说明。

**Relationships**:

- 属于一个后续治理投票案件。
- 可引用一个活跃确认记录作为前置来源。
- 可被投票计算摘要引用。

**Validation Rules**:

- 门槛基数一经确认，不因投票期恢复成员回溯提高。
- 投票前无法核验的账号允许投票，但必须进入争议票状态。
- 恢复确认人数超过规则阈值时，必须生成重新公示或顺延提示。

**State Transitions**:

```text
active -> roster_publicity -> objection_review -> ready_for_vote -> closed
active -> roster_publicity -> extended_publicity -> ready_for_vote -> closed
active -> cancelled
```

## 投票计算摘要

表示一次治理投票的可复核结果。

**Fields**:

- `linked_case_id`: 被计算的治理案件。
- `roster_confirmation_case_id`: 关联名册确认案件。
- `roster_count_a`: 名册人数 A。
- `deferred_count_b`: 暂缓计入人数 B。
- `excluded_count_x`: 依法排除人数 X。
- `threshold_denominator`: 投票人数门槛分母。
- `turnout_threshold_formula`: 人数门槛公式。
- `actual_turnout`: 实际投票人数。
- `approve_count` / `reject_count` / `abstain_count`: 赞成、反对、弃权。
- `invalid_count`: 无效票。
- `disputed_count`: 争议票。
- `valid_vote_count`: `approve_count + reject_count`。
- `approval_ratio`: 赞成比例。
- `turnout_passed`: 是否达到人数门槛。
- `approval_passed`: 是否达到赞成门槛。
- `including_disputes_view`: 包含争议票的统计与结论。
- `excluding_disputes_view`: 排除争议票的统计与结论。
- `final_conclusion`: 最终结论。
- `review_due_at`: 异议/复核期限。
- `audit_boundary`: 匿名票审计边界摘要。

**Validation Rules**:

- 公开摘要不得公开匿名个人票向。
- 争议票足以影响结果时，最终结论必须进入待复核或暂停确认状态。
- 百分比门槛按章程向上取整。

## 迁移承接案件

表示一次群迁移、备份群临时承接或正式追认程序。

**Fields**:

- `case_id`: 对应 `governance_cases.case_id`。
- `case_type`: `migration_succession`。
- `trigger_kind`: `planned_migration`、`emergency_backup_first` 或 `legitimacy_transfer`。
- `crisis_facts`: 技术保管危机、平台风险或原群阻断事实摘要。
- `new_group_info`: 新群地址或取得方式的公开摘要。
- `permission_arrangement`: 新群权限安排。
- `record_preservation_plan`: 旧群记录保全方式。
- `ratification_due_at`: 追认期限。
- `original_group_status`: 原群治理正当性状态。
- `successor_group_status`: 新群/备份群承接资格状态。
- `handoff_actions`: 待平台群主、技术保管人或人工主持人接力动作。
- `result_summary`: 通过、未通过、仅保全或待复核说明。

**Validation Rules**:

- 正式追认前不得把备份群标记为新共同体正统。
- 未通过时，原群治理正当性保持不变。
- 若原群不可公告，必须记录替代通知方式和失败原因。

**State Transitions**:

```text
active -> notice_and_preservation -> ratification_pending -> voting -> approved
active -> notice_and_preservation -> ratification_pending -> voting -> rejected
active -> emergency_backup_open -> ratification_pending -> voting -> approved
active -> emergency_backup_open -> ratification_pending -> voting -> rejected
```

## 技术保管登记

表示一条当前或历史有效的技术保管信息。

**Fields**:

- `case_id`: 登记或更新来源案件。
- `case_type`: `technical_custodian_registration`。
- `custodian_user_id`: 保管人。
- `account_scope`: 平台账号、机器人账号、后台、日志、备份渠道等范围摘要。
- `permission_scope`: owner、admin、密钥保管、日志保管、备份入口保管等权限摘要。
- `secret_state_summary`: 密钥/令牌状态摘要，不含明文。
- `handover_obligation`: 交接义务。
- `review_channel`: 复核渠道。
- `registered_at`: 登记时间。
- `expires_at`: 下次更新期限。
- `status`: `active`、`superseded`、`overdue`、`disputed`、`revoked`。

**Validation Rules**:

- 不保存密钥、令牌、后台密码明文。
- 同一保管范围有新有效登记时，旧登记应标记为 `superseded`。
- 超过登记周期未更新时，状态查询必须展示超期告警。

## 技术交接请求

表示一次围绕平台控制权、关键凭据或日志保管的交接请求。

**Fields**:

- `case_id`: 对应 `governance_cases.case_id`。
- `case_type`: `technical_handover_request`。
- `target_custodian_user_id`: 被请求交接者。
- `requester_id`: 发起者。
- `request_reason`: 请求原因。
- `requested_scope`: 交接范围。
- `response_due_at`: 响应期限。
- `public_summary`: 公开可见摘要。
- `response_status`: `pending`、`accepted`、`refused`、`timed_out`、`escalated`、`closed`。
- `next_procedure`: 待复核、方舟计划、迁移、权限交接或无。

**Validation Rules**:

- 拒绝或逾期不能自动产生最终处分，只能记录并转入相应后续程序。
- 公开摘要不得泄露凭据或隐私。

## 备援留痕记录

表示机器人失效、原群不可用或人工见证时形成的最小可核验记录。

**Fields**:

- `case_id`: 可关联治理案件；无案件时先生成独立备援摘要。
- `record_kind`: 名册、投票、迁移、追认、技术交接或其他。
- `host_user_id`: 临时主持人。
- `witness_user_ids`: 见证人。
- `source_channel`: 原群、备份渠道或站外通知摘要。
- `record_summary`: 人工记录摘要。
- `raw_record_location`: 原始记录保存位置摘要，不公开敏感材料。
- `replay_required`: 是否需要机器人恢复后补录。
- `replayed_at`: 补录时间。
- `risk_notice`: 审计边界和风险说明。

**Validation Rules**:

- 匿名票向与身份映射不得在普通查询中公开。
- 机器人恢复后应提示补录名册、投票、迁移或追认结果。
