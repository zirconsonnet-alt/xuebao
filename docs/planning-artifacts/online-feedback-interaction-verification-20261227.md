# 雪豹架构重构本地实施与验收记录

2026-12-27 · 对应[实施基准](online-feedback-interaction-decisions-20261227.md)第 6.7 节。基准的 110 项决定不变。本文记录本地进展及 **2026-12-27 21:21（北京时间）上线记录**；上线未改真实群配置、未回填生产数据，未办理 B18 历史补算。

## League of Composers 新增复现

只读复核旧版服务的群消息、调用日志和容器挂载。时间均为北京时间，核查范围为当日 11 点至 18 点 42 分，最后检出的群消息在 18 点 23 分。只保留必要的故障摘要，不收录群成员标识、原图、受限文件和带签名地址。

| 时间 | 线上证据 | 本地改动及证据边界 |
|---|---|---|
| 16 时 46 分 | 上一条卡片已发送。后续附件上传返回 1200，连接端无法识别机器人缓存路径。两个容器共享数据目录，未共享缓存目录。 | 用当前群共享目录暂存，平台调用结束后清理。临时文本验证成功、失败、源文件保留和单次调用。未向 QQ 上传文件。 |
| 17 时 07 分 | 按作者点一首，检索已有作者线索，后续却把唤醒词当成可能的曲名。澄清后卡片已发，模型终答为空。 | 区分唤醒词与作者，仅在候选署名匹配时选取，使用真实卡片信息补答。外部目录与平台回执未实测。 |
| 17 时 35 至 36 分 | 此前另一位群友发过谱图。问小节线时走了文字历史，追问又提示未能读取图片。日志不足以判定第二次失败究竟是链接失效、平台响应缺字段还是其他原因。 | 识别视觉细节，跳过插入的表情，原消息读取失败时在本群历史核对消息号和作者。QQ 临时地址失败仅按原位置刷新一次。错群、错人、错消息不换图。只验证输入链路，未让真实模型判断谱图。 |

## 核验口径

- 192 项按[原入口矩阵](natural-language-command-matrix-20261226.md)分为 139 条通用、46 条隐藏、7 条受限。覆盖路由、参数、拒绝和确认等预期。矩阵用了固定表达、临时库、模拟平台和部分业务替身。
- 农场用隔离引擎核对库存、余额、地块、时间、重复确认和重启恢复。视频测试用本地构造的媒体，表情及图片使用构造内容和模拟返回。没有为验证调用真实付费模型、主动拉取音乐或在群中试发。
- 统一工具循环保留 LangGraph。TA01～TA07 对应 R35、R40～R46，AR01～AR06 对应 R29、R40～R43、R47、R51～R55。业务专用入口与本地路由仍存在，不能据此宣称所有分支已统一。TB01～TB10 对应 R36、R37、R48～R51，TC01～TC03 对应 R38～R39。各编号用于追踪范围，不能解读为 160 个场景逐项通过。
- 新状态复用群库的服务状态表和定时表。已用群授权保存防重摘要，待确认农场方案复核原时限，普通回调无法仅靠闭包在进程重启后重建。个人记忆和摘要按主体检索，历史农场账以只读连接按需查询。没有对既有生产库执行迁移。
- 费用账使用独立 SQLite，记录预留、估算、核算、未知及运行结果。视觉预留按每图 1,024 个输入词元估算，仅用于预留。金额控制默认模拟，低余额独立检查。实际账单、缓存收益、7 个完整自然日的影响、真实模型准确率、真实平台交付率及成功需求平均费用降幅均无本轮实测值。不能把用例通过率用作这些指标。
- 早期测试曾沿用默认本地摘要库，现已切换到临时文件。没有凭测试标识清理既有本地资料。初次跑全量时 pytest 返回后仍有两个非守护连接线程存活。本轮在 pytest 返回后打印线程并按原退出码结束测试子进程，未修改生产退出机制。

## 实际运行

```powershell
.venv/Scripts/python.exe -B -X utf8 -m pytest -p no:cacheprovider -o addopts="" -q --tb=short --disable-warnings tests/test_natural_command_inventory.py
.venv/Scripts/python.exe -B -X utf8 -m pytest -p no:cacheprovider -o addopts="" -q --tb=short tests/test_architecture_runtime.py tests/test_architecture_followup_runtime.py tests/test_memory_runtime.py tests/test_meme_library_runtime.py tests/test_werewolf_game_context.py tests/test_ai_tool_feedback_runtime.py
.venv/Scripts/python.exe -B -X utf8 -c "import pytest,sys,os,threading; rc=pytest.main(['-p','no:cacheprovider','-o','addopts=','-q','--tb=short','--show-capture=no','--disable-warnings']);print('Threads at pytest return',[(t.name,t.daemon) for t in threading.enumerate()]);sys.stdout.flush();sys.stderr.flush();os._exit(int(rc))"
git diff --check
```

| 检查 | 最终结果 |
|---|---|
| 单独跑指令矩阵 | 391 项通过，7 条警告，14.62 秒 |
| 全仓 pytest（首轮基线） | 1,740 项通过，0 失败，45 条警告，309.44 秒。退出码 0，返回后仍有两个连接线程 |
| 全仓 pytest（本轮补齐后） | **1,751 项通过**，0 失败，45 条警告，188.41 秒。退出码 0，返回后仍有两个连接工作线程（Thread-2、Thread-271），测试子进程按原退出码结束 |
| 专项回归 | 新增费用/记忆/表情/音轨/狼人杀回放 11 项通过；架构＋记忆＋表情＋狼人杀上下文＋工具反馈 98 项通过；运维面板＋狼人杀＋游戏记录＋消息引用＋群上下文 257 项通过 |
| 改动范围语法和空白 | 之前 64 个文件已 compile 通过；本轮 16 个改动/新增 Python 文件再次 compile 通过。git diff --check 退出码 0 |

专项用例在全量里已经计入，不累计相加。中途测试捕获了农场确认状态未落库、测试导入遗漏、退款后重放仍生成确认框等问题。复核时保留原扣退账单次数断言，并增加了重启、过期和替换场景。

## 本轮补齐（2026-12-27 后续）

仅增加已确认决定的本地实现、隔离测试与记录；本节初始验证时未部署、未提交、未改真实群配置、未调用真实付费模型。随后已按用户“上线”指令发布到自建服务器，见“上线记录”；没有向真实 QQ 群发送测试消息或调用付费验证。

- **费用模拟与质量（CO17、CO19、CO20、CO22、CO24）**：费用账本新增 `mode` 和 `budget_meta` 的可失败迁移；模拟模式继续不拦截，但保存每次预留的等级标记和模拟起始日，`report()` 新增七日窗口逐日统计、受影响调用/需求、原会受限调用与节省估计、费用分布（P50/P95/最大）、疑似误拦清单（仅标记最终已交付且会被拦截的调用，明确不等于必然误拦）、未知费用计数、月/日质量（已交付需求、失败、未知、每成功需求成本）。`model_requests` 在 70%/90% 预算等级进一步收紧非详细回答的 `max_tokens`；运维面板摘要展示七日模拟与质量数字。仍只有隔离模拟，未运行七个真实完整自然日，也未验证真实降本 30%/50%。
- **长期记忆（M08、M10、M11、M14、M15、P09）**：摘要增加 `importance/expires_at` 可迁移列，临时未完话题默认 7 天、继续讨论可延长，普通经历 90 天，重要长期经历不设过期；新增 `memory_quality` 记录形成、检索、命中/未命中、采用、纠正、遗忘、拒绝和失败，并提供 `quality_report()`。纠正保留 `corrected` 与最多 5 条 `previous_contents`，遗忘时写最小 `do_not_learn` 标记并清理摘要；跨群共用从称呼扩展到本人明确指定、需双群成员与暂停/禁学校验、可确认和撤销的非敏感偏好，群经历/统计/私聊仍不跨群。多源历史冲突和大规模召回准确率仍未实测。
- **表情语境与使用（VI19～VI23）**：群表情库增加 `usage_context` 可迁移存储，自动收藏与自动回应按公开情境累积情绪、用途、本群含义、不适用场合、来源与置信度；自动选择改为情绪/语境映射而非仅固定短语，跳过禁用摘要、个人拒绝、冷却、来源拒绝和命中不适用场合的候选；轻松闲聊满足条件时在普通回复分支可只发表情，认真咨询/执行/确认/失败/明确索取仍必须有文字；新增“别给我发这张”个人拒绝与“本群禁用这张”管理员确认，按编号发送、搜索与自动使用均服从禁用和个人拒绝。真实 QQ 表情收发、真实模型筛选和群内特殊梗长期效果未实测。
- **交付与失败补充（Q16、V13）**：媒体成功但文字失败时，`outstanding_answer` 明示“图片/视频已发出，但其余步骤未完成：原因”，失败节点不再丢弃带已发媒体的部分结果，且仅对没有已交付媒体的失败步骤补通用原因，避免重复；其余异步任务重启续查仍未全部贯通。
- **本地音轨证据（V11、B13）**：本地视频采样在均方根电平之外增加峰值、-50 dBFS 静音帧占比、可用时 librosa 频谱重心与节拍估计，并始终标注“仅本地信号级证据，未核实语义、旋律、和声或演奏内容”；远程视频仍声明未独立核验音轨。
- **狼人杀脱敏回放（Q18、R30）**：新增 `replay.py`，按席位匿名化昵称、遮蔽 5 位以上号码，分别保存公开时间线、每席位私密视图与公开安全快照，审计其他席位私密串入、未执行/狼队动作进入公开视图、执行目标与指令不一致等；结算记录 details 保存不含私密事件的脱敏公开部分。真实对局回放与 AI 表现评估仍无样本。

### 本轮文件

