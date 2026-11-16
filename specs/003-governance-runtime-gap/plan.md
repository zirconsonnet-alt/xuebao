# Implementation Plan: 治理运行时补缺

**Branch**: `main` | **Date**: 2026-04-30 | **Spec**: [spec.md](./spec.md)
**Input**: Feature specification from `specs/003-governance-runtime-gap/spec.md`

## Summary

补齐《群宪法及治理条例》最影响执行闭环的运行时能力：活跃确认与重大事项名册确认、争议票封存与双视图计票、迁移/备份群承接治理正当性、技术保管人登记与交接。技术路径是在现有治理案件体系上扩展 case type、payload、审计事件和状态摘要，继续复用成员档案、投票记录、冻结锁、公告/消息输出，不另起平行治理存储。

## Technical Context

**Language/Version**: Python >=3.12,<3.15  
**Primary Dependencies**: NoneBot2、OneBot V11 适配、现有 `nonebot_plugin_law` 治理模块、`VoteMetadataFacade` 审计/投票元数据、`GroupDatabase` SQLite 存储  
**Storage**: 复用 SQLite；核心表为 `member_profiles`、`governance_cases`、`governance_case_votes`、`governance_freeze_locks`、`audit_events`；新增流程状态优先落入 `governance_cases.payload_json` 与审计事件  
**Testing**: `pytest`、`pytest-asyncio`、现有 FakeGroup 风格治理运行时测试，必要时补充 nonebug 命令入口测试  
**Target Platform**: NoneBot 群机器人运行时，面向 OneBot V11 群聊治理  
**Project Type**: 单仓库 Python bot/service，治理能力作为 `src/vendors/nonebot_plugin_law/governance` 内部模块扩展  
**Performance Goals**: 重大事项名册确认创建与公示在 3 分钟内完成；投票结果无需外部表格即可展示完整门槛计算；技术保管状态查询一次命令可见  
**Constraints**: 不添加 `from __future__ import annotations`；不重写既有提案、选举、弹劾、处分和复核主流程；不公开匿名个人票向；不保存密钥明文；机器人无法执行 owner 级动作时必须记录“治理结果已形成/平台动作待接力执行”的差异  
**Scale/Scope**: 当前群治理规模；本期覆盖 3 个用户故事、18 条功能需求和 7 个逻辑实体；不要求自动创建新群、自动拉人或自动转移平台 owner 权限

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

`.specify/memory/constitution.md` 仍是模板占位内容，没有可执行的项目宪章门槛。适用当前仓库 `AGENTS.md` 约束：

- 中文沟通，最小必要改动。
- 只执行已确认的 `003-governance-runtime-gap` 规划。
- 复用现有治理案件体系，不另起平行存储。
- 不添加 `from __future__ import annotations`。
- 不改动与本功能无关的部署、AI、活动、积分等模块。

Status: PASS，无未解释的宪章违规。

## Project Structure

### Documentation (this feature)

```text
specs/003-governance-runtime-gap/
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   └── governance-runtime-gap.md
└── tasks.md
```

### Source Code (repository root)

```text
src/
├── vendors/
│   └── nonebot_plugin_law/
│       ├── governance/
│       │   ├── manager.py      # planned command handlers, case advancement, summaries, tally logic
│       │   └── storage.py      # planned storage helpers over existing SQLite tables
│       ├── service.py          # existing manager factory, no behavior change expected
│       └── spec.py             # planned label/config additions only if command output needs them
├── services/
│   └── _governance/            # existing compatibility exports, no planned behavior change
└── support/
    └── db.py                   # no new table planned unless implementation proves payload-only insufficient

tests/
├── test_governance_runtime_gap_group_a.py
├── test_governance_runtime_gap_roster_runtime.py      # planned
├── test_governance_runtime_gap_migration_runtime.py   # planned
└── test_governance_runtime_gap_custodian_runtime.py   # planned
```

**Structure Decision**: 在 `src/vendors/nonebot_plugin_law/governance` 继续扩展现有治理运行时；`governance_cases` 仍是案件主记录，`payload_json` 保存各流程的专用快照与状态，`audit_events` 保存可复核动作摘要。只有在实现阶段发现 payload 无法满足查询或审计边界时，才考虑最小化 SQLite schema 增量。

## Complexity Tracking

无宪章违规或额外项目复杂度需要豁免。Phase 1 设计后复核结论仍为 PASS。
