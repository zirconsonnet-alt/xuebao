# Tasks: 机器人治理闭环补齐

**Input**: Design documents from `specs/004-governance-bot-closure/`
**Prerequisites**: `plan.md`, `spec.md`, `research.md`, `data-model.md`, `contracts/governance-bot-closure.md`, `quickstart.md`

**Tests**: Included because the specification defines independent tests and the plan calls for focused governance runtime tests.

**Organization**: Tasks are grouped by user story so each story can be implemented and tested independently after the foundational phase.

## Phase 1: Setup

**Purpose**: Prepare shared constants and test entry points without changing behavior yet.

- [X] T001 [P] Add governance closure labels, payload keys, and allowed enum values in `src/vendors/nonebot_plugin_law/governance/spec.py`
- [X] T002 [P] Create empty focused runtime test module for deadline and periodic closure checks in `tests/test_governance_bot_closure_deadline_runtime.py`
- [X] T003 [P] Create empty focused runtime test module for delivery and fallback records in `tests/test_governance_bot_closure_delivery_runtime.py`
- [X] T004 [P] Create empty focused runtime test module for anonymous audit lifecycle in `tests/test_governance_bot_closure_audit_runtime.py`
- [X] T005 [P] Create empty focused runtime test module for elder council closure records in `tests/test_governance_bot_closure_elder_runtime.py`

---

## Phase 2: Foundational

**Purpose**: Shared storage, audit, formatting, and command scaffolding required by every story.

**Critical**: No user story implementation should start until this phase is complete.

- [X] T006 Add storage helpers for reading and writing closure payload sections in `src/vendors/nonebot_plugin_law/governance/storage.py`
- [X] T007 Add storage helpers for appending closure audit summaries without exposing restricted evidence in `src/vendors/nonebot_plugin_law/governance/storage.py`
- [X] T008 Add shared closure record parsing and validation helpers in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T009 Add shared closure status line formatting helpers in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T010 Add shared user-facing error formatting for forbidden high-risk automatic effects in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T011 Wire placeholder command routes for `治理巡检`, `登记送达`, `补录备援`, `登记匿名审计`, and `登记元老会议事` in `src/services/vote.py`

**Checkpoint**: Closure records can be stored, summarized, and routed, but no story-specific behavior is complete.

---

## Phase 3: User Story 1 - 程序期限推进 (Priority: P1)

**Goal**: Track governance case deadlines, classify due outcomes, remind, and only auto-progress when minimum verifiable conditions are satisfied.

**Independent Test**: Create a governance case with an expired node, run `治理巡检`, and verify due status, next action, blocked cases, and allowed progression are reported correctly.

### Tests for User Story 1

- [X] T012 [US1] Add failing tests for expired discussion/defense/vote/review nodes and reminder output in `tests/test_governance_bot_closure_deadline_runtime.py`
- [X] T013 [US1] Add failing tests that blocked high-risk outcomes do not auto-establish or auto-pass in `tests/test_governance_bot_closure_deadline_runtime.py`

### Implementation for User Story 1

- [X] T014 [US1] Implement deadline extraction from existing governance case payloads in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T015 [US1] Implement due outcome classification for remind-only, auto-progress allowed, blocked, and handoff-required in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T016 [US1] Implement `治理巡检 [案件ID]` scan behavior and audit summaries in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T017 [US1] Wire `治理巡检 [案件ID]` command parsing and response sending in `src/services/vote.py`
- [X] T018 [US1] Extend `治理状态` output with open due, overdue, blocked, and handoff-required deadline items in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T019 [US1] Run deadline closure tests and update assertions in `tests/test_governance_bot_closure_deadline_runtime.py`

**Checkpoint**: User Story 1 is independently functional and can be validated through `治理巡检` and `治理状态`.

---

## Phase 4: User Story 2 - 周期巡检提醒 (Priority: P2)

**Goal**: Surface active confirmation, technical custodian registration, first election/by-election, migration ratification, and review-cycle obligations.

**Independent Test**: Set overdue or near-due periodic obligations and verify one status query lists obligation type, basis, responsible role, and suggested action.

### Tests for User Story 2

- [X] T020 [US2] Add failing tests for active confirmation, technical custodian refresh, and ratification/review due prompts in `tests/test_governance_bot_closure_deadline_runtime.py`

### Implementation for User Story 2

