# 雪豹自然语言交互实施与验收记录

对应[已确认的决策与验收矩阵](natural-language-interaction-decisions-20261224.md)。本记录只描述工作区实现和本地验证，保留原决策文档中的排查快照。

## 验证范围

本地测试使用测试数据库、模拟消息、模拟平台接口与业务替身。服务注册、方法可调用、真实平台正确执行属于不同层级。测试结果见下文。

### 2026 年 12 月 26 日逐项复核

[192 条指令、测试原话、参数、权限与确认分组](natural-language-command-matrix-20261226.md)由[逐项回归测试](../../tests/test_natural_command_inventory.py)直接读取。测试先比对原文档的服务、名称、顺序和可见性，再按真实启动注册表定位到处理方法。

| 范围 | 本地验证结果 | 模拟边界 |
|---|---|---|
| 139 条通用入口 | 逐条用自然语言请求，在目录中检查首选结果，仅传操作标识执行。另从群消息入口检查目标处理器、参数和消息上下文。 | 输入来自固定用例，未调用真实语言模型。 |
| 同一批 139 条入口的原服务分发 | 独立运行原分发器、权限和预演。37 条在本次样例中先预演，确认前业务调用为零，本人确认后恰好调用一次。另有 20 条由业务内部收集数据或授权。 | 在最终业务方法或菜单渲染处用替身记录调用。20 条业务内部的所有分支不能由这项测试证明。 |
| 46 条隐藏入口 | 检查目录不暴露，指定真实处理器标识也无法调用。43 条治理兼容入口、1 条活动内部入口、2 条海龟汤内部入口。 | 单人海龟汤及其操作另测正式工具。 |
| 7 条受限入口 | 全局词云形状设置和删除、AI 上下文、Bison 代理设置查询清除及 Cookie 添加均不可经通用执行。 | 保留原专用入口及权限。 |
| 权限与表达变化 | 在模拟平台身份、服务开启且治理可用时，普通群员可见 107 条、群主可见 139 条。另测未授权群、权限变化、目标冲突、媒体引用、开关到位和会话补参。 | 能在目录中发现，不代表房间、余额、平台权限或业务数据一定满足执行条件。 |

**最终全量测试通过 1,686 项，失败 0 项，警告 45 条，耗时 189.32 秒。** 本轮用 Python 调用 pytest.main，使用下方相同的全量参数。等 pytest 返回、刷新输出后以其返回值退出，实测退出码为 0。文件清单内 68 个业务文件与 27 个测试及辅助文件均通过编译检查。git diff --check 通过，新增文件另查行尾空白和文档链接。

逐项测试单独运行 391 项通过、7 条警告，耗时 23.21 秒。包含工具桥接、服务树、功能层级、授权和农场在内的定向组合另跑 514 项通过、6 条警告，耗时 43.02 秒。两组均包含在全量集内，不累加。

另用独立模拟确认发起议题时，结构化类型、目标、理由和时长均传入原服务并在预演中显示，未确认时执行回调次数为零。

本轮修复了完整句检索、菜单误分类、成员目标、真实引用、开关方向、活动空结果、背景图确认顺序和菜单后续补参。自然语言请求仍受服务开关、原业务条件和权限限制，隐藏入口不通过别名开放。执行结果只代表下列测试环境。

单独复核 192 条及相关边界可在项目根目录运行下列命令。

~~~powershell
.venv/Scripts/python.exe -B -X utf8 -m pytest -p no:cacheprovider -o addopts="" -q --tb=short tests/test_natural_command_inventory.py
~~~

### 首轮基线记录

| 验证 | 结果 |
|---|---|
| 工作区完整 pytest 测试集 | 1,295 项通过，0 失败，45 条警告，耗时 141.70 秒 |
| 单独复跑会话竞争、授权、消息撤回 | 67 项通过，0 失败，2 条警告，耗时 20.19 秒。这些用例已计入全量结果 |
| 编译与差异检查 | 66 个业务文件、26 个测试文件通过编译检查。git diff --check 通过 |