| 文件 | 处理内容 |
|---|---|
| [src/support/model_cost.py](../../src/support/model_cost.py) | 模拟模式/起始日迁移，七日模拟分项与质量报表 |
| [src/services/_ai/model_requests.py](../../src/services/_ai/model_requests.py) | 按预算等级收紧非详细回答输出上限 |
| [src/services/_memory/runtime.py](../../src/services/_memory/runtime.py) | 摘要生命周期、质量统计、共用偏好、纠正历史与遗忘标记 |
| [src/services/_memory/controls.py](../../src/services/_memory/controls.py) | 跨群非敏感偏好的双群校验、确认与撤销 |
| [src/services/_meme_library/store.py](../../src/services/_meme_library/store.py) | 语境列迁移、合并更新与语境文本检索 |
| [src/services/_meme_library/automatic.py](../../src/services/_meme_library/automatic.py) | 语境学习、语义选图、纯表情判断、个人拒绝与群禁用 |
| [src/services/_ai/group_reply.py](../../src/services/_ai/group_reply.py) | 普通闲聊分流纯表情或配文表情，保留回执 |
| [src/services/meme.py](../../src/services/meme.py) | 搜索与发送服从禁用/个人拒绝，记录使用语境 |
| [src/services/local_interactions.py](../../src/services/local_interactions.py) | 接入共用偏好与表情拒绝/禁用短语 |
| [src/services/_vision/describe_api.py](../../src/services/_vision/describe_api.py) | 本地音轨峰值、静音占比与可选频谱/节拍证据 |
| [src/ops_panel.py](../../src/ops_panel.py) | 费用摘要展示模拟与成功需求成本 |
| [src/support/tool_delivery.py](../../src/support/tool_delivery.py) | 部分成功时明示已发媒体与未完成原因 |
| [src/services/_ai/tool_backends.py](../../src/services/_ai/tool_backends.py) | 失败补充保留已交付媒体结果，避免重复原因 |
| [src/vendors/nonebot_plugin_werewolf/replay.py](../../src/vendors/nonebot_plugin_werewolf/replay.py) | 新增脱敏回放、逐席位隔离视图与一致性审计 |
| [src/vendors/nonebot_plugin_werewolf/game.py](../../src/vendors/nonebot_plugin_werewolf/game.py) | 结算记录保存脱敏公开回放摘要 |
| [tests/test_architecture_followup_runtime.py](../../tests/test_architecture_followup_runtime.py) | 新增 11 项隔离回归覆盖上述本地行为 |

## 上线记录（2026-12-27 21:21 北京时间）

- **发布名**：`arch-refactor-20261227-211512`。
- **同步范围**：按源码 SHA-256 对比线上工作区，仅更新有差异或新增的 124 个 `src` 文件；`Dockerfile`、`pyproject.toml`、`poetry.lock`、`docker-compose.yml`、`bot.py` 与线上一致，未改依赖、配置、群开关或真实数据。仓库级 124/124 与镜像内 124/124 文件哈希均校验通过；未删除线上旧备份或中文乱码命名的旧图片文件。
- **镜像与容器**：完整 Dockerfile 重建因本机缺少 `xuebao-bot:browser-base` 标签且 PyPI 超时未成功（未改运行中服务）；改用与既有发布一致、基于原线上镜像 `xuebao-bot:task-continuity-Xck27g5f` 的增量镜像，只叠加 `src`，新镜像为 `xuebao-bot:arch-refactor-20261227-211512` / `xuebao-bot:latest`，ID `sha256:e0e3afbc63c5ff6f43f4a519ebb50d0aed61f3f84d00395b47748acdd51f0736`。仅重建 `xuebao-bot`，21:21:45 启动，`running`、`RestartCount=0`；21:24:05 OneBot 机器人 346241182 连接成功；启动日志无 ERROR/Traceback（有 APScheduler 首次调度错过 1.7 秒警告和存储巡检提示）。NapCat 未动。
- **运维面板**：`xuebao-ops-panel` 重启加载挂载的新 `src/ops_panel.py`，`GET /ops` 返回 HTTP 200；容器仍运行旧镜像 `75fda24ba2bd`，依赖未变。`xuebao-ops-watchdog` 未重启，其挂载文件导入接口未变。
- **备份与回滚**：源码备份 `/home/bylou/xuebao/backups/arch-refactor-20261227-211512/src-before.tar.gz`（37M）及 `original.image`、`git-head.txt`；数据目录按既有脚本备份为 `/home/bylou/xuebao/backups/20261227T131555Z`。原镜像与标签 `xuebao-bot:task-continuity-Xck27g5f` 保留，可回滚。
- **边界**：未向真实 QQ 群发送测试消息，未调用付费验证，未验证真实模型交互质量、七日模拟与全部外部实测项；服务器仓库仍为 `7b9d8de` 加工作区改动，未提交、未推送。所有本地仓改动仍未提交。

## 线上反馈热修复（2026-12-27 22:18 北京时间）

2026-12-27 21:56 群内反馈两项真实故障：发送表情包后“收藏这个表情包”被拒为无工具且称无图片链接；随后“我刚刚发的这个图片是什么”回复“没能读取那条图片”。本地复现定位并修复：

- **根因一**：NapCat `get_msg` / `get_group_msg_history` 按 `messagePostFormat=array` 返回消息段数组，`_reference` 直接 `Message(raw)` 抛 `ValueError`，导致回查最近图片失败。新增 `_as_message` 兼容 `Message`、CQ 字符串、单段字典和段数组；历史回查同时允许缺 `group_id` 的单条响应并通过发送人和消息号核对。
- **根因二**：`收藏这个表情包` 既没有自然语言入口，也没有可被模型发现的收藏工具；`表情库添加` 不接收最近消息图片；`send_meme` 强依赖编号。现在：
  - 本地识别“收藏/保存这个表情包/这张图”等，按当前、引用或最近图片回查原图，先由管理员确认预演，确认后保存进本群共享表情库并记录最近表情；重复图片直接返回已有编号。
  - 新增 `save_meme` 工具（`require_admin`）供模型处理同义表达；`send_meme` 编号可留空，发送最近收藏/发送过的那张；“把这个/刚才的表情包发出来/再发一下”本地直接发送并补语言回执。
  - `discover_operations` 改用中文二元词元匹配并把“收藏/保存表情包”纳入 `表情库添加` 描述；`perform_operation` 为 `表情库添加` 从已解析的引用/当前图片补入图片段，预演不展示签名链接。
  - 无“图/照片/张”字样的指代追问（如“这是什么”“看看这个”）在确有最近图片候选时也回查原图，作为原生图文交给主模型；不要求用户每次引用。
- **测试与上线**：全仓 pytest **1,755 项通过，0 失败，45 条警告，293.96 秒**（退出码 0，返回后仍有两个连接线程）。发布名 `recent-image-meme-20261227-221816`，仅同步 7 个改动 `src` 文件，仓库与镜像内哈希均 7/7 通过；新镜像 `xuebao-bot:recent-image-meme-20261227-221816` / `latest`，ID `sha256:0cb5ae02a251edfa6a36d3bd51754859b079a6f2aaa99ced2addf38e7ed9c4e4`（基于上一发布增量叠加），22:19:40 启动，22:21:30 OneBot 机器人 346241182 连接成功，`running`、`RestartCount=0`，启动日志无 ERROR/Traceback。备份 `/home/bylou/xuebao/backups/recent-image-meme-20261227-221816/`，上一镜像 `xuebao-bot:arch-refactor-20261227-211512` 保留可回滚；未向真实群发测试消息，需以群内实际复测为准。

## 上下文与检索重构 Phase 1（2026-12-27 23:14 北京时间）

按已冻结的上下文设计先落第一段边界，不宣称全部重构完成：

- **统一时间线**：主回复背景改为 `recent_turns`，把近期群友消息与雪豹真实发出的回复按时间合并；系统提示明确纠正/追问必须依据实际文本，核对 `retrieval_manifest` 的未加载句柄。
- **检索目录**：新增 `context_retrieval.py`，生成只含可用检索工具与未加载附件句柄的 `retrieval_manifest`，不预塞图片内容、游戏摘要、识图缓存；新增通用工具 `find_messages`（按发送人、媒体类型、消息前后顺序过滤近期消息）与 `inspect_message_media`（按消息 ID 按需读取一张图片/视频），并接入工具选择与启动注册。通用媒体回查统一走 `resolve_message_media_urls`，旧的引用加载委托给它；按需检索跑在模型工具循环中并受现行请求/工具上限约束。
- **删除同类最近对象缓存**：移除 `last_item` / `last_item:<用户>` 状态及 `last_item_id()`；`send_meme` 必须使用搜索或最近收藏回执中的明确编号；表情拒绝/群禁用从当前或引用图片摘要定位；本地“把表情包发出来”快捷拦截已删除；测试并验证不再写入 `last_item`。
- **验证与上线**：全仓 pytest **1,760 项通过，0 失败，45 条警告，247.17 秒**（退出码 0）。发布名 `context-retrieval-phase1-20261227-231449`，10 个 `src` 文件在仓库和镜像内均 10/10 哈希通过；新镜像 `xuebao-bot:context-retrieval-phase1-20261227-231449` / `latest`，ID `sha256:5a9af85c792d4dc3df628c8c4860d0ecff05312b8d9a460daa1c34713ede202a`（基于上一发布增量），23:15:56 启动、23:19:15 OneBot 机器人 346241182 连接成功，`running`、`RestartCount=0`；备份 `/home/bylou/xuebao/backups/context-retrieval-phase1-20261227-231449/`，上版镜像保留。未向真实 QQ 群发送测试消息，真实模型端到端验收待用户群内复测。
- **Phase 1.1/1.2 追加（23:31 / 23:40）**：私聊消息/回复写入 `conversation_turns` 并在重启后恢复，清空私聊同时清理持久轮次与摘要；`find_messages` 支持私聊轮次，并可在群聊按媒体类型/消息顺序回查 NapCat 历史（不回传 URL，不写缓存）；`retrieval_manifest` 加入只读最近游戏记录目录（仅 record_id/game/created_at，不读正文/回放，不创建数据库）；摘要触发改为连续性且达到 2000 token 或累计 4000 token，群聊参与记录改用纯用户文本；全仓 pytest 最终 **1,764 项通过，0 失败，45 条警告，237.70 秒**，发布 `context-retrieval-phase1.1-20261227-233143` / `context-retrieval-phase1.2-20261227-234015`，镜像 ID `sha256:20688b0a...` / `sha256:909a3678...`，仓库与镜像 7/7、1/1 哈希通过，容器运行且 OneBot 连接正常。
## 上下文与检索重构 Phase 2（2026-12-28 00:13 北京时间）

