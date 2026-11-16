# Tasks: 治理运行时补缺

**Input**: Design documents from `specs/003-governance-runtime-gap/`
**Prerequisites**: `plan.md`, `spec.md`, `research.md`, `data-model.md`, `contracts/governance-runtime-gap.md`, `quickstart.md`

**Tests**: 本功能规格包含独立测试与验收场景，因此每个用户故事先补测试任务，再补实现任务。

**Organization**: 任务按用户故事拆分，保证每个故事可独立实现、独立验证。

## Phase 1: Setup

**Purpose**: 注册新治理运行时类型和共享配置入口

- [X] T001 Add new governance case type labels and default timing constants in `src/vendors/nonebot_plugin_law/spec.py`

---

## Phase 2: Foundational

**Purpose**: 先补所有用户故事共享的解析、payload、计票和审计基础

**Critical**: 完成本阶段后再开始任一用户故事实现。

- [X] T002 Add shared pipe-field parsing, duration/deadline parsing, case reference parsing, and sensitive-secret detection helpers in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T003 Add storage helpers for listing and updating runtime-gap governance cases by case type and payload fields in `src/vendors/nonebot_plugin_law/governance/storage.py`
- [X] T004 Add shared audit payload helpers for runtime-gap status changes and manual backup traces in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T005 Add shared threshold, denominator, ceil-ratio, and disputed-view calculation helpers in `src/vendors/nonebot_plugin_law/governance/manager.py`

**Checkpoint**: 共享基础完成，新 case type 可被统一创建、查询、推进和摘要化。

---

## Phase 3: User Story 1 - 名册确认治理 (Priority: P1) MVP

**Goal**: 支持活跃确认、重大事项名册确认、资格异议、争议票封存和统一投票计算摘要。

**Independent Test**: 独立完成一次重大事项的活跃确认、名册公示、异议受理、争议票处理和门槛计算，并给出可复核结果摘要。

### Tests for User Story 1

- [X] T006 [P] [US1] Add active confirmation and roster publicity runtime tests in `tests/test_governance_runtime_gap_roster_runtime.py`
- [X] T007 [P] [US1] Add disputed vote dual-view and threshold summary runtime tests in `tests/test_governance_runtime_gap_tally_runtime.py`

### Implementation for User Story 1

- [X] T008 [US1] Implement `create_active_confirmation_command` and active roster snapshot payload creation in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T009 [US1] Implement `create_voter_roster_confirmation_command` with A-B-X denominator, publicity window, objection window, and linked-case fields in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T010 [US1] Implement `create_roster_objection_command` and unresolved-dispute tracking in roster confirmation payloads in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T011 [US1] Implement disputed voter lookup and disputed vote preservation helpers in `src/vendors/nonebot_plugin_law/governance/storage.py`
- [X] T012 [US1] Extend governance vote finalization to produce unified calculation summaries with included/excluded disputed views in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T013 [US1] Wire `发起活跃确认`, `发起名册确认`, `名册异议`, and `治理投票结果` service commands in `src/services/vote.py`
- [X] T014 [US1] Run US1 targeted tests with `poetry run pytest tests/test_governance_runtime_gap_roster_runtime.py tests/test_governance_runtime_gap_tally_runtime.py`

**Checkpoint**: US1 可独立交付，重大事项投票前置名册和投票结果摘要可闭环。

---

## Phase 4: User Story 2 - 迁移与备份群承接 (Priority: P2)

**Goal**: 支持迁移/备份群承接治理正当性案件，记录危机事实、通知、追认、旧群保全和承接结果。

**Independent Test**: 独立从发起迁移动议到形成新群承接或未通过结果，完整查询状态、原因和后续要求。

### Tests for User Story 2

- [X] T015 [P] [US2] Add migration succession creation and ratification result tests in `tests/test_governance_runtime_gap_migration_runtime.py`
- [X] T016 [P] [US2] Add emergency backup-first and owner-level handoff tests in `tests/test_governance_runtime_gap_backup_runtime.py`

### Implementation for User Story 2

- [X] T017 [US2] Implement migration request parsing and `create_migration_succession_command` in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T018 [US2] Implement `register_backup_first_command` with temporary backup channel status and ratification deadline payloads in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T019 [US2] Extend `advance_case_command` and migration vote finalization for approved/rejected successor legitimacy states in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T020 [US2] Implement owner-level platform handoff action records for migration and backup outcomes in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T021 [US2] Add migration and backup status lines to governance status and case summaries in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T022 [US2] Wire `发起迁移承接` and `登记备份群先行` service commands in `src/services/vote.py`
- [X] T023 [US2] Run US2 targeted tests with `poetry run pytest tests/test_governance_runtime_gap_migration_runtime.py tests/test_governance_runtime_gap_backup_runtime.py`

**Checkpoint**: US2 可独立交付，迁移/备份群承接程序可查询、可追认、可失败留痕。

---

## Phase 5: User Story 3 - 技术保管人与交接登记 (Priority: P3)

**Goal**: 支持技术保管登记、交接请求、超期告警和治理状态查询。

**Independent Test**: 独立完成一次技术保管人登记、一次交接请求和一次状态查询，并留下可复核记录。

### Tests for User Story 3

- [X] T024 [P] [US3] Add technical custodian registration and status query tests in `tests/test_governance_runtime_gap_custodian_runtime.py`
- [X] T025 [P] [US3] Add technical handover refusal and timeout tests in `tests/test_governance_runtime_gap_handover_runtime.py`