首轮全量警告涉及 NoneBot 适配器初始化、模拟适配器识别及 Alembic 配置弃用。首轮全量用例结束并输出统计后，pytest 进程仍驻留，本次手动结束了该测试进程。上述全量结果取自 pytest 的最终统计，未取得正常退出码。以下命令在项目根目录的 PowerShell 中运行。

```powershell
.venv/Scripts/python.exe -B -X utf8 -m pytest -p no:cacheprovider -o addopts="" -q --tb=short
.venv/Scripts/python.exe -B -X utf8 -m pytest -p no:cacheprovider -o addopts="" -q --tb=short tests/test_waiter_session.py tests/test_operation_authorization.py tests/test_interaction_cleanup.py
```

本轮没有部署、发出真实 QQ 消息、操作真实积分或提交第三方付费任务。通用授权由进程内存维护。多个实例同时接收同一消息时，不能仅靠进程内状态保证跨实例去重。

### 本地运行时目录复核

按项目启动顺序导入服务，不启动 QQ 连接。31 个服务均已加载。工具注册表包含 98 个工具，其中桥接工具 85 个，未发现桥接名称缺失。按实际注册元数据得到 229 条可见服务命令记录，包含自动生成的入口与开关，和原排查文档中包含隐藏项的 192 个显式入口口径不同。

在模拟开关和治理可用、平台身份分别为成员和群主的场景下，包含自动菜单和开关的业务目录分别返回 128 项和 222 项。二者按服务及命令名均无重复。对两类身份查询“代理”“Cookie”“治理初始化”均未返回可办理操作。“签到”“农场”“活动”“查看议题”均有结果。11 项服务菜单已纳入即时服务。群主模拟目录排除 7 项全局词云、AI 上下文或 Bison 运维记录。这些数字不能换算成自然语言任务完成率。

## 对照 V01～V22

每行记录可定位的实现及复核重点。涉及真实 QQ 客户端、第三方服务和模型的部分仍需在隔离测试群联调。不能据此推算自然语言识别成功率。

| 编号 | 已覆盖的行为 | 验证边界 |
|---|---|---|
| V01 | 发现签到后按原处理器执行，拒绝伪造用户。目录、功能关闭与工具注册有独立测试。 | 已逐条检查 192 项的通用入口边界，最终处理和界面展示使用替身。未逐项模拟真实 QQ 客户端操作。 |
| V02 | 讨论、转述、否定拦截，修改开关前复核，已达目标时不反向切换。 | 本地识别只覆盖明确表达，其他说法依赖模型判断。 |
| V03 | 本地签到、积分和关闭后的有限恢复入口，安静模式与普通聊天窗口分离。 | 仍需核对真实群中多人互聊和机器人被引用的触发率。 |
| V04 | 查询签到状态与执行签到分离，成就图绑定原有顺序，头衔展示实际变更并重查资格。 | 平台群主身份和实际设头衔接口使用替身。 |
| V05 | “提醒我交作业 → 明天下午三点 → 改四点 → 确认 → 取消刚才那个”覆盖创建、换版与删除。 | 旧方案的引用确认被拒绝。 |
| V06 | 普通任务的归属、每周周期及调整，旧任务缺少可靠创建者时限制管理。 | 未用生产历史库迁移或改写真实计划。 |
| V07 | 定时允许列表、付费上限和重复回调校验，禁止自动签到和农场经营。 | 未触发真实长期任务。 |
| V08 | 两张改一张、改价、余额不足、去重与原退款路径。 | 绘画模型和交付使用替身。 |
| V09 | 海龟汤主持模式、补位开局实际收费与原退款路径。 | 测试包含房间状态及余额，未组织真人对局。 |
| V10 | 私聊投票与部分自然角色操作，整局结束前确认。 | 角色、渠道、阶段的全部组合尚未逐一验证。 |
| V11 | 海龟汤问题与揭底、24 点算式、Bingo 题号、猜词提示与结束。 | 仍依赖游戏自身的合法性和计时校验。 |
| V12 | 农场组合方案、引用、库存变化、提交前重算与部分结果。 | 农场继续维护独立方案对象，和其他多轮业务并存需实群复核。 |
| V13 | 同人、同群、同账号授权，其他人、过期、重放、歧义及引用。 | 通用待确认项保存在当前进程，重启会失效。 |
| V14 | 根据输入用途清理纯控制消息，保留自然表达、带参消息和原始媒体。 | 平台是否允许撤回及撤回时限以实际接口为准。 |
| V15 | 当前页选择、倒数、帮助、翻页、退出与直接业务请求。 | 部分插件独立等待输入，跨插件的无关聊天识别和续接未全面覆盖。 |
| V16 | 保护平台注入字段，订阅增删和群管理动作核权，管理权限被撤销时拒绝。 | Bison 外部平台解析与推送未实测。 |
| V17 | 议题、私聊治理表决、支持流程及入群通知分流，发起和通过分开。 | QQ 群禁言、处罚、入群审批均未实际执行。 |
| V18 | 私聊选群后重新核验本人身份，限制跨群榜单与越权撤回。 | 本地私聊仅分流已列入个人业务范围的请求，未验证所有私聊等价表达。 |
| V19 | 点歌候选、群文件上传授权、表情操作入口及重名文件预览。 | 歌曲版本纠正、专辑等插件后续操作还没有完整的跨轮衔接。 |
| V20 | 活动补缺项与编辑、学习日志和截图提交前确认、欢迎内容及群规原文。 | 图片、转发和学习记录的外部交付仍需实测。 |
| V21 | 空返回不冒充已完成，区分待确认、受理、已交付，部分失败及退款有回归测试。 | 插件没有业务回执时只能报告未核实，未模拟所有平台故障。 |
| V22 | 业务请求独立于普通聊天窗口，本地工具与可选 MCP 合并并避免同名覆盖。 | 没有连接外部 MCP 或真实模型进行高频压测。 |

