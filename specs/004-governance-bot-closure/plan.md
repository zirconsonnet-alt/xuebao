# Implementation Plan: 机器人治理闭环补齐

**Branch**: `004-governance-bot-closure` | **Date**: 2026-04-30 | **Spec**: [spec.md](./spec.md)
**Input**: Feature specification from `specs/004-governance-bot-closure/spec.md`

## Summary

补齐机器人在《群宪法及治理条例》下应承担但尚未完整自动化的治理闭环能力：程序期限与周期义务巡检、送达记录、人工备援补录、匿名投票审计生命周期、元老会议事留痕。实现上复用现有治理案件、投票、审计事件和调度基础设施，在既有 `governance_cases.payload_json`、投票记录、`audit_events` 和状态摘要上扩展，不引入平行治理系统，不替代元老会或全体成员作实体裁判，不自动转移平台最高控制权、创建新群或拉人。

## Technical Context

**Language/Version**: Python 3.12+  
**Primary Dependencies**: NoneBot2, OneBot V11, nonebot_plugin_law governance runtime, existing vote and scheduled task helpers  
**Storage**: Existing SQLite-backed `GroupDatabase`; reuse `governance_cases`, `governance_case_votes`, `audit_events`, `member_profiles`, `governance_roles`, `governance_freeze_locks` before adding schema  
**Testing**: pytest, pytest-asyncio, existing FakeGroup/runtime governance fixtures  
**Target Platform**: NoneBot group governance bot  
**Project Type**: Single Python bot/service package  
**Performance Goals**: Governance status and explicit closure scan complete within one command response for current group scale; scheduled reminders must avoid duplicate spam for the same due item  
**Constraints**: 最小必要改动；不得添加 `from __future__ import annotations`；不得公开匿名票向；不得保存明文密钥或不必要隐私原件；不得自动进行平台最高控制权转移、解散、迁移、新群创建或成员拉取；机器人只做程序判断、记录、提醒和有效决定执行  
**Scale/Scope**: One active group governance runtime, 5 user stories, 22 functional requirements, 6 closure record entities

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

The repository constitution is still the template placeholder, so no additional project-level gate is enforceable. This plan applies the active AGENTS constraints as the practical constitution for this feature:

- Scope remains limited to the current Spec Kit feature and governance bot closure behavior.
- Runtime code is not changed during planning.
- Existing governance runtime concepts are reused before introducing new storage or abstractions.
- High-risk platform effects remain manual/confirmational and are surfaced as required handoff items.
- Privacy-sensitive and anonymous vote data are summarized publicly and kept only under explicit audit lifecycle rules.

Post-design check: research, data model, contracts, and quickstart keep the same boundaries and do not require new public interfaces outside the governance bot command/runtime surface.

## Project Structure

### Documentation (this feature)

```text
specs/004-governance-bot-closure/
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   └── governance-bot-closure.md
├── checklists/
│   └── requirements.md
└── tasks.md              # Phase 2 output, not created by speckit-plan
```

### Source Code (repository root)

```text
src/
├── services/
│   └── vote.py                                # Planned command wiring and group-facing responses
├── support/
│   ├── db.py                                  # Existing tables reused; schema change only if tasks prove payload/audit insufficient
│   └── scheduled_tasks.py                     # Existing scheduler facade reused for optional periodic scans
└── vendors/
    └── nonebot_plugin_law/
        └── governance/
            ├── manager.py                     # Planned closure scan, status, command handlers
            ├── storage.py                     # Planned record listing/upsert helpers
            └── spec.py                        # Planned constants/labels only if needed

tests/
├── test_governance_bot_closure_deadline_runtime.py
├── test_governance_bot_closure_delivery_runtime.py
├── test_governance_bot_closure_audit_runtime.py
└── test_governance_bot_closure_elder_runtime.py
```

**Structure Decision**: Keep the feature inside the existing governance runtime and its current tests. Add focused tests for closure behavior; avoid cross-module refactors and avoid introducing a separate governance engine.

## Complexity Tracking

No constitution violations or extra complexity exceptions are planned.