继续按冻结方案清理旧捷径并补齐统一检索边界：

- **移除窄正则旧路径**：删除 `message_references.py` 的 `visual_detail` / `is_image_question` / `meme_save_request` / `recent_image_request` / `resolve_recent_image_urls` / `_image_target`，以及 `local_interactions.py` 的本地“收藏表情包”正则拦截（`_MEME_SAVE_RE` / `_meme_request_kind` / `_meme_recent_request`）。`prepare_reference_context` 现在只解析显式引用消息并委托 `resolve_message_media_urls` 刷新引用媒体，不再从近期记录自动猜图、不再注册历史图片 URL；其他历史图片、视频、多图、他人图片、表情收藏全部经统一检索工具定位消息后按需读取。
- **收藏表情走统一工具**：`save_meme` 新增 `message_id` 参数，历史图片由 `resolve_message_media_urls` 按消息号回查；删除“以后可以直接让我把刚才那个表情包发出来”的缓存承诺；`send_meme` 仍必须使用搜索/回执中的明确编号。
- **统一检索网关**：新增 `RetrievalGateway`（`find` / `history` / `inspect` / `resolve_media`），`find_messages`、`search_chat_history`、`inspect_message_media` 共用消息结构与附件句柄；`history_runtime` 把 chatrecorder / NapCat 消息段归一为 `role/speaker/attachments` 句柄，不把 URL 写进上下文；`find_messages` 补齐消息前后锚点分页与平台历史回退。
- **游戏摘要不再预注入**：删除 `group_reply` 中按正则把 `[最近游戏结算记录…]` 正文塞进系统提示的旧路径；`retrieval_manifest` 只读列出最近记录元数据，由模型按需调用 `get_game_settlement_record`。
- **检索目录补全**：`retrieval_manifest` 新增 `pending_confirmations`（仅当前发话人名下未过期方案，`authorization.pending_for_scope`）、`scheduled_tasks`（只读读取定时消息与定时工具任务目录，不实例化服务）、`async_tasks`（图片任务与待描述媒体任务句柄）；私聊新增 `build_private_retrieval_manifest`，私聊回复也会注入目录并把图片/视频句柄随轮次持久化到 `conversation_turns.attachments`（兼容旧库自动加列）；窗口/主动接话判定改用统一时间线背景（含雪豹自己的真实回复）。
- **记忆与摘要作用域**：群参与摘要改为按群共享（`scope_id=group_id`），长期个人记忆继续按 `subject_user_id` 隔离；暂停学习成员不进入群共享摘要；摘要边界改为记录消息 ID 集合避免 QQ 随机消息号误判，按完整记录裁剪到输入预算，摘要提示要求合并重写、禁止写入私聊/个人长期记忆/隐藏身份；触发条件保留连续性 2000 token / 累计 4000 token 并补 24 条记录阈值。
- **验证与上线**：全仓 pytest **1,769 项通过，0 失败，45 条警告，234.20 秒**（退出码 0）。发布名 `context-retrieval-phase2-20261228-001322`，11 个 `src` 文件在仓库和镜像内均 11/11 哈希通过；新镜像 `xuebao-bot:context-retrieval-phase2-20261228-001322` / `latest`，ID `sha256:b28f0540846409103b56e088cf002cea43ecbc0a5bc9fe3afc82fb62da89a03c`（基于 `context-retrieval-phase1.2-20261227-234015` 增量），00:15:03 启动、00:16:52 OneBot 机器人 346241182 连接成功，`running`、`RestartCount=0`；备份 `/home/bylou/xuebao/backups/context-retrieval-phase2-20261228-001322/`。
- **追加（2026-12-28 02:01，`tool-result-model-relay-20261228-020102`）**：按“彻底杜绝工具结果走硬编码兜底、所有工具结果由雪豹自己转述”的要求，移除 `_tool_failure_short_circuit` / `_tool_failure_fallback` 和被删除的 `_node_failure`，`delivery_complete` 也不再直接返回工具文本而是回到主模型用自然口吻补充；积分退回失败、审核拒绝/追问、工具参数错误等全部结果先交给主模型，回答不合格时由模型按 `UNSAFE_REPLY_RULE` 重写一次，仍不合格则保持沉默，不再发系统模板句；工具轮数用尽时也改为无工具再请求一次让模型自然收尾；`GroupReplyMixin._get_response` 不再用 `outstanding_answer` 合成兜底回复；`tool_runtime` 强制工具失败链与 `api_runtime` 工具额度耗尽路径的硬编码话术改为静默。全仓 pytest **1,776 项通过，0 失败，45 条警告，227.37 秒**；4 个文件仓库/镜像 4/4 哈希通过，镜像 `sha256:848f552e54d0f03b92521efb08852f05bb316d13932b9cc1a5717a6eb620e7f0`，02:02:40 Running NoneBot、02:03:09 OneBot `346241182` 连接，`running`、`RestartCount=0`。
- **Token 成本实测口径**：`data/model_cost/usage.db` 自 12-27 至 12-28 共 34 条请求；其中 19 条带工具轮次，平均 prompt 4,045 / output 267 tokens（合计约 4.3k tokens/次），6 条多轮工具请求平均 5,246/550（约 5.8k tokens/次）。即此前每次工具失败跳过模型大致省 4.3k–5.8k tokens；截图两次失败约 8.6k–11.6k tokens。样本仅 34 条，仅作量级参考。
- **仍未完成或未实测**：真实模型与真实 QQ 群多轮/跨时段复测、真实媒体过期/撤回/权限限制、真实七日费用模拟等仍需线上实际流量与外部条件；旧线上按 `群号:用户` 存储的个人隔离摘要未迁移（新代码只读写群共享 scope，旧行保留不动，后续如需清理另行确认）；`search_chat_history` 对 chatrecorder 消息段的服务端附件提取依赖现有插件表结构，未在真实生产库验证其覆盖范围。

## 工具失败语气修复（2026-12-28 01:09 北京时间）

线上截图反馈“雪豹你能不能收藏一下这个表情包”回复“你目前没有执行这项操作的权限。”、“雪豹你发一下刚刚的那个表情包”回复“这次操作暂时没能完成，请稍后再试。”，核查与修复：

- **原因**：群 `760430808` 成员 `3125049051` 请求 `save_meme` 时，`require_admin` 校验未通过（收藏到本群共享表情库要求群主/管理员）；随后模型调用 `inspect_message_media` 返回失败（该次只记录 `success=False`，未记录参数与具体原因，未在测试环境复现真实参数）。旧实现 `tool_backends._node_failure` 对任何工具失败直接跳过模型，使用 `_tool_failure_fallback` 的固定模板句，因此呈现完全人机化的口吻。
- **修复（第一次，`tool-failure-tone-20261228-010924`）**：移除直接终结的 `failure` 节点；普通工具失败回到模型，追加 `FAILURE_REPLY_RULE` 约束其用雪豹自然口吻说明未办成原因、不照搬内部报错、不重复失败操作；`ModelRun.policy` 同步加入失败表达约束。模型不可用/空回复时回退到自然口吻安全文案。
- **修复（第二次，`tool-failure-model-first-20261228-013830`）**：按“不省失败回复的 token，优先自然人味”的要求，进一步取消普通带退分失败的确定性短路：所有非审核人话的失败（包括积分退回/退回失败）都交主模型自然表达，并在失败结果中附事实提示（退回多少积分、退回失败需管理员处理）；回答返回前做安全检查，若泄露内部报错/工具名、漏说退回事实或出现“再让我”式邀请，才回退到自然口吻安全文案。仅保留审核模型已生成的 `user_facing` 拒绝/追问语直接返回（本身已是自然语言，如“你想听哪一版？”），以及 `not_submitted` 校验失败现在也回到模型说明。全仓 pytest 最终 **1,774 项通过，0 失败，45 条警告，223.99 秒**；发布 `tool-failure-model-first-20261228-013830`，2/2 文件哈希通过，镜像 `sha256:8a932972c43d927e906ba379c9f3af09bf202aceacc9c0984ad7c92f631e79eb`。未向真实群发送测试消息。
- **修复（第三次，`tool-result-model-relay-20261228-020102`）**：彻底删除 `_tool_failure_short_circuit` / `_tool_failure_fallback`，`delivery_complete` 成功交付也改为主模型自然补充，审核拒绝/追问等所有工具结果统一回主模型转述；回答不合格时按 `UNSAFE_REPLY_RULE` 让模型重写一次，仍不合格保持沉默，不再发任何系统兜底句；`GroupReplyMixin._get_response`、`tool_runtime` 强制工具失败链、`api_runtime` 工具额度耗尽路径的硬编码话术一并移除。全仓 pytest **1,776 项通过，0 失败**；镜像 `sha256:848f552e54d0f03b92521efb08852f05bb316d13932b9cc1a5717a6eb620e7f0`，容器 `running`，OneBot `346241182` 已连接。未向真实群发送测试消息。

## 农场“熟了没”重复回复修复（2026-12-28 02:18 北京时间）

截图反馈“雪豹，熟了没”一次提问出现农场面板 + 文字 + 另一条引用回复，日志（群 1034063784，消息 1276187102，北京时间 02:07:55）显示：

