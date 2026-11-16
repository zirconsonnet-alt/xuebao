# Quickstart: 治理运行时补缺

## Scope

本 quickstart 用于实现后的运行时验收：验证名册确认、争议票计算、迁移/备份群承接、技术保管登记与交接是否进入现有治理案件闭环。

## Prerequisites

- 使用本仓库 Python/Poetry 环境。
- 准备可运行的测试数据库或现有测试用 `TemporaryDirectory + GroupDatabase`。
- 至少准备若干测试成员档案，并包含荣誉群主、元老会或主持人身份。

## 名册确认验证

1. 同步或写入测试成员档案。
2. 发起活跃确认。
3. 发起重大事项名册确认。
4. 在公示期登记一条资格异议。
5. 模拟投票前无法完成核验，确认对象进入争议状态。
6. 完成投票后查询 `治理投票结果 <案件ID>`。
7. 确认结果摘要包含：

   ```text
   名册数 A
   暂缓计入数 B
   依法排除数 X
   A-B-X 门槛分母
   投票人数
   赞成/反对/弃权/无效/争议
   有效票
   赞成比例
   包含争议票视图
   排除争议票视图
   最终结论或待复核状态
   ```

## 迁移承接验证

1. 发起迁移承接案件，填写危机事实、新群取得方式、权限安排、记录保全和追认期限。
2. 确认案件状态进入待通知/待追认。
3. 模拟紧急先建备份群，确认状态仍显示为临时备份渠道。
4. 模拟追认通过，确认新群取得承接资格、原群状态被记录。
5. 模拟追认未通过，确认原群治理正当性不变，备份群只保留通知/记录保全状态。
6. 若机器人不是 owner，确认输出“待平台群主或保管人接力”的提示。

## 技术保管验证

1. 登记平台群主、管理员、机器人密钥保管人或日志保管人。
2. 查询治理状态，确认显示当前有效登记、登记时间和更新期限。
3. 发起技术交接请求。
4. 模拟拒绝或逾期，确认请求状态进入待复核或待后续程序处理。
5. 将登记时间设为超过 90 日，确认状态查询显示超期告警。
6. 尝试输入疑似明文密钥，确认系统拒绝保存。

## Test Commands

规划完成后，任务阶段应补充并运行定向测试，例如：

```bash
poetry run pytest tests/test_governance_runtime_gap_group_a.py
poetry run pytest tests/test_governance_runtime_gap_roster_runtime.py tests/test_governance_runtime_gap_tally_runtime.py
poetry run pytest tests/test_governance_runtime_gap_migration_runtime.py tests/test_governance_runtime_gap_backup_runtime.py
poetry run pytest tests/test_governance_runtime_gap_custodian_runtime.py tests/test_governance_runtime_gap_handover_runtime.py
```

必要时再运行治理相关回归：

```bash
poetry run pytest tests/test_governance_proposal_runtime.py tests/test_governance_elder_reboot_runtime.py tests/test_governance_daily_management_runtime.py
```

## Expected Outcomes

- 重大事项投票前能够形成稳定名册口径。
- 争议票不会公开个人票向，但会影响双视图计算。
- 迁移与备份群承接有完整状态、原因、追认和结果记录。
- 技术保管状态可查询、可超期告警、可发起交接请求。
- owner 级动作无法自动执行时，治理结果与平台接力状态清楚分离。
