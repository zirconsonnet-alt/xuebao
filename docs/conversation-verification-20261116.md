# 雪豹交互、后台绘图和游戏菜单验证记录

版本：`conversation-20261116145354`。2026-11-16 统一发布，后续健康检查结果在文末记录。

## 已验证行为

- 功能菜单、机器人设置、戳一戳共用真实目录；工具已交付不补发重复描述。
- 自然模式：90秒或20条有效消息窗口，非明确召唤额外模型请求最多4次。窗口外同时满足30分钟和30条新有效消息，每日最多12次，无消息零巡查。自主回复必须QQ原生引用。
- 绘图先一次确认、释放会话、后台持续跟踪；每张1积分，失败幂等退款，重启跟踪原任务不重复POST。
- 海龟汤、雪豹杀、24点：默认文字；图片模式必须找到对应专属背景，使用原图；无专属图就发文字。通用背景仍在，未宣称三张专属图已经找回。

## 验证范围

- `tests.xml`：243项，失败/错误0。追加场景与主回归存在重叠，不将数量相加冒充独立测试。
- `matrix-tests.xml`：4项，失败/错误0。追加场景与主回归存在重叠，不将数量相加冒充独立测试。
- `late-tests.xml`：73项，失败/错误0。追加场景与主回归存在重叠，不将数量相加冒充独立测试。
- 注册桥接矩阵单独进程4项通过；合并进其他测试进程时曾遇到NoneBot插件重复初始化，隔离运行解决，未宣称整仓全量测试通过。
- 服务器候选隔离预检通过：63工具schema；两种工具后端真实DeepSeek失败说明/退款；真实短对话与token计量；单次自由插话JSON与QQ原生引用模拟；菜单工具在其他工具关闭时可用；三角色菜单清理；设置结果保留。
- 候选真实服务桥接验证后台画图一次确认、释放群锁、成图引用交付和单次扣分。海龟汤/雪豹杀/24点实际类均验证缺图发文字，并用隔离专属图通过Playwright真实图片渲染。
- 未向真实QQ群试发/试撤回；未为测试POST收费绘图请求。读回一笔旧超时任务已SUCCEED，证明本地120秒过早放弃的问题。

## 文件变更