- **原因一（选错工具 + 二次农场模型）**：主模型先调 `discover_operations` 再误选 `plan_farm`（经营方案工具），`plan_farm` 内部 `_farm_turn` → `_interpret` 又调用一次农场解析模型，随后程序发农场面板和 `farm_status` 文字。
- **原因二（工具已回复后主模型又补一条）**：`plan_farm` 返回 `delivered=True`，上一版“所有工具结果都回主模型转述”的改动又请求主模型生成“顺便把农场那边也安排好了，回执发在群里了喵”，形成第二条可见回复。
- **修复**：`task_policy` 将农场查询与经营意图拆分，“熟了没/多久成熟/作物/农场”只选 `query_farm`，只有买种、播种、收获、出售、开垦、经营方案等才加入 `plan_farm`；`plan_farm` 描述明确纯查询走 `query_farm`。`query_farm_core` 走 AI 工具时不再自己发文字，只发送农场面板图（用户说“只要文字”时不发图）并把状态文本作为工具结果返回，由主模型一次性自然转述；`plan_farm_core` 返回 `answered=True`。工具回合若全部为 `answered/pending`（工具已把完整回复或确认预演发给用户），直接结束不再追加主模型回复，避免重复。
- **验证与上线**：全仓 pytest **1,779 项通过，0 失败，45 条警告，210.79 秒**。发布 `farm-single-reply-20261228-021839`，3 个文件仓库/镜像 3/3 哈希通过；镜像 `sha256:90df52510fc24b84675b4103aa8a9d229c785c26f125af1057c8309eddbb6718`，02:19:57 Running NoneBot、02:20:18 OneBot `346241182` 连接，`running`、`RestartCount=0`。未向真实群发送测试消息。
- **架构一致性修复（`farm-structured-plan-20261228-023418`）**：`plan_farm` 改为接收主模型生成的结构化 `steps`（Pydantic 校验 1–30 项，描述列出 action 与字段），先由主模型调用 `query_farm` 读取真实状态；`plan_farm_core` 不再走 `_interpret`/隐藏的农场模型，直接复用程序校验与预演逻辑，`from_tool` 路径也不再设置草稿或触发模型；`query_farm` 返回文本结果由主模型转述。审计确认普通业务 `@ai_tool` 里只有 `plan_farm` 原来直接调用了对话模型（其余模型调用属于独立游戏主持/玩家、审核、分类、记忆等专用辅助或流程外能力，不是工具偷偷代答）。全仓 pytest **1,779 项通过，0 失败，166.71 秒**；1 个文件仓库/镜像 1/1 哈希通过，镜像 `sha256:b2bf43fd35a4a9205a27b3f3630b4f4d3d4a04990d0a8e7f93e2734e28a7fe4b`，02:35:32 Running NoneBot、02:36:21 OneBot `346241182` 连接，`running`、`RestartCount=0`。

## 主动回复误触发成就修复（2026-12-28 03:00 北京时间）

- **问题**：雪豹主动回复群友（尤其是命令打开互动窗口后继续接话）时，`handle_group_message` 的 `finally` 在发送成功后就调用 `record_chat_interaction` 和每日好感，未判断这是否是用户主动对雪豹发起交流，导致没有交流意愿的群友被解锁“雪豹之友/常来常往”等成就。
- **修复**：`ConversationState.summon` 增加 `direct` 标记并分用户记录 `direct_participants`，`window_is_direct(user_id)` 区分“用户直接找雪豹打开窗口”与“命令/菜单打开窗口”；`command_history.before_command` 以 `direct=False` 打开窗口；`handle_group_message` 仅在本轮为直接点名/回复雪豹、确认被称呼的 mention、或由直接对话打开的 window 时，才在成功发送后记每日互动好感和聊天成就；主动接话、命令窗口被动接话、纯业务 functional 触发的回复不计入。
- **验证与上线**：新增命令窗口被动接话不涨 `chat_count`、直接对话后的窗口续聊正常计数的回归；全仓 pytest **1,781 项通过，0 失败，45 条警告，202.79 秒**。发布 `interaction-achievement-scope-20261228-025951`，3 个文件仓库/镜像 3/3 哈希通过；镜像 `sha256:4b3e01dfa360092ce6c311bd02378ba609875db905c0836cdebc8a0b1bc458fe`，03:01:43 Running NoneBot、03:02:00 OneBot `346241182` 连接，`running`、`RestartCount=0`。未向真实群发送测试消息。此前已经误发到个人成就表的解锁记录未回滚（需另行确认是否清理）。

## 审计问题集中修复（2026-12-28 13:16 北京时间）

- **修复范围（对应审计 P0/P1 具体缺陷）**：
  - **身份与参数冲突（P0-01/P0-02）**：
    - `operations.unsafe_arguments` 放行 `inspect_message_media` 的合法必填 `message_id`（`get_image_generation_progress` 已有例外）；`save_meme` 的工具参数改为 `target_message_id`（历史图片目标），不再与当前请求 `message_id` 混淆；ServiceBridge 不再向进度查工具注入当前追问消息ID；`get_image_generation_progress` 省略参数时按用户查询最近画图任务。
    - `guard_tool` 的群号身份比较按 0 归一化，标准私聊事件缺少 `group_id` 时不再被拒；私聊工具目录只暴露 `find_messages/search_chat_history/inspect_message_media` 与长期记忆工具，不展示农场/游戏/表情库/提醒等群能力。
  - **数据范围（P0-03）**：`_payload_matches` 严格要求群号一致，私聊校验对端 QQ 与会话归属；群共享摘要记录保留来源 `user_id` 并在合并时剔除暂停学习成员的记录；`list_reminders` 只返回任务摘要字段（`task_id/name/type/schedule/enabled/kind/tool_name`），不再带执行参数、上下文快照和历史结果；MCP 调用元数据移除 `service_config`、媒体索引等完整上下文。
  - **确认与副作用（P0-04/P1-02）**：真实授权预演（`success=False, pending=True, delivered=True`）不再被判为 `any_failed`，直接结束不追加失败解释；`tool_delivery.has_answer` 尊重显式 `answered=False`（音乐卡片降级为文本链接不提前终止后续约束/扒谱目标）；画图后台任务发送前先持久化 `status='delivering'`，恢复时不重复发送并标记 `delivery_unknown`，发送后持久化/记忆失败不再走失败退款；Suno 上传成功与通知发送解耦，返回 `uploaded=True, notified=False` 不回退成上传失败，并区分 `pending_generation/ready_upload_failed/uploaded`；文件整理/重名删除返回结构化计数与 `partial` 标志。
  - **服务命令结果（P1-01）**：新增 `normalize_command_result`，根据真实发送记录把返回 `None` 或 `status=True`/`matcher_flow_finished` 的原生命令记为成功并带交付；失败 `status=False` 保持失败；已直接发送结果的工具在定时执行中不再重复发送结果/失败通知，部分完成记录状态为 `partial`。
  - **参数校验与恢复（P1-03/P1-04）**：记忆/历史手工注册工具在参数校验失败时返回 `not_submitted=True, parameter_error=True`；同参数重复提交原校验错误时保留 `parameter_error` 不丢失纠参机会；`ToolRegistry` 增加 `read_only` 声明与逻辑只读工具集（不再用业务 `category=="query"` 误判）；参数纠参使用独立 `budget.recoveries` 计数（每个工具最多额外 2 次），首次纠参使用 `tool_choice=auto` 允许模型先调用只读查询补真实数据，若模型只回文字再强制调用目标工具；连续对话窗口额度改为每个用户请求只扣一次（单请求仍受 10 次模型请求硬上限约束），工具循环和纠参不再逐次耗尽窗口轮次。
  - **农场与交付（P1-05/P1-07/P1-08）**：`plan_farm_core` 依据真实发送记录与待确认方案状态返回 `answered/delivered`，澄清或错误直接发送时不再误报或生成重复回复；定时目标任务只在 `schedule_tool_call` 真正成功后加入本轮跳过集合；只读/查询类工具结果不再在同一请求内被 `equivalent` 缓存复用；中间工具结果（目录加载）不参与失败时的最终回复兜底；`task_context.parse_task` 支持保存 `goals`，修复 `complex_request` 读取 `goals` 的断点。
  - **历史与互动统计（P1-07/五）**：`model_projection` 保留 `next_cursor/coverage/gap/has_more/returned` 等翻页元数据；历史结果只对真正进入返回的记录标记已读；菜单开窗、后台媒体完成开窗改为 `direct=False`，`stop_chat` 同步清理直接参与者，私聊未发送成功不记互动成就，普通聊天发送限制只对聊天流程的非工具交付记账；群聊工具上下文的 `message` 采用合并后的有效用户文本。
  - **工具专项**：`get_group_member_list` 总人数按未截断的全量成员计算；B 站搜索缓存按 `(群, 用户)` 隔离；`describe_user_avatar/describe_image/describe_video` 底层错误文本不再标成功；`show_feature_help` 发送失败如实返回失败；`tarot_reading` 对 `None` 卡名安全；ServiceBridge 传递可选参数时不再用 `None` 覆盖业务默认值；`audio2midi` 本地权重缺失时直接报错、不回退 HuggingFace 下载，并加导入锁。
- **测试**：新增 `tests/test_audit_remediation_runtime.py`、私聊目录/身份、真实预填状态、私聊媒体范围、历史翻页元数据、参数重试辅助查询/强制重试、图片进度参数等回归，更新窗口额度与工具状态相关断言。全仓 pytest **1,805 项通过，0 失败**。
- **发布**：`audit-identity-contract-20261228-131648`，31 个文件仓库/镜像 31/31 哈希通过；离线探测 `COMPILE_OK True`、`AUDIT_PROBE_OK`（参数保护放行、`answered=False` 判定、历史翻页元数据保留、命令结果归一）。镜像 `sha256:de0613ea26513baeeaea876b56e8bcb435afdc69f8d519155a2b3331f4aed239`；容器 `running`、`RestartCount=0`，12-28 05:19:24 Running NoneBot、05:20:12 uvicorn 启动完成、05:20:34 OneBot `346241182` 已连接；远端 src `REMOTE 550 LOCAL 553 CHANGED 0 ONLY_LOCAL 27 ONLY_REMOTE 24`。
- **验收边界/仍未完成**：本次未向真实 QQ 群发送测试消息；110 项决定的完整逐项证据评级、跨确认/跨进程/后台任务统一用户任务状态机、192 条指令全链路真实业务验收、多机器人同群并发状态隔离、既有生产库迁移与真实费用/成功率实测仍未全部完成，不能据此宣称冻结基准与 13 批次全部收口。

