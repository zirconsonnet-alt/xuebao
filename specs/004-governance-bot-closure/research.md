# Research: 机器人治理闭环补齐

## Decision: 复用现有治理案件与审计存储

**Decision**: Closure state should live in existing governance runtime records: `governance_cases.payload_json` for case-local state, `audit_events` for append-only trace, and existing vote/member tables for computed facts.

**Rationale**: The law document treats robot records, governance cases, votes, rosters, and audit trails as one procedural record. A parallel store would make reconciliation harder and risk inconsistent authority.

**Alternatives considered**:

- New closure tables for every record type: rejected because current feature is a gap closure, not a separate governance subsystem.
- Markdown-only procedural logs: rejected because the robot must query, remind, and classify deadlines programmatically.

## Decision: 巡检以显式命令为主，调度为辅助

**Decision**: Provide an explicit governance closure scan/status command and allow scheduled reminders to reuse the existing scheduled task facade where already available.

**Rationale**: Manual scans are deterministic in tests and during platform instability. Scheduled scans are useful for reminders but should not be the only way to surface due items.

**Alternatives considered**:

- Scheduler-only closure automation: rejected because missed scheduler ticks would hide deadlines.
- Command-only without scheduled reminders: rejected because the constitution requires periodic and deadline reminders.

## Decision: 期限推进必须分类，不可一律自动成立

**Decision**: A due item is classified as one of: remind-only, auto-progress allowed, blocked pending minimum verifiable conditions, or handoff required. Minimum verifiable conditions must block automatic establishment, passage, freezing, punishment, or restriction effects.

**Rationale**: The constitution repeatedly distinguishes automatic procedural advancement from substantive decisions and high-risk effects.

**Alternatives considered**:

- Always advance after timeout: rejected because it can create invalid sanctions or freezes.
- Never advance after timeout: rejected because it would fail the automatic progression and anti-delay requirements.

## Decision: 送达与备援补录保存最小摘要

**Decision**: Delivery attempts and manual fallback supplements are stored as structured summaries with method, timestamp, actor, result, and follow-up channel. Sensitive evidence and raw external-channel content are not publicly exposed.

**Rationale**: The law requires enough record for review while limiting privacy disclosure.

**Alternatives considered**:

- Store raw screenshots or external messages by default: rejected due privacy and retention risk.
- Only log “已送达”: rejected because it cannot support review of failed or alternate delivery.

## Decision: 匿名票审计生命周期独立记录

**Decision**: Anonymous vote audit metadata must track audit reason, authorized auditors, retention/extension reason, disposal deadline, and final deletion or irreversible anonymization result.

**Rationale**: The constitution permits audit only for specific disputes and requires raw anonymous vote direction to be unavailable to ordinary members after the review window.

**Alternatives considered**:

- Keep raw anonymous票向 indefinitely: rejected due explicit lifecycle requirement.
- Delete immediately after result announcement: rejected because dispute and review periods still need auditability.

## Decision: 元老会议事只记录程序事实与结论

**Decision**: Elder council records capture participants, recusals, votes, timeout, reasons, article references, conclusion, and review channel. The robot may calculate thresholds and record timeout/transfer, but does not decide substantive facts for the council.

**Rationale**: The robot can maintain collective-procedure traceability without replacing the council’s institutional judgment.

**Alternatives considered**:

- Treat any elder member statement as council decision: rejected by the constitution.
- Require a new meeting subsystem before any record: rejected as over-scoped; existing governance case payload and audit trail can represent the needed facts.

## Decision: 测试覆盖按闭环风险分组

**Decision**: Add focused runtime tests for deadlines/periodic scan, delivery and backup supplement, anonymous audit lifecycle, and elder council records. Keep existing governance regression tests unchanged.

**Rationale**: These are the gaps most likely to produce invalid governance effects if wrong.

**Alternatives considered**:

- One broad integration test: rejected because failure localization would be poor.
- Only snapshot status output tests: rejected because state transitions and blocking rules must be verified.