- [X] T021 [US2] Implement periodic obligation extraction from member, custodian, backup, election, migration, and review state in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T022 [US2] Persist last prompted and refreshed timestamps for periodic obligations in `src/vendors/nonebot_plugin_law/governance/storage.py`
- [X] T023 [US2] Extend `治理巡检` to include periodic obligations and duplicate-reminder suppression in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T024 [US2] Extend `治理状态` output with overdue and near-due periodic obligations in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T025 [US2] Register optional runtime scan callback using existing scheduler facade in `src/services/vote.py`
- [X] T026 [US2] Run periodic obligation tests and update assertions in `tests/test_governance_bot_closure_deadline_runtime.py`

**Checkpoint**: User Story 2 is independently visible through `治理巡检` and `治理状态`.

---

## Phase 5: User Story 3 - 送达与备援补录 (Priority: P3)

**Goal**: Record delivery attempts and manual fallback supplements with enough detail for review while keeping privacy restrictions intact.

**Independent Test**: Register delivery attempts and one manual fallback supplement for a major procedure, then query the case/status summary and confirm all required fields and review routes are present.

### Tests for User Story 3

- [X] T027 [US3] Add failing tests for successful, failed, and alternate delivery records in `tests/test_governance_bot_closure_delivery_runtime.py`
- [X] T028 [US3] Add failing tests for manual fallback supplement summaries and privacy marking in `tests/test_governance_bot_closure_delivery_runtime.py`

### Implementation for User Story 3

- [X] T029 [US3] Implement delivery record validation and deemed-delivery calculation in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T030 [US3] Implement delivery and fallback supplement persistence helpers in `src/vendors/nonebot_plugin_law/governance/storage.py`
- [X] T031 [US3] Implement `登记送达` handler and case summary integration in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T032 [US3] Implement `补录备援` handler and robot/manual record difference labeling in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T033 [US3] Wire `登记送达` and `补录备援` command parsing in `src/services/vote.py`
- [X] T034 [US3] Run delivery and fallback tests in `tests/test_governance_bot_closure_delivery_runtime.py`

**Checkpoint**: User Story 3 can be tested without anonymous audit or elder council work.

---

## Phase 6: User Story 4 - 匿名审计生命周期 (Priority: P4)

**Goal**: Track anonymous vote public summaries, audit events, retention windows, extension reasons, and disposal status without exposing personal vote direction.

**Independent Test**: Complete an anonymous governance vote, register an audit, query public summary, and verify only statistics and lifecycle state are visible.

### Tests for User Story 4

- [X] T035 [US4] Add failing tests for anonymous result summary privacy in `tests/test_governance_bot_closure_audit_runtime.py`
- [X] T036 [US4] Add failing tests for audit opening, extension, deletion, and irreversible anonymization state in `tests/test_governance_bot_closure_audit_runtime.py`

### Implementation for User Story 4

- [X] T037 [US4] Implement anonymous audit lifecycle persistence helpers in `src/vendors/nonebot_plugin_law/governance/storage.py`
- [X] T038 [US4] Implement `登记匿名审计` handler with allowed reasons, auditors, retention, and disposal validation in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T039 [US4] Extend anonymous vote result/status summaries to show audit lifecycle without personal vote direction in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T040 [US4] Wire `登记匿名审计` command parsing in `src/services/vote.py`
- [X] T041 [US4] Run anonymous audit lifecycle tests in `tests/test_governance_bot_closure_audit_runtime.py`

**Checkpoint**: User Story 4 satisfies anonymous protection and review lifecycle requirements independently.

---

## Phase 7: User Story 5 - 元老会议事留痕 (Priority: P5)

**Goal**: Record elder council collective procedure facts, distinguish individual opinions, calculate thresholds, and surface timeout or transfer paths.

**Independent Test**: Register an elder council matter with participants, recusals, votes, and no responses, then query whether a collective decision, timeout, no quorum, or transfer path exists.

### Tests for User Story 5

- [X] T042 [US5] Add failing tests for valid elder council collective decision threshold detection in `tests/test_governance_bot_closure_elder_runtime.py`
- [X] T043 [US5] Add failing tests for single-member opinion, timeout, no quorum, and transfer path output in `tests/test_governance_bot_closure_elder_runtime.py`

### Implementation for User Story 5

- [X] T044 [US5] Implement elder council record persistence helpers in `src/vendors/nonebot_plugin_law/governance/storage.py`
- [X] T045 [US5] Implement elder council threshold, recusal, timeout, and transfer classification in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T046 [US5] Implement `登记元老会议事` handler and status summary integration in `src/vendors/nonebot_plugin_law/governance/manager.py`
- [X] T047 [US5] Wire `登记元老会议事` command parsing in `src/services/vote.py`
- [X] T048 [US5] Run elder council closure tests in `tests/test_governance_bot_closure_elder_runtime.py`