## 工具参数校验失败与同轮强制重试（2026-12-28 12:09 北京时间）

- **线上现象**：2026-12-28 11:50:32、11:50:57、11:51:24 连续三轮用户要求卖仓库果实，日志每轮均为 `open_tool_category → query_farm → plan_farm success=False`，前两轮模型直接向用户回复“提交方案时漏了步骤参数，没提交成功”；第三轮模型在同轮先失败一次后再次 `plan_farm` 才成功。实测前两轮没有发生任何自动重试或模型重试。
- **根因一（模型根本看不到 `steps` 参数定义）**：`ai_tool(input_model=_FarmPlanInput)` 只做执行后的 Pydantic 校验，`ai_tool` 装饰器在没有显式传 `parameters` 时把工具 schema 置为 `{"type":"object","properties":{},"required":[]}`；`plan_farm`、`query_farm` 等工具的模型 schema 因此是空参数对象。`plan_farm` 的 `steps` 只写在描述文字里，没有作为必填字段出现在 function schema 中，模型持续漏填。
  - 修复：`src/support/core.py` 新增 `tool_parameters_from_model()`；`ai_tool` 未显式提供 `parameters` 时自动把 `input_model` 转成真实 JSON Schema（properties/required/$defs）；`_FarmPlanInput.steps` 增加必填说明（经营步骤、各 action 字段、出售全部示例）。`plan_farm` schema 现在包含 `properties.steps` 且 `required=["steps"]`；`query_farm` 包含 `properties.view`。
- **根因二（参数错误重试链断裂）**：
  - `ServiceBridge._execute_ai_tool_method` 的参数校验失败/受保护字段失败、`plan_farm_core` 缺 `steps`、`_execute_tool_calls` 的 JSON 参数无效/步骤依赖参数错误，原来都只是普通 `success=False`，没有可重试分类；
  - `_node_tools` 的参数重排只认失败信息以 `"工具参数无效"` 开头，`参数校验失败` 不命中；`Execution.invoke` 的同参数自动重试只对 `retryable`（仅 Timeout/Connection）和只读/未提交成立，`plan_farm` 不命中；
  - 模型拿到 `success=False` 后默认按 `FAILURE_REPLY_RULE` 向用户说失败，前两轮都没有再调 `plan_farm`。
  - 修复：
    1. 上述参数校验/缺失路径统一返回 `not_submitted=True, parameter_error=True`，并在 `tool_results` 摘要中透传；
    2. `_node_tools` 将 `parameter_error` 或消息以 `"工具参数无效"` 开头的失败视为“尚未提交的参数错误”，在 `budget.replans < 2` 内不置 `any_failed`，记录 `parameter_retry_tool` 与错误信息；
    3. `_node_model` 追加 `PARAMETER_RETRY_RULE`（明确“校验未通过、未提交、无操作/扣费，不要回复失败，按参数定义补齐后立即重调同一工具”）与上次错误信息，并对同一工具强制 `tool_choice={"type":"function","function":{"name":工具名}}`（同时关闭思考以兼容 DeepSeek 强制函数选择）；模型在同轮补齐 `steps` 后成功返回 `answered=True`，直接结束不追加第二条回复；
    4. 重试最多 2 次，超过后仍按既有失败回复校验/静默策略处理，不会无限循环或编造成功。
- **测试**：新增 `test_parameter_validation_failure_forces_same_tool_retry_before_answering`（双后端，验证第一次 `plan_farm` 缺参数失败后，下一次模型请求被强制为 `plan_farm`、携带重试规则且不含“上一轮工具调用没有成功”，补齐 `steps` 后成功且无第二条回复）、`test_farm_tools_expose_input_model_schema_to_model`（验证 `plan_farm` required steps 与描述、`query_farm` view）；`test_farm_runtime.py` 断言参数校验失败带 `not_submitted/parameter_error`。全仓 pytest **1,792 项通过，0 失败**。
- **验证与发布**：发布 `farm-param-retry-20261228-120856`，4 个文件仓库/镜像 4/4 哈希通过；新镜像离线探测：
  - `PLAN_FARM_PARAMS ['steps'] ['steps']`、`QUERY_FARM_PARAMS ['view']`；
  - `RETRY_RULE_OK`、`LOOP_RETRY_HOOK_OK`、`COMPILE_OK True`。镜像 `sha256:0a5b20c1c5f03162dd76f99264424f0a54ba6a07f915572b9f7aeddb784f68ff`；容器 `running`、`RestartCount=0`，12-28 04:11:03 Running NoneBot、04:11:36 uvicorn startup、04:11:41 OneBot `346241182` 已连接；远端 src 核对 `REMOTE 550 LOCAL 553 CHANGED 0 ONLY_LOCAL 27 ONLY_REMOTE 24`。
- **验收边界**：未向真实 QQ 群发送测试消息；下次真实农场经营请求（例如“把仓库果实全卖了”）应在日志中看到 `plan_farm` 首次若失败带 `parameter_error`、下一轮强制重试补齐 `steps` 成功，无需用户重复催；既有未确认的农场方案未被改动。

## 分层工具目录与按需加载（2026-12-28 03:55 北京时间）

- **问题**：旧 `task_policy.select_tools` 用正则 + 中文二字词重合 + 工具 triggers + 固定宽度（4/8/12）筛选工具，存在两类硬伤：
  - 触发词没覆盖“把它扒下来”时，`audio2midi_transcribe` 根本不进入模型工具列表，模型只能说没有工具；
  - 查询里的称呼“雪豹”与很多工具描述重合，复合请求放宽到 12 个工具后，海龟汤、狼人杀、农场等无关工具凑数进入，干扰选工具；`discover_operations`/`perform_operation` 每轮固定占用额度。
- **改造**：新增 `src/services/_ai/tool_catalog.py`，将 101 个业务工具归入 9 个类别（`context` 上下文与记忆、`music` 音乐与音频、`image` 图片与视频、`memes` 表情包、`farm` 雪豹农场、`games` 游戏与娱乐、`schedule` 提醒与定时、`group` 群聊信息与管理、`help` 功能菜单与帮助）。
  - 初始请求只附带 `open_tool_category`、`search_tools` 两个目录导航工具；每轮请求动态追加目录系统提示（类别 key、标题、用途、已打开标记，并附带 `_resolved_task` 的当前意图解析参考）。
  - 模型先按用户意图判断类别 → 调用 `open_tool_category` 打开类别（支持一次打开多个）或 `search_tools` 用自然语言搜索 → 该类别的工具名、描述和完整参数 schema 在下一轮请求中加载，模型再直接调用业务工具。
  - `task_policy.select_tools` 旧关键词筛选被删除；`tool_schema._get_openai_tools_schema` 改为仅按功能开关/权限/exclude 参数硬过滤后编目，不再在 `discover_operations` 存在时隐藏服务命令工具；模型仍可打开 `help` 类使用 `discover_operations`/`perform_operation` 兜底；服务命令直调仍走 `guard_tool` + `invoke_command`/`run_service` 的权限检查与预演确认。
  - 工具循环 `_node_model` 每轮重算当前可用 schema（打开类别后立即生效）；`_execute_tool_calls` 通过共享的 `_tool_catalog` 状态把加载结果写回；`_call_forced_tool_once` 强制路由时自动把目标工具置为已加载并放入本轮 schema；`dialog_runtime.set_character` 移除了旧的 101 工具静态清单，`group_reply` 的 `[本群可用指令]` 提示同步改为“先按意图打开类别/搜索，再调用业务工具”。
  - 旧工具触发词字段仍保留在工具元数据里，只作为 `search_tools` 的检索索引和旧入口兼容，不再决定工具对模型的可见性。
- **测试**：新增 `tests/test_ai_tool_catalog_runtime.py`（全部注册工具恰好映射到目录且无遗漏/重复、初始只给两个导航工具和目录提示、打开 `music` 后加载 `audio2midi_transcribe` 等完整 schema、自然语言搜索“把音频扒下来转成 MIDI”命中并加载 `audio2midi_transcribe`、“作物还要多久成熟”命中 `query_farm`、“画一张图生成图片”命中 `generate_image`、未知类别返回可重试的类别清单、LangGraph 工具循环执行 `open_tool_category` 后下一轮请求已包含音乐类工具 schema 且带目录系统提示）；同步更新旧 `select_tools` 相关测试。全仓 pytest **1,789 项通过，0 失败**。
- **验证与发布**：发布 `tool-catalog-layer-20261228-035549`，10 个文件仓库/镜像 10/10 哈希通过；新镜像离线探测（`--network none`）：
  - `INITIAL_TOOLS ['open_tool_category', 'search_tools']`；
  - 打开 `music` 后 `AFTER_OPEN_TOOLS ['open_tool_category', 'search_tools', 'audio2midi_transcribe', 'multincm_search_song', 'multincm_get_song_url']`；
  - 搜索“把音频扒下来转成 MIDI”命中 `audio2midi_transcribe`、`multincm_get_song_url`、`multincm_search_song`；
  - 目录提示存在；`compileall` 通过。镜像 `sha256:a913eb9711d99fcc04d0db0c105f963cb6021f9f9240c73fa8ec841affd384fc`；容器 `running`、`RestartCount=0`，03:57:17 Running NoneBot、03:57:38 OneBot `346241182` 已连接；远端 src 核对 `REMOTE 550 LOCAL 553 CHANGED 0 ONLY_LOCAL 27 ONLY_REMOTE 24`。
- **验收边界**：未向真实 QQ 群发送测试消息；线上真实模型的“目录→开类别→业务工具→转述”完整链路需在真实群聊下一条请求中复测；目录提示会额外占用每轮约数百 token（换取初始只带 2 个导航工具与按需加载）。

## 扒谱 BasicPitch 离线修复（2026-12-28 03:19 北京时间）