| 文件 | 本轮作用 |
|---|---|
| `src/app.py` | 统一菜单入口、功能询问与戳一戳；注册真实菜单工具；恢复/停止后台绘图作业。 |
| `src/services/base.py` | 目录功能开关与旧服务开关同步；菜单代理回传消息回执。 |
| `src/services/registry.py` | 服务命令和消息入口统一校验功能开关，旧入口复用导航。 |
| `src/services/ai.py` | 默认自然参与；简化参与和语音相关设置。 |
| `src/services/feature_catalog.py` | 唯一用户功能目录、使用示例、状态与开关；真实菜单工具。 |
| `src/services/feature_navigation.py` | 按常用功能和六类组织使用菜单，复用真实操作与点歌流程。 |
| `src/services/menu_navigation.py` | 文字/图片共用分级导航；游戏缺专属背景时发文字；会话步骤清理。 |
| `src/services/settings_navigation.py` | 保留配置项输入校验，委托统一设置导航。 |
| `src/services/settings_feature_navigation.py` | 设置首页收敛为参与方式、功能管理、更多设置；数字操作与结果保留。 |
| `src/services/tarot.py` | 标记实际交付与引用，避免抽牌后模型重复描述。 |
| `src/services/emojimix.py` | 合成失败如实回传，成功标记交付，避免二次回复。 |
| `src/services/multincm.py` | 点歌交付状态和引用一致，不重复发卡片/链接。 |
| `src/services/_vision/tools.py` | AI 绘图入口提交持久后台任务并立即返回确认。 |
| `src/support/core.py` | 按目录准入、实时复核权限、捕获交付；绘图桥传递可信扣款上下文。 |
| `src/support/group.py` | 出站消息保留回执并记录真实工具交付。 |
| `src/support/tool_delivery.py` | 当前工具交付采集和 QQ 原生引用包装。 |
| `src/services/_ai/ai_service_handlers.py` | 统一消息控制器和菜单入口，移除旧随机/关键词裸发路径。 |
| `src/services/_ai/ai_control_actions.py` | 旧设置命令核验管理员；聊天模式对应参与方式。 |
| `src/services/_ai/ai_service_actions.py` | 人格切换、重置对话核验管理员。 |
| `src/services/_ai/ai_character_actions.py` | 添加、删除角色核验管理员。 |
| `src/services/_ai/conversation_state.py` | 有限近期消息、任务、去重和计数持久化；短窗口与自由插话双门槛。 |
| `src/services/_ai/conversation_runtime.py` | 每群队列、固定快照、本地筛选、单次模型接话与原生引用；真实绘图作业状态。 |
| `src/services/_ai/model_requests.py` | 模型调用异步化、短回复规则、实际请求/token计量与窗口预算；后台作业隔离。 |
| `src/services/_ai/api_runtime.py` | 统一请求策略、预算和菜单工具例外，原始异常不发群。 |
| `src/services/_ai/dialog_runtime.py` | 返回发送回执；自主引用有效性校验；人格/清空与对话队列互斥。 |
| `src/services/_ai/group_reply.py` | 构建有限有来源的背景和当前任务；共享工具结果并保留交付状态。 |
| `src/services/_ai/group_state.py` | 处理模型轮次期间不让其他出站消息改写本轮历史。 |
| `src/services/_ai/tool_execution.py` | 完整记录工具结果；已交付任务结束；限制同轮重复绘图和重复计费。 |
| `src/services/_ai/tool_backends.py` | 两种后端统一交付终止和简短失败说明，抑制原始报错与自动重试邀请。 |
| `src/services/_ai/tool_runtime.py` | 菜单工具在其他工具关闭时仍可调用。 |
| `src/services/_ai/tool_schema.py` | 工具清单跟随功能目录和实际权限。 |
| `src/services/_vision/commands.py` | 直接绘图命令共用后台任务；接收失败退款。 |
| `src/services/_vision/image_generation_api.py` | 后台持续跟踪同一 task_id；恢复不重投；不把120秒仍RUNNING当失败。 |
| `src/services/_vision/image_jobs.py` | 持久后台任务、一次确认、成图引用、失败幂等退款、重启恢复和关闭保存。 |
| `src/vendorlibs/command_handler/__init__.py` | 三个游戏共用文字/图片菜单和数字选择，前置清理与游戏结果分开。 |
| `src/vendorlibs/cardmaker/html_card.py` | 使用统一资源解析，不替换专属背景。 |
| `src/vendorlibs/cardmaker/resources.py` | 解析现有/历史资源目录，返回真实文件路径；不以通用背景替代专属图。 |
| `src/vendorlibs/cardmaker/templates/service_tree.html` | 图片菜单使用传入的原背景图。 |

补充/更新的主要测试：`test_background_image_jobs.py`、`test_game_menu_backgrounds.py`、`test_image_points_refund.py`、`test_ai_tool_feedback_runtime.py`，以及功能目录、窗口/队列、菜单/设置/戳一戳、注册桥接等相关回归。

## 影响与边界

- 仅更新机器人容器；NapCat与运维面板不重建；有效Key和生产账本不覆盖。保留旧镜像和逐文件源代码备份。
- 绘图仍取决于上游排队/生成速度；此次修复的是过早超时、丢失迟到结果和阻塞对话，不承诺上游生成提速。
- QQ原消息取回、引用及撤回仍受协议端和平台限制；自主引用失败不裸发，撤回失败保留结果。
- meme服务依赖仍不可用，菜单会标注依赖未就绪；本轮没有声称所有第三方服务全部正常。
- 另一聊天正在修改的旧消息/图片引用增强没有混入本轮发布；该聊天工作区文件保留。发布对相交文件使用本轮已验证快照。

## 上线结果

- 已统一部署并重建一次机器人容器：`conversation-20261116145354`。
- 镜像：`sha256:98d73f31ea21b3fc2ee7fca04588cad89b3d0af1664953307d0b2dfd700ac09a`。
- NoneBot启动完成：2026-11-16 14:56:14（Asia/Shanghai）；OneBot连接恢复：14:56:30。
- 最后健康检查：`status=ready`、`ready=true`，机器人容器、NapCat、NoneBot启动、OneBot连接、NapCat活动全部通过。
- 已核对运行镜像和38个发布源文件哈希一致。
- 回滚备份：`/home/bylou/xuebao/backups/conversation-20261116145354`，含旧镜像标识及逐文件源备份。
