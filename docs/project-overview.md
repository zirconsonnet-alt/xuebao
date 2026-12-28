---
project: xuebao
type: overview
generated_at: "2026-02-06"
---

# 项目总览

## 1. 项目定位

`xuebao` 是基于 Nonebot2 + OneBot V11 的群管理机器人，提供：

- 群服务/群管理（活动、投票、头衔、文件、定时等）
- AI 助手（聊天/工具调用/视觉等）
- 内部 HTTP 接口（Bot 对接、鉴权与会话）

## 2. 入口与运行方式

- 启动入口：`bot.py`（`nonebot.init()` + `load_from_toml("pyproject.toml")`）
- 插件目录：`src/plugins`、`src/vendors`（见 `pyproject.toml [tool.nonebot]`）

## 3. 关键架构模式（当前与目标）

- 当前主入口插件：`src/plugins/nonebot_plugin_manager/__init__.py`
  - 顶层注册 matcher、动态注册 service handlers、初始化 apscheduler 定时任务（存在 import 副作用）
- 服务模式：`src/application/services/*` + `BaseService` + `@service_action`
  - `src/application/services/service_manager.py` 收集并动态注册命令（参见 `docs/CONTROL_MAP.md`）
- 分层收敛（目标约束）：`interfaces -> application -> domain`（门禁脚本：`scripts/check_layer_imports.py`；架构决策：`docs/planning-artifacts/architecture.md`）

## 4. 数据存储

- 群数据：`data/group_management/<group_id>/group_data.db`（SQLite，`GroupDatabase`）
- 账号对接：`data/internal_api.db`（SQLite，`InternalDatabase`）

## 5. 最近新增能力（经济系统 MVP）

- `points_ledger`：统一账本（points/honor），支持幂等写入与余额汇总
- `sign_in_records`：每日签到（自然日幂等）
- `topic_create_requests`：议题创建扣费幂等（同用户/同日/同内容）
- `topic_votes`：议题投票参与幂等（首次有效投票发 honor）

对应实现与测试均在 `tests/` 覆盖，`poetry run pytest` 全绿。

## 6. 群成员变动管理

- 成员退群时冻结其剩余积分并发群通知；首个发送“扣1”的群成员原子领取全部遗产，重复事件不会重复发放。
- 未通过自动问答的入群申请会保留 24 小时审核通知；群成员引用通知并发送“处理入群”可发起 5 分钟群投票。
- 入群投票复用现有投票会话与计票存储；至少 5 人参与且同意票多于不同意票才调用平台审批，平台失败不会记为已通过。
- 入群答案自动审核开启时，答案正确的申请静默通过；只有未匹配、未配置答案或未开启自动审核的申请才发送群通知。

## 7. 群议题

- 群公告、放逐、禁言、精华、管理员和头衔等真实群操作统一通过“发起议题”提交。
- 议题创建时冻结动作、目标和参数；投票通过后由受控执行器复核权限并执行一次。
- 修改群名、群头像、解散群聊、转让群主和机器人自行退群为永久禁止动作，不能通过投票授权。

## 8. 简化群治理与声望

- 每届固定 3 名管理员，任期 30 天；换届投票 24 小时，投票人数不足后冷却 7 天。
- 放逐和超过 24 小时禁言进入 1 小时争议期，争议期间冻结权力，再次用权会临时撤职。
- 群议题、换届和争议支持均可通过私聊雪豹表决，禁言不影响私聊投票。
- 声望、群议题、换届、争议和头衔功能仅在雪豹为群主的群生效。
- 声望复用 honor 账本并归一化到 0～100；邀请有效新成员留存 24 小时后发放，每日最多 3 次。
- 声望决定议题门槛、竞选门槛，并解锁名称前显示的 6 档纹章头衔。
- 所有雪豹群头衔自动带当前纹章，并按 18 个 UTF-8 字节限制截断；个人中心同时展示积分、声望和好感度。

## 9. B站搜索与解析

- `/B站搜索 关键词` 支持模糊搜索 B 站视频，搜索结果在群内缓存 10 分钟。
- `/B站下载 序号` 下载搜索结果中的视频。
- 群内直接分享 B 站链接、短链、BV 号或分享卡片时自动解析。
- 下载、ffmpeg 合并和发送失败都会向群聊返回明确提示。