- **线上现象**：用户说“点一首钢琴曲，随便点一首，然后你把它扒下来”，雪豹回复“扒谱这件事我手上没有能扒谱的工具”。日志显示该轮只向模型传了 12 个工具，不含 `audio2midi_transcribe`；且生产容器没有 HuggingFace 模型缓存，网络访问 HuggingFace 不可达/长时间阻塞，`audio2midi.basic_pitch_pitch_detector` 在模块导入时执行 `hf_hub_download(...)` 会卡住或失败，导致 BasicPitch 与 fallback 一起不可用。
- **修复**：下载 BasicPitch 权重 `nmp.pth`（75,374 字节，SHA-256 `a509ca583bd1828dd67247f6ef0d6a27a6f037cc6e817e38fad7975b3de95873`）随镜像打包到 `src/services/_audio2midi/nmp.pth`；加载时临时把 `huggingface_hub.hf_hub_download` 指向本地权重，先 import librosa fallback，再单独 import BasicPitch（BasicPitch 不可用不影响 librosa 兜底）；`_ensure_audio2midi_available` 改在 `asyncio.to_thread` 执行，避免同步 import 阻塞事件循环；`_get_basic_pitch_detector` 显式传本地权重并校验存在。`task_policy` 为“扒谱/扒下来/扒一下/扒出来/扒成/转 MIDI”等召回 `audio2midi_transcribe`，工具 description/triggers 同步；`delivery_complete` 后不再禁止继续调用工具，复合请求（点歌→扒谱）可继续下一步。
- **验证**：新镜像内 `docker run --network none` 离线探测通过：`AVAILABLE True BASIC True`，首次导入 32.21s（另在 to_thread，不阻塞事件循环），模型初始化 0.28s，2 秒 440Hz 正弦波预测 2.5s 生成 64 字节 MIDI；全仓 pytest **1,785 项通过，0 失败**。发布 `audio2midi-offline-20261228-031937`，4 个文件仓库/镜像 4/4 哈希通过，镜像 `sha256:9db89596f85453b3989d96d877f4c0edb83828060f54ea02c241ad0fd7e561a0`，03:22:04 Running NoneBot、03:22:24 OneBot `346241182` 连接，`running`、`RestartCount=0`；未向真实群发送测试消息。

## 61 项问题与验收边界

| 问题 | 对应决定或场景 | 本地进展和缺口 |
|---|---|---|
| Q01 省略对象 | B01 · R01、R02 | 已接入本人历史经营账和近期任务。跨时段省略对象仍需真实语料验证 |
| Q02 纠正无效 | B02 · R03、R08 | 增加当前指令纠正提示、交易范围校验与用户记忆修正。连续误答恢复未逐条验证 |
| Q03 前文丢失 | B01 · B03 · R04、R05 | 保留同一发言人的近期请求、结果及工具交付信息，窗口判断使用有限个人背景 |
| Q04 具体问题只发面板 | B06 · R06、R07、R27、R40～R42 | 农场查询和补答已有真实引擎测试。未证明所有图文工具的文字内容都回答了问题 |
| Q05 否认自己发过图片 | B02 · B06 · B12 · R08、R22 | 原图消息归属、附件回执及回查路径有模拟断言。真实平台撤回、过期和断链仍需复核 |
| Q06 要求手输指令 | B08 · R12、R27 | 复跑 192 条入口，正式会话和受限入口沿用权限规则。仍需真实模型口语测试 |
| Q07 收益与库存算错 | B07 · R09 | 预演区分库存、补购、余额及预算。未穷举多季混种和成本不全的净利追问 |
| Q08 组合经营中断和失败无恢复 | B07 · B08 · B09 · R10～R12、R23、R32～R35 | 真实账验证清枯株、补购、收种、误加出售、预算拆错等。锁冲突可重试，提交后超时仍需跨系统核账 |
| Q09 口头确认后不执行 | B02 · B08 · B11 · R13～R15 | 确认前复核，已消费授权防重，农场可恢复未过期待确认方案。其他闭包式确认未跨进程恢复 |
| Q10 到期经营 | B10 · B11 · R28、R36、R37 | 只登记一次，按成熟时间推算，复核主体、批次、费用及 30 分钟窗口。未迁移生产存量 |
| Q11 语气失当 | B03 · R03、R04 | 补充纠错和不满时的表达约束。实际语气需语料评估 |
| Q12 插入别人的交流 | B04 · R16、R38、R39 | 等待 120 秒、检查后续回应和受话对象，日限 12 次，群冷却 30 分钟。语义接话率未实测 |
| Q13 「别说了」识别不稳定 | B05 · R17 | 覆盖别烦我、先别说了、不用回了和本人再次召唤。保留其他成员的会话 |
| Q14 听音乐却只看画面 | B13 · B14 · R20～R22、R31 | 本地音轨和后段取样可测，并补充峰值、静音占比、可选频谱重心与节拍估计；这些信号级证据仍不能证明听懂语音、作品或演奏 |
| Q15 古典作品与录音匹配错误 | B15 · R18、R19 | 点歌按作者候选和版本线索核对，卡片后给出名称。真实供应商结果与版本准确率未测 |
| Q16 发了进度却没有下文 | B09 · B11 · B12 · R22、R23、R29 | 区分进度与文字答复；媒体成功但文字失败时明确补缺项与原因，避免重复已发媒体。外部异步任务的重启后续查、补发未全部贯通 |
| Q17 工具成功但目标落空 | B06 · B09 · B11 · R06、R12、R18、R21～R23 | 执行结果、依赖和未答项目分别判断。尚无全业务真实目标完成率 |
| Q18 狼人杀 AI 表现差 | R30 | 原有狼人杀测试纳入回归；新增脱敏回放与逐席位可见性/目标一致性审计，结算保存不含私密的公开摘要。未获得相应对局的脱敏完整回放，未据评价修改角色策略 |
| Q19 谁是卧底反复平票 | B16 · R24 | 连续两轮未放逐时平局收尾，揭示身份且无平局奖励 |
| Q20 海龟汤题库和陪玩状态 | B17 · R05、R25 | 题目筛选、近期记录、人工复核及独立主持测试。存量题库未完成人工逐题复核 |
| Q21 不清楚功能为什么不可用 | R27 | 保留服务及权限检查。真实语料下的功能可用性解释未逐项验收 |
| Q22 治理巡检和邀请声望结算报错 | B18 · R26 | 修正缺失群枚举方法，按机器人群列表检查并隔离失败。未对生产账号补算 |
| P01 形成依赖模型主动选工具 | M01、M09 · R56～R58、R83 | 本人明确记忆与客观使用统计有证据。自然透露稳定信息的静默抽取仍依赖模型 |
| P02 业务与经历脱节 | M02～M04、M10 · R59～R61、R87 | 接入有成功依据的主动业务事件。无完成状态的旧业务不能计作成功 |
| P03 个人主体约束不足 | M11～M15 · R66～R70、R77～R79 | 个人主体隔离。跨群实现两群明确指定非敏感偏好与称呼的双群校验、确认和撤销，敏感内容拒绝；公开群文化与群内含义仅做表情语境记录，尚未完整接入其他群体知识 |
| P04 整句匹配漏查 | M17 · R65、R66、R86、R89 | 支持主题映射、词元与字符稀疏向量召回。未做大规模语义对照 |
| P05 缺少行为归纳 | M02～M07、M16 · R59～R61、R74、R80 | 近 7、30、90 天统计。农场可按需读历史操作账，其他业务未全量回溯 |
| P06 跨时段经历与事项缺口 | M07、M08 · R62～R64、R84 | 复用近期任务与摘要。摘要分层已实现：临时未完话题 7 天并可随继续讨论延长、普通经历 90 天、重要长期经历不过期；持续事项仍需与业务对象实时生命周期继续衔接 |
| P07 纠正、时效与来源不完整 | M08～M10、M14、M15 · R72～R76、R87、R90 | 控制项可复核范围，重置摘要和禁止重学；记忆纠正保留 `corrected` 与最多 5 条 `previous_contents`，立即以新内容替代检索；遗忘清理摘要并写最小防重建标记。多源历史冲突和并发纠正仍需验证 |
| P08 理解前背景不足 | M01、M17、M18 · R62～R65、R71、R86 | 绑定群、本人及机器人，窗口使用相关记忆。召回准确率未实测 |
| P09 缺少质量反馈 | M09、M17 · R82、R83、R89、R90 | 检索故障有降级；新增形成、检索、命中/未命中、采用、纠正、遗忘、拒绝、失败分段计数与 `quality_report()`。真实长期质量指标和维护压测未完成 |
| V01 主模型先看到编号 | VI01、VI03 · R91、R92 | 原生图文装入本轮请求，验证顺序及临时性 |
| V02 额外识图调用 | VI01～VI03 · R91、R104 | 普通图片走主模型。链接失效按原消息核对并有界重取 |
| V03 描述中转损失细节 | VI06 · R93、R99、R100 | 原图可送主模型，未评估真实细节辨识率 |
| V04 固定播报 | VI07、VI08 · R104、R112、R115 | 取消图片固定播报，长视频进度单独处理 |
| V05 纯图片归属 | VI05 · R92、R93 | 按原群、消息、发言人核实归属，纯图真实互动待测 |
| V06 多图与段落 | VI04 · R94、R95 | 有序图文、分批及长图处理，跨批比较准确率待测 |
| V07 跨消息追问 | VI03、VI04、VI12 · R96～R101 | 乐谱追问、隐式指代、原图失败和错群回查已有模拟；已修复 OneBot 数组响应回查并支持“刚刚发的图片/这是什么/这个表情包”等最近图片追问，仍待真实群复测 |
| V08 图片、业务及记忆脱节 | VI05、VI23、VI24 · R102、R103、R129 | 缩小工具可见媒体范围，不将签名链接写入新近期记录。授权和临时缓存全链路未逐项验收 |
| V09 图片与视频耦合 | VI01～VI03、VI09 · R105、R106 | 图片和视频路径分开 |
| V10 部分视频覆盖不足 | VI09 · R107、R108 | 本地视频覆盖后段抽样，未测远程实片 |
| V11 音轨证据不足 | VI10 · R109～R111 | 本地音轨增加峰值、静音帧占比、可用时频谱重心与节拍估计，并明确未核实语义/旋律/和声/演奏；远程视频仍声明未核验音轨。缺少真实音频听评与外部语义证据 |
| V12 错误可被当成成功 | VI02 · R104、R113 | 识别失败不缓存成正常结论，仍需复核供应商语义错误 |
| V13 长任务缺终答 | VI08 · R112～R114 | 长视频进度与补答检查。实际超时、撤回、重启补发未完整联调 |
| V14 主要靠手动收藏 | VI13～VI18 · R115～R121、R128 | 群管理员确认开启，按候选筛选、原图摘要去重、限额、删除保护 |
| V15 缺少使用语境 | VI22、VI23 · R122、R123、R129 | 群表情库保存情绪、用途、本群含义、不适用场合、来源与置信度并在自动收藏/使用中合并累积，选择时跳过命中不适用场合的候选；真实群内特殊梗的长期学习效果未实测 |
| V16 表情回复选择不统一 | VI19～VI21 · R122～R125 | 自动选择改为语境映射，轻松闲聊满足条件时普通回复可只发表情，认真/执行/确认/失败/索取仍须文字；个人“别给我发这张”与管理员“本群禁用这张”经确认后对搜索、发送、自动使用统一生效。已补自然语言“收藏这个表情包→确认入库→把刚才的表情包发出来”流程及 `save_meme`/无编号 `send_meme` 工具；真实 QQ 与模型选择效果待复测 |
| V17 保存边界不完整 | VI12、VI17、VI24 · R118、R126～R129 | 自动收藏默认关闭，按群隔离。生产开关保持不变 |
| V18 验收未覆盖完整体验 | VI01～VI24 · R91～R130 | 本地构造图片和视频，不代表外部实测 |
| K01 只有用量汇总 | CO15、CO21 · R131、R133、R160 | 新增逐次账与分层费用估算 |
| K02 缓存成本不可见 | CO10、CO15 · R132、R143 | 记录缓存字段和缺失情况，缺失不伪造实际命中 |
| K03 单次请求不可追溯 | CO14、CO21、CO22 · R131～R135 | 关联需求和请求、供应商标识与耗时。无逐笔供应商账单 |
| K04 需求与调用脱节 | CO01～CO06、CO14 · R136、R141、R145～R154 | 同轮任务有关联。跨确认、新进程与部分后台任务仍缺完整关联 |
| K05 候选过多 | CO07～CO10 · R139～R143 | 动态工具候选及上限，未完成真实冷门能力召回率比较 |
| K06 缺少输入构成 | CO10、CO11 · R131、R143、R144 | 分列工具定义、历史、正文与视觉估算 |
| K07 辅助调用分散 | CO12～CO14 · R135、R138、R139、R147～R151 | 主请求和部分辅助请求共用入口。尚未完成全部独立供应商对账 |
| K08 独立调用覆盖不全 | CO14、CO21～CO22 · R136、R137、R158 | 接入部分游戏主持和记忆维护计量。仍需逐一核实旁路 |
| K09 媒体成本分散 | CO16、CO18、CO21 · R137、R158、R160 | 记录图文和视频相关调用。未核价项保持未知 |
| K10 缺金额约束 | CO14～CO20 · R150～R156、R158 | 实现预留及多级检查、70%/90% 输出收紧，金额限制默认模拟，保存模拟起始日与逐次等级。未运行七个真实完整自然日 |
| K11 余额风险滞后 | CO23 · R155、R157 | 余额按小时读取及低额保护有本地测试。未发送真实告警或更改余额 |
| K12 成本与完成质量分离 | CO20、CO22、CO24 · R159、R160 | 运维摘要与报表区分尝试、交付需求、失败、估算、未知和每成功需求成本；模拟报表给出受影响需求、节省估计、费用分布与疑似误拦风险。未测真实成功需求成本降幅 |