## 文件与改动

### 业务代码

| 文件 | 本次相关改动 |
|---|---|
| [src/app.py](../../src/app.py) | 分流本地请求、私聊设置、确认、入群通知、引用撤回和群规原文。 |
| [src/services/_ai/assistant.py](../../src/services/_ai/assistant.py) | 向私聊工具传入实际事件与请求身份。 |
| [src/services/_ai/conversation_runtime.py](../../src/services/_ai/conversation_runtime.py) | 识别明确业务请求，分离普通聊天窗口。 |
| [src/services/_ai/dialog_runtime.py](../../src/services/_ai/dialog_runtime.py) | 私聊戳一戳菜单按人和账号处理选择，小名及重置经确认。 |
| [src/services/_ai/group_reply.py](../../src/services/_ai/group_reply.py) | 保留群消息上下文，调整工具发现与业务回复。 |
| [src/services/_ai/tool_execution.py](../../src/services/_ai/tool_execution.py) | 同轮工具去重、定时目标抑制、绘画张数与多画面授权。 |
| [src/services/_ai/tool_schema.py](../../src/services/_ai/tool_schema.py) | 按功能开关和上下文筛选工具，合并本地与可选 MCP 目录。 |
| [src/services/_schedule/capabilities.py](../../src/services/_schedule/capabilities.py) | 限制允许定时的动作，校验收费任务单价、次数、总额和期限。 |
| [src/services/_schedule/executor.py](../../src/services/_schedule/executor.py) | 执行任务前复核功能和授权，记录运行结果。 |
| [src/services/_schedule/store.py](../../src/services/_schedule/store.py) | 保存任务归属与授权信息。 |
| [src/services/_vision/commands.py](../../src/services/_vision/commands.py) | 识图复用当前或引用的图片。原生绘画扣款前核对费用并确认。 |
| [src/services/_vision/tools.py](../../src/services/_vision/tools.py) | 头像查询使用目标用户，保持执行人身份。 |
| [src/services/activity.py](../../src/services/activity.py) | 活动缺项收集、提交、上传、修改与结束流程分开确认。补充无活动或原活动已失效时的反馈。 |
| [src/services/audio2midi.py](../../src/services/audio2midi.py) | 引用消息标识由真实上下文提供。 |
| [src/services/bison.py](../../src/services/bison.py) | 查询当前群订阅与筛选条件。 |
| [src/services/community_governance.py](../../src/services/community_governance.py) | 支持换届及结束争议前确认并验证任期。 |
| [src/services/dialectlist.py](../../src/services/dialectlist.py) | 禁止跨群读取榜单和消息。 |
| [src/services/command_arguments.py](../../src/services/command_arguments.py) | 通用参数校验、成员目标、媒体与回复保留。补充参数按当前业务识别，更新学习目标用法。 |
| [src/services/farm.py](../../src/services/farm.py) | 处理原生操作预演、自然语言修改、引用确认和提交前状态重检。 |
| [src/services/feature_catalog.py](../../src/services/feature_catalog.py) | 把业务发现、执行和菜单工具注册到同一目录。 |
| [src/services/feature_hierarchy.py](../../src/services/feature_hierarchy.py) | 修改层级开关前确认并复核权限和当前值。 |
| [src/services/feature_navigation.py](../../src/services/feature_navigation.py) | 按当前页面选项解析自然语言，区分帮助、执行与设置。菜单补参共用原指令的目标和媒体校验。 |
| [src/services/file.py](../../src/services/file.py) | 删除重名文件前列出对象并校验快照。拿到背景图片后确认具体来源，写入前复核权限。 |
| [src/services/help_navigation.py](../../src/services/help_navigation.py) | 在帮助页使用实际页面候选解析选择。 |
| [src/services/info.py](../../src/services/info.py) | 查询使用当前机器人账号，分离成员目标和操作者。 |
| [src/services/join_review.py](../../src/services/join_review.py) | 根据实际入群通知定位投票对象。 |
| [src/services/local_interactions.py](../../src/services/local_interactions.py) | 分流明确的群聊请求，处理私聊选群、成就序号、提醒补参、预演修改和偏好。 |
| [src/services/logic_bingo.py](../../src/services/logic_bingo.py) | 保留题号和私答资格，接受自然提交。 |
| [src/services/member_legacy.py](../../src/services/member_legacy.py) | 有效遗产存在时接受明确领取请求，保留原有领取资格和顺序。 |
| [src/services/menu_navigation.py](../../src/services/menu_navigation.py) | 处理序号、倒数、名称、返回和翻页，补参只接收当前命令的相关回复。 |
| [src/services/natural_commands.py](../../src/services/natural_commands.py) | 解析明确的完整委托，提取业务参数、状态、日期及数量，按实际注册入口分发。 |
| [src/services/operations.py](../../src/services/operations.py) | 定义七类动作，按权限和完整委托发现业务。传递结构化议题，复核开关方向，绑定海龟汤正式工具。 |
| [src/services/personal_center.py](../../src/services/personal_center.py) | 按成就图真实顺序提供可选项，更新操作说明。 |
| [src/services/private_votes.py](../../src/services/private_votes.py) | 私聊表决确认后复查投票对象、成员资格与选项。 |
| [src/services/registry.py](../../src/services/registry.py) | 补齐延迟加载的命令，统一服务页导航，复核社区管理员资格，保留补参消息来源。 |
| [src/services/request.py](../../src/services/request.py) | 收集欢迎内容并在写入前复核。 |
| [src/services/schedule.py](../../src/services/schedule.py) | 补充每周提醒、创建者权限、任务调整和确认。 |
| [src/services/settings_feature_navigation.py](../../src/services/settings_feature_navigation.py) | 增加设置选择解析和变更确认。 |
| [src/services/settings_navigation.py](../../src/services/settings_navigation.py) | 保存配置项前确认和复核权限。 |
| [src/services/sign_in.py](../../src/services/sign_in.py) | 区分查询与签到、个人中心后续选项、好感度与倍率。 |
| [src/services/sp.py](../../src/services/sp.py) | 区分主持模式、费用及开局请求来源。 |
| [src/services/title.py](../../src/services/title.py) | 将实际发送的成就列表绑定到本人会话。 |
| [src/services/werewolf.py](../../src/services/werewolf.py) | 向实际游戏房间传递付款人消息。 |
| [src/services/whateat.py](../../src/services/whateat.py) | 公共菜品增删确认并复核权限。 |
| [src/services/who_is_spy.py](../../src/services/who_is_spy.py) | 补位费用和发起人确认。 |
| [src/support/authorization.py](../../src/support/authorization.py) | 按账号、群和用户保存待确认项，处理替换、引用、过期、取消及重复回复。 |
| [src/support/core.py](../../src/support/core.py) | 校验工具参数、注入原始上下文、区分操作者与查询对象、处理积分和业务空结果。 |
| [src/support/group.py](../../src/support/group.py) | 限定群交互等待、下发和控制消息处理。 |
| [src/support/interaction_cleanup.py](../../src/support/interaction_cleanup.py) | 按用途区分可撤的控制消息、业务值、自然表达和媒体。 |
| [src/support/scheduled_tasks.py](../../src/support/scheduled_tasks.py) | 传递定时任务创建者信息。 |
| [src/vendorlibs/command_handler/__init__.py](../../src/vendorlibs/command_handler/__init__.py) | 命令菜单的选项与消息清理按用途处理。 |
| [src/vendors/nonebot_bison/sub_manager/add_sub.py](../../src/vendors/nonebot_bison/sub_manager/add_sub.py) | 原生添加订阅前展示范围并确认。 |
| [src/vendors/nonebot_bison/sub_manager/del_sub.py](../../src/vendors/nonebot_bison/sub_manager/del_sub.py) | 按候选选择订阅，确认后才删除。 |
| [src/vendors/nonebot_bison/sub_manager/utils.py](../../src/vendors/nonebot_bison/sub_manager/utils.py) | 校验原生订阅的真实群、操作者权限及服务状态。 |
| [src/vendors/nonebot_plugin_math_game/math_game.py](../../src/vendors/nonebot_plugin_math_game/math_game.py) | 提取明确答案表达，识别退出连战。 |
| [src/vendors/nonebot_plugin_multincm/interaction/commands/search.py](../../src/vendors/nonebot_plugin_multincm/interaction/commands/search.py) | 点歌搜索交互限制临时消息清理。 |
| [src/vendors/nonebot_plugin_sp/game.py](../../src/vendors/nonebot_plugin_sp/game.py) | 游戏阶段、本人操作或结束确认按房间实际状态处理。 |
| [src/vendors/nonebot_plugin_sp/intents.py](../../src/vendors/nonebot_plugin_sp/intents.py) | 区分开局、局内交互、否定及讨论。 |
| [src/vendors/nonebot_plugin_sp/solo.py](../../src/vendors/nonebot_plugin_sp/solo.py) | AI 主持局的提问、发起者结束确认及迟到结果处理。 |
| [src/vendors/nonebot_plugin_werewolf/game.py](../../src/vendors/nonebot_plugin_werewolf/game.py) | 游戏阶段、本人操作或结束确认按房间实际状态处理。 |
| [src/vendors/nonebot_plugin_werewolf/player.py](../../src/vendors/nonebot_plugin_werewolf/player.py) | 解析明确的投票与角色动作。 |
| [src/services/reminder.py](../../src/services/reminder.py) | 明确学习周期，首次绑定前核权并确认，取消截图收集不再误报完成。 |
| [src/services/wordcloud.py](../../src/services/wordcloud.py) | 支持当前或引用的真实图片，按图片来源预演本群词云形状并核权。 |
| [src/vendors/nonebot_plugin_reminder/tools.py](../../src/vendors/nonebot_plugin_reminder/tools.py) | 限定等待账号与来源，学习数据写入确认后复核绑定与开关。 |
| [src/vendors/nonebot_plugin_reminder/reminder.py](../../src/vendors/nonebot_plugin_reminder/reminder.py) | 日志菜单支持自然选择，增删改和状态切换预演后写入。 |
| [src/vendors/nonebot_plugin_reminder/problem_solver.py](../../src/vendors/nonebot_plugin_reminder/problem_solver.py) | 诊断树支持名称、序号与自然控制，编辑、移动和删除前确认。 |
| [src/vendors/nonebot_plugin_reminder/reviewer.py](../../src/vendors/nonebot_plugin_reminder/reviewer.py) | 集中预览问题、回放与进度，确认后再保存，区分多批截图文件和部分失败。 |
| [src/support/waiter_session.py](../../src/support/waiter_session.py) | 按尚在等待的会话分配输入，支持引用菜单及恢复未到期的旧等待。 |

