# Research: 治理运行时补缺

## Decision: 复用现有治理案件体系作为唯一运行时主线

**Rationale**: 规格明确要求与现有提案、弹劾、重组、处分和复核案件状态口径一致。当前仓库已经用 `governance_cases` 表承载治理案件，并通过 `payload_json`、`governance_case_votes`、`governance_freeze_locks` 和 `audit_events` 形成状态、投票、冻结、审计闭环。继续扩展 case type 可以让新流程直接进入现有活跃案件、最近案件、状态展示和推进逻辑。

**Alternatives considered**:

- 新建独立运行时存储：查询清晰，但会形成平行治理记录，违反规格假设。
- 仅写入审计事件：留痕足够，但无法稳定承载开放案件、期限、状态推进和结果查询。

## Decision: 名册确认以案件 payload 快照保存门槛口径

**Rationale**: 名册确认需要冻结投票公告前 12 小时名册、暂缓计入数、依法排除数、异议、恢复确认人数和门槛基数。把这些值作为 `active_confirmation` 与 `voter_roster_confirmation` 案件 payload 的快照，可以保证一次投票的基数稳定，不被后续退群、重入或同步成员列表覆盖。

**Alternatives considered**:

- 每次查询实时重算名册：容易让历史投票结果随成员状态变化。
- 为每个成员快照新建表：更规范，但本期规模和查询需求尚不要求新增 schema。

## Decision: 争议票公开双视图，个人票向只进审计边界

**Rationale**: 章程要求争议票可封存、不得公开个人票向，并同时公告包含/排除两种计算。设计上公开结果只展示统计和结论，争议成员 ID、争议原因、审计人、处理状态放在案件 payload 和审计事件中，只有复核路径读取。

**Alternatives considered**:

- 直接公开争议票成员与选项：违反匿名和权利敏感投票边界。
- 完全不计争议票：无法满足“同时提供两种视图”的要求。

## Decision: 迁移/备份群承接作为 `migration_succession` 治理案件

**Rationale**: 迁移、备份群临时承接和正式追认都需要发起、通知、追认期限、结果、旧群保全状态和正当性状态。使用治理案件可以复用期限推进、匿名投票、结果归档和复核提示。

**Alternatives considered**:

- 作为普通提案 payload 的一种特殊动作：门槛、追认和临时承接状态过特殊，会让普通提案分支过重。
- 仅在状态页记录当前新群：缺少发起、追认和失败后的审计过程。

## Decision: 技术保管登记不保存秘密，只保存范围、义务和公开摘要

**Rationale**: 技术保管人登记的目标是监督平台实权归属，不是托管密钥。登记记录保存账号范围、权限范围、关键保管范围、登记时间、交接义务、复核渠道和超期状态；密钥、令牌、后台密码只记录“存在/分离/待交接”等摘要。

**Alternatives considered**:

- 把密钥明文写入数据库：严重扩大泄露风险。
- 只靠群公告说明：不可查询、不可复核，无法判断登记周期是否超期。

## Decision: owner 级平台动作采用“待接力执行”状态

**Rationale**: 规格明确不要求自动转移 owner 权限或自动创建新群。机器人无法直接执行的动作仍应记录治理结果、目标平台动作、当前待执行人和失败/接力提示，避免把平台失败误报为治理失败。

**Alternatives considered**:

- 强制尝试所有平台动作：机器人权限不足时会产生混乱失败。
- 不记录平台待执行动作：成员无法区分程序是否已经形成有效结果。

## Decision: 测试沿用现有 FakeGroup + SQLite 临时库模式

**Rationale**: 现有治理运行时测试已经用 `TemporaryDirectory`、`GroupDatabase`、`build_governance_manager` 和 `_FakeGroup` 验证命令与存储行为。新增测试沿用该模式，可直接覆盖状态、payload、消息输出和审计事件。

**Alternatives considered**:

- 只写纯函数单测：无法覆盖命令入口和存储状态。
- 全量 nonebug 集成测试：更接近真实事件，但对本期规划的运行时分支成本更高，可作为补充而非默认。