## 本批代码、测试和规则文件

只列本批处理的路径。另有本文记录验收，不覆盖既有实施基准及工作区其他变更。

| 文件 | 处理内容 |
|---|---|
| [src/services/_ai/tool_orchestration.py](../../src/services/_ai/tool_orchestration.py) | 收敛正式工具编排，取消内部循环分支 |
| [src/support/ai/config.py](../../src/support/ai/config.py) | 移除旧编排选择配置 |
| [src/support/ai/__init__.py](../../src/support/ai/__init__.py) | 调整 AI 配置导出 |
| [src/support/tool_delivery.py](../../src/support/tool_delivery.py) | 区分进度、媒体与最终文字，统一补答判断 |
| [src/support/group.py](../../src/support/group.py) | 记录真实发送回执，附件复制到按群隔离的共享目录 |
| [src/services/_farm_plan.py](../../src/services/_farm_plan.py) | 按真实库存、地块和预算模拟，纠正多余出售和错误拆步 |
| [src/services/farm.py](../../src/services/farm.py) | 实现农场查询文字、方案校验、待确认恢复、结算与锁冲突重试 |
| [src/services/_ai/task_policy.py](../../src/services/_ai/task_policy.py) | 筛选工具、压缩模型可见数据、检查依赖和执行上限 |
| [src/services/_ai/tool_schema.py](../../src/services/_ai/tool_schema.py) | 为复杂步骤声明目标与完成条件 |
| [src/services/_ai/model_requests.py](../../src/services/_ai/model_requests.py) | 统一模型请求计量、流式结算、低余额限制及调用次数 |
| [src/services/_ai/api_runtime.py](../../src/services/_ai/api_runtime.py) | 装配原生图文，受限时保留已有事实并说明缺项 |
| [src/services/_ai/tool_execution.py](../../src/services/_ai/tool_execution.py) | 同轮并发、依赖检查、结果复用、失败限制和点歌回执 |
| [src/services/_ai/group_reply.py](../../src/services/_ai/group_reply.py) | 限定原图范围并补答，普通聊天接入表情 |
| [src/services/_ai/tool_backends.py](../../src/services/_ai/tool_backends.py) | 用 LangGraph 处理工具后续决策与部分失败 |
| [src/services/who_is_spy.py](../../src/services/who_is_spy.py) | 连续两轮无人出局的平局和无奖励结算 |
| [src/services/_vision/tools.py](../../src/services/_vision/tools.py) | 去除图片固定播报，区分视频耗时与失败 |
| [tests/test_ai_tool_history_runtime.py](../../tests/test_ai_tool_history_runtime.py) | 更新编排与历史约束用例 |
| [tests/test_ai_tool_feedback_runtime.py](../../tests/test_ai_tool_feedback_runtime.py) | 更新工具结果和点歌交付断言 |
| [tests/test_farm_runtime.py](../../tests/test_farm_runtime.py) | 覆盖农场真实引擎、确认、金额、过期、重启与防重 |
| [src/services/_ai/conversation_state.py](../../src/services/_ai/conversation_state.py) | 候选等待、停止说话、近期记录脱敏和交付摘要 |
| [src/services/_ai/conversation_runtime.py](../../src/services/_ai/conversation_runtime.py) | 受话人、后续回应、停止交流和背景判断 |
| [src/services/_memory/sqlite_store.py](../../src/services/_memory/sqlite_store.py) | 按范围过滤，本地主题与字符向量补充检索 |
| [src/services/_memory/runtime.py](../../src/services/_memory/runtime.py) | 本人记忆、摘要、行为统计、历史农场账和维护计量 |
| [tests/test_conversation_windows.py](../../tests/test_conversation_windows.py) | 更新插话等待、冷却和每日上限验证 |
| [tests/test_conversation_queue_runtime.py](../../tests/test_conversation_queue_runtime.py) | 补充受话人、用户暂停、候选与会话队列验证 |
| [src/services/_schedule/policy.py](../../src/services/_schedule/policy.py) | 统一群配额、存量周期检查、通知限速和任务领取 |
| [src/services/schedule.py](../../src/services/schedule.py) | 在创建、编辑和恢复时校验身份及额度 |
| [src/services/_schedule/store.py](../../src/services/_schedule/store.py) | 保存调度来源，统一消息回调入口 |
| [src/app.py](../../src/app.py) | 启动检查、定时治理、群枚举及余额巡检 |
| [src/services/_schedule/executor.py](../../src/services/_schedule/executor.py) | 回调前复核身份，区分执行和投递异常，恢复单次任务 |
| [src/support/model_cost.py](../../src/support/model_cost.py) | 建立按尝试计量、预留、结算、余额、月汇总及报表 |
| [src/vendors/nonebot_plugin_sp/ai_host.py](../../src/vendors/nonebot_plugin_sp/ai_host.py) | 海龟汤主持请求接入统一计量 |
| [src/ops_panel.py](../../src/ops_panel.py) | 运维权限下提供费用摘要 |
| [src/services/_ai/native_media.py](../../src/services/_ai/native_media.py) | 原生图片组装、长图和动图处理、QQ 临时链接刷新 |
| [src/services/_ai/tool_runtime.py](../../src/services/_ai/tool_runtime.py) | 移除旧的编排选择分支 |
| [src/services/_ai/assistant.py](../../src/services/_ai/assistant.py) | 私聊图文和请求归属 |
| [src/services/local_interactions.py](../../src/services/local_interactions.py) | 接入记忆、表情和海龟汤反馈入口 |
| [tests/test_service_decorator_runtime_matrix.py](../../tests/test_service_decorator_runtime_matrix.py) | 更新服务装饰器与工具调用矩阵 |
| [src/services/_farm_alarm.py](../../src/services/_farm_alarm.py) | 一次性经营时间推断、登记、复核与过期处理 |
| [tests/test_architecture_runtime.py](../../tests/test_architecture_runtime.py) | 新增隔离数据库、媒体、工具、费用、附件及恢复集成测试 |
| [src/services/natural_commands.py](../../src/services/natural_commands.py) | 自然语言农场查询及本地业务媒体补答 |
| [tests/test_natural_command_inventory.py](../../tests/test_natural_command_inventory.py) | 指令清单和口语变体回归 |
| [src/services/_vision/describe_api.py](../../src/services/_vision/describe_api.py) | 视频时间采样、音轨检测、失败处理及调用记录 |
| [src/services/_meme_library/automatic.py](../../src/services/_meme_library/automatic.py) | 群内授权收藏、个人拒绝、限额和按语境发送 |
| [src/services/_meme_library/store.py](../../src/services/_meme_library/store.py) | 原图摘要查重和删除检测 |
| [src/services/meme.py](../../src/services/meme.py) | 表情实际发送回执及删除后防重收 |
| [src/services/registry.py](../../src/services/registry.py) | 接入主动功能使用统计 |
| [src/support/core.py](../../src/support/core.py) | 记录业务交付和实际功能使用 |
| [src/services/_meme_library/media.py](../../src/services/_meme_library/media.py) | 限制远程图片读取大小及重定向 |
| [src/services/_memory/controls.py](../../src/services/_memory/controls.py) | 个人记忆管理和限定两群共用称呼的确认与撤销 |
| [docs/who-is-spy.md](../../docs/who-is-spy.md) | 同步卧底平局规则 |
| [tests/test_who_is_spy_runtime.py](../../tests/test_who_is_spy_runtime.py) | 验证连续未放逐、平局公开和奖励 |
| [src/services/_ai/task_context.py](../../src/services/_ai/task_context.py) | 点歌请求去除唤醒词，区分作者、曲名和历史目标 |
| [src/services/ai.py](../../src/services/ai.py) | 调整 AI 思考配置默认值 |
| [src/services/_ai/config_runtime.py](../../src/services/_ai/config_runtime.py) | 读取已有思考选项和自动模式 |
| [src/services/operations.py](../../src/services/operations.py) | 识别思考设置的自动状态，按当前值复核变更 |
| [src/services/_ai/ai_control_actions.py](../../src/services/_ai/ai_control_actions.py) | 调整 AI 控制项 |
| [src/services/_ai/ai_service_actions.py](../../src/services/_ai/ai_service_actions.py) | 调整 AI 服务设置反馈 |
| [src/vendors/nonebot_plugin_sp/question_bank.py](../../src/vendors/nonebot_plugin_sp/question_bank.py) | 海龟汤题库选题、去重与复核 |
| [src/vendors/nonebot_plugin_sp/solo.py](../../src/vendors/nonebot_plugin_sp/solo.py) | 保存近期选题，隔离非关键写入故障 |
| [tests/test_turtle_soup_solo.py](../../tests/test_turtle_soup_solo.py) | 验证题库筛选及主持流程 |
| [src/services/_ai/message_references.py](../../src/services/_ai/message_references.py) | 定位隐含的乐谱等视觉问题，按群、作者和消息回查 |
| [src/services/multincm.py](../../src/services/multincm.py) | 上传走共享暂存目录，收敛用户可见错误 |
| [tests/test_ai_message_references.py](../../tests/test_ai_message_references.py) | 验证原图恢复及错误来源拒绝 |
| [src/support/authorization.py](../../src/support/authorization.py) | 用群数据库防止已消费确认重放 |