### 测试

| 文件 | 本次相关改动 |
|---|---|
| [tests/operation_helpers.py](../../tests/operation_helpers.py) | 构造平台消息、注册环境和本人确认。 |
| [tests/test_ai_message_references.py](../../tests/test_ai_message_references.py) | 校验真实引用和工具上下文。 |
| [tests/test_ai_tool_history_runtime.py](../../tests/test_ai_tool_history_runtime.py) | 按启动顺序加载插件，校验多轮工具历史。 |
| [tests/test_background_image_jobs.py](../../tests/test_background_image_jobs.py) | 校验多张授权、重复调用、提交与交付。 |
| [tests/test_community_governance_runtime.py](../../tests/test_community_governance_runtime.py) | 按新的私聊治理流程验证资格和确认。 |
| [tests/test_conversation_queue_runtime.py](../../tests/test_conversation_queue_runtime.py) | 确认后揭底，核实聊天、绘画和游戏共用状态。 |
| [tests/test_deepseek_tool_names_runtime.py](../../tests/test_deepseek_tool_names_runtime.py) | 核对工具注册、名称与原业务返回值。 |
| [tests/test_farm_runtime.py](../../tests/test_farm_runtime.py) | 按农场预演和确认过程验证经营。 |
| [tests/test_feature_hierarchy_runtime.py](../../tests/test_feature_hierarchy_runtime.py) | 核对开关变更与权限。 |
| [tests/test_help_navigation_runtime.py](../../tests/test_help_navigation_runtime.py) | 核对帮助页面、选择与消息清理。 |
| [tests/test_image_points_refund.py](../../tests/test_image_points_refund.py) | 验证确认后的绘画扣款及退款。 |
| [tests/test_interaction_cleanup.py](../../tests/test_interaction_cleanup.py) | 按消息用途核对撤回范围。 |
| [tests/test_natural_command_inventory.py](../../tests/test_natural_command_inventory.py) | 对齐冻结清单、逐项发现与调用、模拟原分发和确认，复核权限、补参、目标与上下文。 |
| [tests/test_operation_authorization.py](../../tests/test_operation_authorization.py) | 覆盖来源隔离、重放、过期、撤回、改方案、授权、发现到执行及学习记录确认。 |
| [tests/test_points_guard.py](../../tests/test_points_guard.py) | 验证积分、幂等与授权后的执行。 |
| [tests/test_service_bridge_runtime.py](../../tests/test_service_bridge_runtime.py) | 按真实服务参数和身份验证工具桥接。 |
| [tests/test_service_decorator_runtime_matrix.py](../../tests/test_service_decorator_runtime_matrix.py) | 扫描服务注册表，分开验证方法注入与业务授权。 |
| [tests/test_service_runtime_permissions.py](../../tests/test_service_runtime_permissions.py) | 校验服务开关与管理权限。 |
| [tests/test_service_state_sqlite.py](../../tests/test_service_state_sqlite.py) | 验证存储与提醒状态。 |
| [tests/test_settings_tree_navigation.py](../../tests/test_settings_tree_navigation.py) | 覆盖设置树选择及确认。 |
| [tests/test_title_achievement_runtime.py](../../tests/test_title_achievement_runtime.py) | 适配真实成就候选快照。 |
| [tests/test_turtle_soup_modes.py](../../tests/test_turtle_soup_modes.py) | 验证开局模式及收费流程。 |
| [tests/test_turtle_soup_solo.py](../../tests/test_turtle_soup_solo.py) | 验证本人确认、其他人拒绝和迟到结果。 |
| [tests/test_voice_reply_runtime.py](../../tests/test_voice_reply_runtime.py) | 确认后保存私聊语音偏好，同值不重复写。 |
| [tests/test_werewolf_runtime.py](../../tests/test_werewolf_runtime.py) | 验证雪豹杀投票、房间和费用流程。 |
| [tests/test_who_is_spy_runtime.py](../../tests/test_who_is_spy_runtime.py) | 验证卧底报名、补位及实际扣款。 |
| [tests/test_waiter_session.py](../../tests/test_waiter_session.py) | 检查引用路由、超时退出、取消后释放和等待恢复。 |