### Implementation for User Story 3

- [X] T026 [US3] Implement technical custodian parser and plaintext secret rejection in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T027 [US3] Implement `register_technical_custodian_command` with active/superseded/overdue registration payloads in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T028 [US3] Implement `create_technical_handover_request_command` with pending/refused/timed-out/escalated states in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T029 [US3] Add current custodian, registration age, overdue alert, and handover status lines to `show_status` in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T030 [US3] Wire `登记技术保管人` and `发起技术交接` service commands in `src/services/vote.py`
- [X] T031 [US3] Run US3 targeted tests with `poetry run pytest tests/test_governance_runtime_gap_custodian_runtime.py tests/test_governance_runtime_gap_handover_runtime.py`

**Checkpoint**: US3 可独立交付，技术保管状态可查询、交接争议可留痕。

---

## Phase 6: Polish & Cross-Cutting

**Purpose**: 回归、文档对齐和跨故事边界检查

- [X] T032 [P] Update command names or verification steps if implementation differs from the plan in `specs/003-governance-runtime-gap/quickstart.md`
- [X] T033 [P] Review runtime contract wording against implemented command names in `specs/003-governance-runtime-gap/contracts/governance-runtime-gap.md`
- [X] T034 Run existing governance regression tests with `poetry run pytest tests/test_governance_proposal_runtime.py tests/test_governance_elder_reboot_runtime.py tests/test_governance_daily_management_runtime.py`
- [X] T035 Run all runtime-gap tests with `poetry run pytest tests/test_governance_runtime_gap_group_a.py tests/test_governance_runtime_gap_roster_runtime.py tests/test_governance_runtime_gap_tally_runtime.py tests/test_governance_runtime_gap_migration_runtime.py tests/test_governance_runtime_gap_backup_runtime.py tests/test_governance_runtime_gap_custodian_runtime.py tests/test_governance_runtime_gap_handover_runtime.py`
- [X] T036 Verify changed Python files do not add `from __future__ import annotations` in `src/vendors/nonebot_plugin_law/governance/manager.py`, `src/vendors/nonebot_plugin_law/governance/storage.py`, `src/vendors/nonebot_plugin_law/spec.py`, and `src/services/vote.py`

---

## Dependencies & Execution Order

### Phase Dependencies

- **Setup (Phase 1)**: No dependencies.
- **Foundational (Phase 2)**: Depends on Phase 1 and blocks all user stories.
- **US1 (Phase 3)**: Depends on Phase 2; recommended MVP.
- **US2 (Phase 4)**: Depends on Phase 2; can be implemented after or alongside US1, but final regression should include US1 tally behavior.
- **US3 (Phase 5)**: Depends on Phase 2; can be implemented after or alongside US1/US2.
- **Polish (Phase 6)**: Depends on all selected user stories.

### User Story Dependencies

- **US1**: No dependency on US2/US3.
- **US2**: No functional dependency on US1, but should reuse shared case summary and owner-handoff helpers from Phase 2.
- **US3**: No functional dependency on US1/US2, but should reuse shared case and status formatting from Phase 2.

### Within Each User Story

- Tests first, and they should fail before implementation.
- Storage/helper tasks before manager command logic when both are needed.
- Manager command logic before service command wiring.
- Command wiring before targeted pytest verification.

---

## Parallel Opportunities

- T006 and T007 can be written in parallel because they target separate test files.
- T015 and T016 can be written in parallel because they target separate test files.
- T024 and T025 can be written in parallel because they target separate test files.
- T032 and T033 can be done in parallel after implementation because they target separate documentation files.
- After Phase 2, US1/US2/US3 test-writing can begin in parallel; implementation in `manager.py` should be coordinated because most story logic touches the same file.

## Parallel Example: User Story 1

```text
Task: "Add active confirmation and roster publicity runtime tests in tests/test_governance_runtime_gap_roster_runtime.py"
Task: "Add disputed vote dual-view and threshold summary runtime tests in tests/test_governance_runtime_gap_tally_runtime.py"
```

## Parallel Example: User Story 2

```text
Task: "Add migration succession creation and ratification result tests in tests/test_governance_runtime_gap_migration_runtime.py"
Task: "Add emergency backup-first and owner-level handoff tests in tests/test_governance_runtime_gap_backup_runtime.py"
```

## Parallel Example: User Story 3

```text
Task: "Add technical custodian registration and status query tests in tests/test_governance_runtime_gap_custodian_runtime.py"
Task: "Add technical handover refusal and timeout tests in tests/test_governance_runtime_gap_handover_runtime.py"
```

---

## Implementation Strategy

### MVP First

1. Complete Phase 1 and Phase 2.
2. Complete Phase 3 / US1 only.
3. Stop and validate US1 targeted tests plus existing governance proposal regression.
4. Ship US1 if urgent; it closes the biggest governance execution gap.

### Incremental Delivery

1. US1: 名册确认与投票计算闭环.
2. US2: 迁移/备份群承接闭环.
3. US3: 技术保管登记与交接闭环.
4. Run Phase 6 regression before considering the feature complete.

### Notes

- `[P]` means the task can be worked on in parallel without touching the same file.
- `[US1]`, `[US2]`, `[US3]` map to the user stories in `spec.md`.
- Keep runtime state in existing governance cases and payloads unless implementation proves a minimal schema change is unavoidable.
- Do not add `from __future__ import annotations` to any Python file.