## 2026-12-28 连续增量发布与证据台账

本日继续按冻结决定做小批次增量发布。以下结果只代表本地隔离回归、镜像内文件校验、容器启动和 OneBot 连接；没有向真实群发送验收消息，也未完成真实模型、供应商账单、真实音视频或连续七个完整自然日费用模拟。

| 发布 | 主要范围 | 全仓测试 | 镜像 | 线上验证 |
|---|---|---|---|---|
| `recall-migration-20261228-174836` | 工具长尾召回、记忆迁移只读盘点、活动时间解析、表情真实发送回执 | 2,483 passed，46 warnings，223.42 秒 | `sha256:a6da8ea75b649f9858f57f9a67b7c392f9637897746e52a18691ccbf34806bf5`，4/4 文件 | 容器 `running`、`RestartCount=0`、OneBot `346241182` 已连接、运行探针通过、远端源码 `CHANGED 0` |
| `recovery-metering-20261228-182132` | 媒体/Suno/主动接话/授权重启恢复，需求状态检索，记忆与游戏独立计量，视觉输入预留，戳一戳稳定任务号，交付判据，新增边界测试 | 2,538 passed，46 warnings，240.03 秒 | `sha256:e301cf06c9fcc2350ba07288542cf5d70cf22a7e7b3a635b37f11147ecea6426`，18/18 文件 | 同上，另核对无残留连接线程 |
| `task-continuity-20261228-185719` | 群聊/私聊追问与引用续接稳定 `task_id`，分类阶段成本与任务状态重绑，统一交付完成判据 | 2,559 passed，46 warnings，206.62 秒 | `sha256:cbd388d006ebe6f0d6672bfc10eb5de4bd1aef7991d34098e3b527aa42e197ed`，5/5 文件 | 同上 |
| `participation-memory-20261228-192933` | 纯媒体/原生命令/工具/主动交付参与事实与防重，自动表情排除受限语境，临时偏好与可核实记忆来源 | 2,589 passed，46 warnings，306.39 秒 | `sha256:5b1fa061a5f9b35a01c7e3d94b690d5d2d0808d7c1e1dc0f63ed7641c984b13c`，6/6 文件 | 同上 |
| `native-cost-20261228-200122` | 图片生成、Suno、TTS 独立供应商原生单位与未知费用观测，90 天明细/月度归档，提交与恢复去重 | 2,600 passed，46 warnings，223.76 秒 | `sha256:005888852f4c7fa69c2d0eaef29ec66e6790cd06c2d33b164b601ee37e782eda`，4/4 文件 | 同上 |
| `perceptual-dedupe-20261228-210546` | 静态图/动图感知指纹 v2、压缩缩放转格式查重、不同文字与动作保护、历史表情库只读盘点/显式回填工具 | 2,610 passed，46 warnings，550.31 秒 | `sha256:01d8d5ba39ade98d8f5833aac9ea5e71af132e91588f59eed2ca3368f0f430fd`，4/4 文件 | 停机修数后启动新镜像；容器 `running`、`RestartCount=0`、OneBot `346241182` 已连接、运行探针通过、远端源码 `CHANGED 0` |

逐项评级台账见 [acceptance-evidence-ledger-20261228.md](acceptance-evidence-ledger-20261228.md) 和同名 CSV。台账覆盖 110 项决定与 160 个 R 场景，共 270 行；当前为 `隔离验证 259`、`本地实现 6`、`已有基础 5`、`外部实测 0`、`线上复核 0`。每一条隔离验证均关联当前 pytest 中真实存在的测试节点，未把健康检查、镜像哈希或路由桩升级为外部或线上验收。

## 生产历史清理（2026-12-28，用户批准后执行）

- 停机前使用 SQLite backup API 对 `memory.db`、`achievements.db`、三个奖励群库和表情库做了带 SHA-256 清单的一致性备份：`backups/historical-cleanup-20261228-210127/`。原 `xuebao-bot` 已停止，随后应用 `perceptual-dedupe-20261228-210546` 并启动新镜像，未在跨库修数期间运行旧进程。
- 记忆库删除 9 条旧式 `群号:用户` 的 `summary_inputs`（4 个旧 scope）；删除前 `conversation_summaries` 旧式行本就为 0，当前仍为 0，3 条新式摘要保留。修复后正常新消息可继续增加新式摘要输入，因此复查总数高于删除后的静态值不表示旧式记录恢复。
- 聊天成就清理：删除 11 条“误触发且当前仍不达合法门槛”的解锁，三个群库补记 1+5+5（共 11）条负积分流水，合计冲回 55 积分；正奖励原流水保留。另 5 条虽曾提前触发但后来已真实达到门槛，保留解锁与奖励，不改写其历史触发时间。13 个受影响用户的 `chat_count` 按只读回放的可证实合法次数扣除了虚增部分；脚本支持保留修数后新增的合法互动。
- 写入后复核：修数前后 `PRAGMA integrity_check=ok`；目标 11 条解锁为 0；保留 5 条仍存在；负流水计数与 `SUM(delta)=-55` 一致；目标用户 `chat_count` 与执行记录一致。幂等复跑结果：新增摘要删除 0、新增解锁删除 0、新增积分流水 0。
- Q22/B18 只读核对 61 个群库：`reputation_invite_rewards` 与 `invite_reputation` 流水均为 0，治理任期/争议/选举无过期未处理项，没有可证实的补发账号或金额，故未写入猜测性补发。未发现非法 UTF-8 或常见乱码命名图片；`src/vendors/.../batarot/image` 与 `what-eat` 缓存均为合法资源，`data/pictures/骷髅.jpg` 无引用但未获“可按目录扫描安全”的证明，未移动或删除。历史管理员备份、`group_management/0/group_data.db` 与未覆盖旧小库保留。
- 表情库只读盘点：生产唯一 `1034063784/meme_library/library.sqlite3` 当前 0 行，无需回填；新指纹只影响后续入库查重，不删除历史原图。

仍未完成或需要独立处理的事项：

- R119 已实现并通过隔离验证；真实群样本的误合并/漏合并率、未来指纹版本升级以及历史规则校准仍需在真实表情语料上外部复核。
- 图片生成、Suno、API TTS 已接入独立供应商原生单位与未知费用观测。用户已批准当前继续保持未知费用只观测、不按假设单价拦截；待提供可核实供应商单价和账单后再启用金额级校验。
- 仍需真实 QQ 群复测、真实模型语料与抗注入评估、真实视觉/音视频听评、B 站/网易云/Suno/视觉供应商账单核对、连续 7 个自然日费用模拟和正式余额拦截实测。
- 生产旧摘要清理、乱码图片/旧数据迁移、误发成就是否回滚、历史治理账补算等仍保留用户决策边界；本轮只做只读盘点和代码，不改生产历史数据。
- 工作区改动仍未提交、未推送；完整 Dockerfile 重建受 `browser-base` 标签与外部依赖影响，当前继续使用基于上一线上镜像的增量构建。