**Checkpoint**: User Story 5 can distinguish individual elder statements from collective decisions and timeout transfers.

---

## Phase 8: Polish & Cross-Cutting

**Purpose**: Validate the complete closure flow and update feature-facing documentation.

- [X] T049 [P] Update implementation notes and manual verification steps in `specs/004-governance-bot-closure/quickstart.md`
- [X] T050 Run all 004 closure tests in `tests/test_governance_bot_closure_deadline_runtime.py`, `tests/test_governance_bot_closure_delivery_runtime.py`, `tests/test_governance_bot_closure_audit_runtime.py`, and `tests/test_governance_bot_closure_elder_runtime.py`
- [X] T051 Run existing governance regression tests in `tests/test_governance_runtime_gap_*.py` and `tests/test_governance_*_runtime.py`
- [X] T052 Check that no new Python file adds `from __future__ import annotations` in `src/vendors/nonebot_plugin_law/governance/manager.py`, `src/vendors/nonebot_plugin_law/governance/storage.py`, `src/vendors/nonebot_plugin_law/governance/spec.py`, and `src/services/vote.py`
- [X] T053 Review public output strings for anonymous vote privacy and high-risk handoff wording in `src/vendors/nonebot_plugin_law/governance/manager.py`

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1 Setup**: No dependencies.
- **Phase 2 Foundational**: Depends on Phase 1; blocks all user stories.
- **US1 程序期限推进**: Starts after Phase 2 and is the MVP.
- **US2 周期巡检提醒**: Starts after Phase 2; can share scan/status helpers with US1.
- **US3 送达与备援补录**: Starts after Phase 2; independent from US4 and US5.
- **US4 匿名审计生命周期**: Starts after Phase 2; depends only on existing vote records and foundational privacy helpers.
- **US5 元老会议事留痕**: Starts after Phase 2; independent from delivery and anonymous audit work.
- **Phase 8 Polish**: Starts after selected user stories are complete.

### User Story Dependencies

- **US1 (P1)**: No dependency on other user stories.
- **US2 (P2)**: Can be implemented after Phase 2; benefits from US1 scan output but remains independently testable.
- **US3 (P3)**: No dependency on US1/US2 beyond shared storage and formatting helpers.
- **US4 (P4)**: No dependency on US3/US5 beyond shared privacy and audit helpers.
- **US5 (P5)**: No dependency on US3/US4 beyond shared storage and status helpers.

### Parallel Opportunities

- T001-T005 can run in parallel.
- After Phase 2, US3, US4, and US5 can proceed in parallel because they primarily touch different test files and separate handler paths.
- Different user story test files can be prepared in parallel before their implementation tasks.
- Final documentation update T049 can run in parallel with validation once behavior is stable.

---

## Parallel Examples

### User Story 3

```text
Task: T027 Add delivery record tests in tests/test_governance_bot_closure_delivery_runtime.py
Task: T028 Add fallback supplement tests after T027 in tests/test_governance_bot_closure_delivery_runtime.py
```

### User Story 4

```text
Task: T035 Add anonymous result privacy tests in tests/test_governance_bot_closure_audit_runtime.py
Task: T036 Add audit lifecycle state tests after T035 in tests/test_governance_bot_closure_audit_runtime.py
```

### User Story 5

```text
Task: T042 Add collective decision tests in tests/test_governance_bot_closure_elder_runtime.py
Task: T043 Add opinion/timeout/no-quorum tests after T042 in tests/test_governance_bot_closure_elder_runtime.py
```

---

## Implementation Strategy

### MVP First

1. Complete Phase 1 and Phase 2.
2. Complete US1 only.
3. Validate `治理巡检` and `治理状态` for due, overdue, blocked, and handoff-required deadline items.
4. Stop and confirm before adding broader closure areas if needed.

### Incremental Delivery

1. Deliver US1: deadline closure scan.
2. Add US2: periodic governance obligations.
3. Add US3: delivery and manual fallback supplement records.
4. Add US4: anonymous audit lifecycle.
5. Add US5: elder council procedural record closure.
6. Run Phase 8 validation across closure and existing governance runtime tests.

### Notes

- Keep changes inside the files listed by each task unless a test proves a missing dependency.
- Do not introduce automatic platform owner transfer, group creation, member invitation, or substantive adjudication.
- Do not expose anonymous vote direction or raw sensitive evidence in public output.
- Do not add `from __future__ import annotations` to any Python file.
