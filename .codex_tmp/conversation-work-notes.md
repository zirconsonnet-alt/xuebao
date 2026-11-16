# 当前工作接续（2026-11-16）

## 目标与约束

### 最新新增要求（必须并入总任务，尚未实现）

用户问“还有多久”，已答3～5分钟（当时旧方案只剩上线），随后新增了**画图异步任务**要求并追问真实超时原因。不要再按原3分钟承诺草率上线。

最新用户原话：贴出“🐭+🐱合成好啦…雨后的走廊两次生成超时…两次退款…要不要再试”后说“这是什么bug；现在画画会阻塞。画画触发应该先回复一次，之后不能因为正在会话就阻塞后续提问或者别人的提问，画好了机器人再带结果回来。”又澄清“我是问题在于为什么会超时”。

**已查实根因并已用commentary告诉用户**：线上 `config.image_gen_max_wait=120.0`，poll_interval=2.0，唯一画图模型 `Tongyi-MAI/Z-Image-Turbo`。日志反复 `task_status: RUNNING` 到120秒，被机器人当失败、退分并停止追踪。只读查回一笔被判超时的原任务 `96acda88-39ac-41d0-afc1-595bdb6e86e0`，上游现在已经 `SUCCEED` 并有 `output_images`。不是已确认生成失败，是本地过早放弃且丢了迟到结果。不要声称已核实此 task 就是“雨后的走廊”，它可能是另一次南大门自拍请求；根因证据仍明确。

查询用容器 Python导入 `from src.support.ai import config,get_image_generation_models_to_try,get_upstream_context`，只GET `upstream.base_url+'/tasks/'+id`，headers 加 X-ModelScope-Task-Type:image_generation，绝不打印headers/Key，也不POST收费生成。返回顶层output_images标准结构，现有_extract_image_url支持它。

已浏览官方模型页确认异步API规范：POST /v1/images/generations + X-ModelScope-Async-Mode:true，GET /v1/tasks/id + X-ModelScope-Task-Type:image_generation。来源 https://modelscope.cn/models/Qwen/Qwen-Image-2.1 （web ref turn8search1）；查询结果表明请求路径本身正确。最终如果提外部规范请给Markdown官方链接；只说实测根因可引用本地验证报告。

**必须实现**：生成任务先短确认，释放当前对话/群队列，后台跟踪同一provider task到终态，完成后引用原请求发图，真正失败自动幂等退款；不要120秒还RUNNING就重投另一个任务/宣告失败。聊天继续处理。还应防同一轮相同prompt多个tool_call造成重复生成/重复扣分（目前仅call_id缓存）；若用户明确两张等，应按数量允许，不盲目折叠合法多图。

尚无代码用于新异步画图！`ImageGenerationApiMixin._generate_image_api`仍POST→await_poll(120s)→False；`VisionToolMixin.generate_image_core`仍同步等图再UniMessage.send；`VisionCommandMixin.generate_image_cmd`也等完，还另发成功URL，需一并改异步。只把线程改掉不够，新的ConversationState.lock也会一直等绘图工具，所以必须分离作业生命周期。

可用设计思路（尚未执行，不是用户待确认）：用现有service_state存image_jobs，持久task_id/provider_model/charge_key/user/原消息ID；ToolRegistry仍扣1分，job提交确认后返回success+pending+acknowledged/terminal使工具轮结束；worker调用原实际生成/发送逻辑，失败按保存charge_key退款，成功返回原消息引用。ImageGenerationApi在后台job上下文中120s仍RUNNING继续同一个任务，并保存任务ID供重启恢复，不能重复POST。HTTP/终态失败与排队状态区分。后台上下文不能改共享msg_list或继承已结束ModelRun预算/旧delivery collector；NoneBot原event/bot传输上下文可保留，但结果引用应显式指定原request。可单独ContextVar固定image_result_reply_id。

`ServiceBridge._execute_ai_tool_method`目前只把固定context字段传method，**没有传 _points_charges/_tool_call_id**；若让Vision方法提交job，需要额外可信字段或在ToolRegistry里拦长工具。现有Core `_points_charges[tool.name]=(db,charge_key)`，charge_key真实准确。新worker可拿tool.handler+args+context调用原同步实现，入队时返pending，完成失败自己退款。建议让 GroupReply._build_tool_context 明确 background_images=True，direct前缀命令同一job模块；scheduled图不在群AI锁内但也可接统一jobs。独立单元测试可选择inline handler以验证实际下载/失败退款。

应加：画图worker被暂停时同群后续明确提问能完成；先一次ack、后一次最终图；失败只退一笔；120s仍RUNNING后成功能取回且只POST一次；重启恢复同task_id/提交不确定不重POST；同轮重复prompt不同call_id去重；真正两张各1分；所有结果保留、不被菜单清理撤回。

不要为了验证向真实群发消息或POST收费图片。可以继续只读查询已有task；用mock provider状态做后台测试。当前生产仍image-points旧版本，没有重启新方案。

用户先要求画图 1 积分、失败退分、工具错误由模型解释，不发原始红叉；随后要求菜单、点歌、设置中间步骤按机器人权限撤回，保留最终结果。该批**已部署且健康**。

之后用户贴出完整总方案，明确“先把方案做了，做完后一并重启”，最新“继续”。**现在必须继续把全部方案实施、验证、统一上线，不能只交方案，不能中途再重启**。唯一未定的默认参与方式已用异步提问确认：**自然**（受限连续接话和引用插话都开启）。详细确认行为和阈值见 `docs/conversation-implementation.md` 和对话里的总方案。

始终中文。最小必要改动，不能新增 `from __future__ import annotations`。不能主动分配子代理（未使用）。不要向真实 QQ 群试发、试撤回或执行收费画图测试。可以隔离验证、真实 DeepSeek 请求、最终统一发布。进度说明保持简短且不超过约 60 秒无更新。

## 线上与发布

- SSH：`ssh -i "$env:USERPROFILE\.ssh\learningpyramid_selfhost_ed25519" -o BatchMode=yes -o ConnectTimeout=12 -o StrictHostKeyChecking=yes root@plm.xuebao.chat ...`
- `/home/bylou/xuebao`，bot 容器 `xuebao-bot`，ops `xuebao-ops-panel`，协议端 `napcat`。网络 `xuebao_default`。Bot QQ 346241182，主群 1034063784，用户 3408543754。
- 最新已部署镜像 `xuebao-bot:image-points-20261116053053`，ID `sha256:d7f4967dec77871ec1fc0d8f7ab7b83f56c1078da3e2c79bef89be17b7b0d65c`。服务已恢复 ready:true，OneBot 连接正常。
- 这次重启发生在收到“别急着重启”新消息之前，已经如实向用户说明。后续尚未部署/重启。
- 已部署上一批的工具在 `.codex_tmp/image-points-release/`：`prepare.py` 下载线上源码、拼接本轮最小补丁、打 source.tar.gz；`remote_release.py` 提供 build / preflight / deploy / health；远程对应 `/tmp/xuebao-image-points-release.py` 和元数据 `/tmp/xuebao-image-points-metadata.json`。**新方案需要另建发布目录/前缀和预检脚本，不要直接旧脚本覆盖。**
- Host Python3.10 没有 tomllib，容器 Python3.12 有。Docker 派生镜像用已打 tag 的基镜像，不能直接 FROM sha256:...，否则 registry403。
- 库有大量用户未提交治理改动。**尤其 `src/support/core.py` / `db.py` / `group.py` / `src/app.py`，必须从线上版本只补本轮指定方法/注册/片段，不能全量拷本地。** 上一批 prepare.py 展示 AST 替换单个方法/类方法的方法。app.py 本地已有其他治理改动，必须下载当前线上 app.py 做精确补丁。
- `config` 挂只读给预检，`data`/`cache` 用 tmpfs；复制生产容器 Env 但绝不能打印密钥。预检不挂生产数据。生产更新只 bot，不动 NapCat 和 ops，不覆盖有效 DeepSeek Key。

## 已实现但未部署的新方案源码

- `src/services/feature_catalog.py`：唯一用户功能目录，30 个功能覆盖原27服务，六类；常用点歌/表情合成/塔罗。Vision 分识图/画图，AI 分聊天/语音朗读，音乐分点歌/下载。目录用于显示和实际准入。状态区分开关/依赖/已知故障，未知不冒充正常。功能开关使用现有 `service_state_entries`；开启一项不会顺便开启同服务其他项；最后一项关闭同步 parent.enabled；操作尊重机器人所需群权限。`register_menu_tool()` 注册 `show_feature_menu`（第63工具），工具关闭也可用。`is_menu_question` 本地常见问法匹配。
- `feature_navigation.py`：默认文字（原设置仍可图片）、常用三项+更多功能→六类→功能→操作，共用原发送/选择/权限校验、分页、参数输入。最后刚补了真实点歌特例：音乐功能无 service_command（实际确实只有下载命令）时收关键词，再调用 vendored SongSearcher + handle_song_or_list，避免只能看说明。**这个最后补的点歌流程还需要专项隔离测试**。
- `menu_navigation.py`：保留 format/build/send/wait 等共用 UI；`_navigate` 委托新功能导航；`open_service_navigation(...detach=True)` 创建会话任务，等待首张菜单成功即返回，不让模型等120秒。取消旧同用户会话、最终清理仍有保障。旧 SERVICE_CATEGORIES/get_categories 已移除，避免两份目录。
- `settings_feature_navigation.py`：首页只有参与方式/功能管理/更多设置。功能管理六类→单一功能开关，不展示内部服务名和子开关。更多：人格/语音/限频/菜单显示/其他配置/用量记录。用现有输入校验，选项操作每次检查管理员；设置结束保留一条结果摘要。缺依赖可返回。人格调整拿群对话锁。
- `settings_navigation.py`：保留 `_edit_option` 校验帮助；navigate 委托新设置导航。
- `src/services/_ai/conversation_state.py`：现有 SQLite service_state 持久化近期40条消息（ID/序号/时间/发言者/引用/@/媒体）、最近12个带来源任务、1024个去重ID、自由插话计数；不恢复窗口/队列。90s 或20有效消息任一到限关窗，额外请求4次。连续8s同人碎片合并计数。窗口外30min且30条，每天最多12次，reserve先扣机会并清累计，沉默/错误都不积攒。上海日期。snapshot/fragments 用单调本地 order 防同一时间戳串入后续请求。任务数据递归截短输入，不截输出。
- `conversation_runtime.py`：AI 消息入口、每群队列和固定上下文；普通消息只写本地记录，@/名字/引用雪豹开窗口；自然模式本地关系判断后才考虑窗口接话，0.6s合并碎片。窗口模糊候选和自由插话**一次**纯 JSON DeepSeek判断+回复，不携带工具表，候选最多8条/每条240字；不回应或失败就沉默。窗口里明确工具请求可以正常工具链，但每个模型请求都扣4次额度，工具输出也加原生引用。自由插话完全不执行工具。普通群消息/机器人回复不延长 window.until。无定时巡查。
- `model_requests.py`：ContextVar ModelRun + asyncio.to_thread 统一模型请求，不阻塞收集新群消息；每次真实请求记预算、usage 的 prompt/completion tokens、错误和缺用量标记，按群/机器人/上海日期/normal/window/interject存。短回复规则 60/150字，明确详细请求放开；max_tokens正常512/详细4096；不截输出。ModelBudgetExceeded 不再继续请求。
- `group_reply.py`：使用控制器给的有限上下文快照建立本轮 msg_list；当前消息含 ID/引用；工具 context 带 event 和共享 `_task_tool_results` 列表。返回文本、发送 receipt、工具结果、交付状态，给任务日志；工具图已送达不补文本。引用场景只能 send_quoted_text。Zhihu路径也补返回交付元数据。
- `dialog_runtime.py`：send_text/send/send_audio 返回 receipt；send_quoted_text 先 NapCat get_msg 校验 ID/群/非机器人发送者，再 send_group_msg(MessageSegment.reply + text)，失败不降级；quote_target_available 支持工具前检查。clear_conversation 也清有限持久近期记录/任务。voice分支补返回。
- `group_state.py`：正在处理模型轮次时外部出站消息不改写 msg_list（仍记已送ID）。
- `ai_service_handlers.py`：handle_ai_message 委托 controller，priority30/blockFalse，在命令/自动表情处理之后。本来的随机/关键词自主发言方法已移除。群 poke 改同一个菜单工具。**已去掉 poke 的 service_notice 装饰，app 有独立群 poke 入口，所以 AI 服务关闭仍能看菜单。**
- `ai.py`：默认 participation_mode=natural（用户已确认）；去随机/关键词设置，回复设置名改“语音回复/语音背景音乐”，BGM 不是 AI 音乐权限。
- `api_runtime.py` / `tool_runtime.py` / `tool_backends.py`：所有 create 改统一 create_completion。请求加短回复 policy；工具关闭仍提供菜单工具。群传入 tools_enable 不再被 assistant旧属性二次挡住（刚修改）。流式分支也允许 menu-only。
- `src/support/tool_delivery.py`：ContextVar capture_delivery / record_delivery 记录真的出站结果；quoted_message/quote_unimessage 将窗口工具结果加真实 QQ 引用。
- `src/support/group.py`：Gateway发送前用 quoted_message，发送成功记录_delivery；上批已回传message_id/修正delete_msg关键字参数/run_flow步骤撤回。
- `core.py`：ToolRegistry实际调用按目录/本群 tools_enable 准入，菜单例外；capture真实工具交付，加 delivered/delivery；写 feature health。上一批1积分/幂等退款必须保留。
- `tool_execution.py`：结果带 delivered/terminal，回传 _task_tool_results；只有交付全部完成（或菜单terminal）才 delivery_complete。
- `tool_backends.py`：internal/langgraph都在 delivery_complete 后立即结束不额外调用模型、不重复发说明；失败模型解释上批继续保留。
- `tarot.py` / `emojimix.py` / `_vision/tools.py` / `multincm.py`：实际成功发送标 delivered；支持窗口工具QQ引用、交付ID。Emoji原来“不支持组合也返回成功”一起修成失败交给模型说明（直命令仍有简短失败提示）。音乐卡失败仅发一次替代链接，模型不再重复。
- `registry.py`：命令/消息执行前统一目录开关检查；旧服务菜单命令改同一导航；设置操作不被使用功能开关二次挡住。
- `base.py`：旧开启/关闭服务同步目录开关；刚修改 is_feature_enabled 在已有目录bool时跟随目录，不让旧子开关再挡实际能力。
- `app.py`：注册第63个menu工具；功能菜单/机器人设置新主命令，保留菜单/服务/设置/群服务别名；常见自然功能询问 priority1 直接工具，不需要@/模型；独立群poke统一工具；handle_menu/settings分离任务首屏即返回。

## 验证与待处理

### 接续补充（比下文旧条目更新）

- 已建 `.codex_tmp/conversation-release/prepare.py`，31源文件最小发布包，core/app/group按保护策略只补方法/块，API精确字符串补丁，Dialog保留原CRLF避免整文件噪声。成功构建未上线候选 `conversation-20261116135715`；远程脚本 `/tmp/xuebao-conversation-release.py`，metadata `/tmp/xuebao-conversation-metadata.json`。`remote_release.py` 由上批替换前缀，支持build/preflight/deploy/health。**别部署，最新用户加了异步画图，要全做完后统一。**
- `.codex_tmp/conversation-release/preflight.py` 已通过真实服务器隔离预检：63 schema、两后端真实DeepSeek失败说明/退款、成功扣1、真实Gateway消息ID/撤回接口、三角色真实app菜单清理、设置最终结果保留、真实普通短回复18字且usage记账、一次纯JSON自由插话实测输入318tokens且FakeBot捕获QQ原生reply、有限状态重启恢复、关闭其他工具时真实模型仍调用menu（1次请求、首屏后无重复回复）。总真实LLM预检4个强制/失败说明 +普通1/插话1/菜单1。未发真实QQ消息或绘图收费API。
- 预检第一次失败只是fixture把free.messages设29，而前一条同用户的8秒碎片不加有效计数；改为已有30条，第二次全通过。没有产品“自由插话无法触发”的故障。
- 全组最新XML `.codex_tmp/conversation-release/tests.xml` 通过（点数192左右，用XML读准）。已把注册桥接矩阵DummyManager补齐新目录接口，4个矩阵测试再跑全通过。
- 后来新增“模型等待中窗口到期/被重新召唤/自由插话被明确召唤打断则不发旧候选回复”，以及 active窗口多参与者在新召唤后保留。3个race测试正在Session90983（需poll）；这些改变**不在上述候选镜像里**，最终要再prepare/build/preflight。
- Menu导航捕获NoneBot FinishedException当正常结束，避免真实点歌完成后日志假报错。真实点歌入口专项模拟已通过：选菜单→关键词→载入vendor→选择管道→最终卡片保留。还没有改变vendor搜索结果固定图片模式，不是阻塞上线必要项。
- 当前运行/待取输出：Session90983为窗口队列25项测试。其他Sessions21998/48976/84724/90354/40431/30157/53986均已完成不要重poll。

- 精确整组回归是 **189 项通过**，XML 已读 tests=189/failures=0。之后又补了实时权限和上下文锁两项测试，小组 **44 项通过**（Session53986已结束 exit0）。最新管理员配置权限改动和点歌特例还要重新回归。
- 已完成下文第8条：`ToolRegistry.check_permission` 有实际 bot 时先 no_cache=True 重新查询角色，不信旧context.member_role；补“旧admin、当前member不能操作”测试通过。
- 已完成第9条：Dialog `switch_character`/`clear_conversation` 委托 `_with_conversation_lock`，其他轮次拿群锁；同一 ModelRun 的工具通过 `run.active` + `run.state is state` 重入（兼容 LangGraph 子任务，不用 current_task）。model_run 设置 active 并在finally关闭，分离菜单任务继承旧run后不会误当活动轮次。补外部reset等待和本轮持锁可重入测试通过。
- 刚为旧全群配置命令补 require_admin：`ai_control_actions.py` 的7个toggle/set，`ai_service_actions.py` 的切换人格/重置对话，`ai_character_actions.py` 的添加/删除角色。这些文件也要进新发布列表。旧“聊天模式”现在是参与方式的别名（quiet/natural），避免改一个已经无效的group_mode字段。
- `SETTINGS_ACTIONS` 补了实际方法 delete_character，避免管理员在使用菜单看到设置操作。
- `BaseService.is_feature_enabled` 有目录 bool 时优先跟随目录+enabled，不再被旧子开关挡住。普通 API / 工具循环已移除 assistant旧tools_enable 的二次阻断，使用请求里有效 tools_enable；要测试关工具仍能menu、开功能不必再配旧助手额外开关。
- 尚未做 vendored音乐搜索列表的文字模式，这只是可选一致性，不要扩展成无限任务。真实音乐导航刚补了收关键词→SongSearcher→handle_song_or_list，必须加专项模拟和线上隔离验证。
- 当前无运行exec工具 session。勿反复poll已完成会话。
- 下一步最重要：补音乐特例测试、跑189+2与注册桥接矩阵，然后建立新 conversation-release 最小补丁包和隔离预检，全部通过后才最终统一部署/restart。不要停在“功能已写但未上线”的最终回复。
- 新发布 prepare 应以当前线上 image-points 版本为基线：core只替换 ToolRegistry.execute_tool/check_permission；group只替换 NoneBotGroupGateway.send_msg（其他上批方法未变）；app精确替换handle_menu/handle_settings、插入register_menu_tool、feature_question/group_menu_poke注册区块并改两处on_command别名，不能全量copy本地治理改动。API_runtime原线上有混合CRLF，尽量字符串局部改4处create/菜单/policy/budget分支，避免整文件换行噪声。其余本轮源相对线上diff审查只应是本轮。

1. 最新整组回归 **全通过**（XML `.codex_tmp/conversation-tests.xml` 可读精确数量，屏幕189点左右）：
`test_image_points_refund.py test_ai_tool_feedback_runtime.py test_ai_tool_history_runtime.py test_points_guard.py test_points_ledger.py test_interaction_cleanup.py test_service_tree_navigation.py test_settings_tree_navigation.py test_poke_service_navigation.py test_scheduled_music_context_runtime.py test_ai_deepseek_only_runtime.py test_deepseek_tool_names_runtime.py test_ai_model_chain_runtime.py test_feature_catalog_runtime.py test_conversation_windows.py test_conversation_queue_runtime.py`
通过后又刚补了真实点歌菜单特例、移除旧分类、BaseService目录bool优先、tools_enable不再读取旧assistant值。这些要再跑相应测试。
2. 新测试 `test_conversation_windows.py` 16例：静默7天0判断、双门槛、去重/碎片、日上限、窗口双截止、关系判断、重启恢复、快照不混后续、实际4模型请求额度、原生引用失败无裸发。
3. `test_conversation_queue_runtime.py` 5例：并发明确请求串行/快照、连续接话一次纯模型+引用、安静模式、自由插话异常消耗机会且不发错误、重复事件不重开窗口。
4. `test_feature_catalog_runtime.py` 12例：一个开关不误开兄弟功能、命令和AI工具关闭前先拦截不扣钱、本地菜单问法、聊天/工具关时菜单立即首屏返回。`test_ai_tool_feedback_runtime.py` 加2后端成功交付不再请求模型。
5. 老菜单/设置/poke/撤回测试已按新四项使用首页、三项设置首页更新；保留原分页、校验、权限、模式持久化、清理结果保护验证。
6. 最新 tests Session44188 已结束成功，不需要继续poll。无其他运行工具session。
7. 需要补/检查：真实点歌“功能菜单选点歌→关键词→搜索列表→序号→卡片”的隔离流程。搜索列表 vendored仍固定图片，用户默认文字可考虑跟随菜单显示（我刚读数据结构：`resp.transform_to_list_cards()` 返回 ListPageCard(title,extras,small_extras)，索引用 `calc_min_index(resp.father.current_page)`；若改，AST音乐测试 globals 要注入新的渲染帮助）。这不是必须新增，避免扩展。
8. 需要审查：`check_permission`目前优先 context.member_role，模型等待期间权限被撤销可能陈旧。总方案要权限实时，可在有bot时重新get_group_member_info；无bot的测试别误发网络，补角色降级拦截测试。
9. 需要审查：旧人格/重置命令可能在AI处理中改 msg_list（新设置的人格有锁）。可让 ConversationState记 owner_task，Dialog switch/clear 在非owner时拿群锁，避免控制器持锁内重入死锁；同一tool调用清历史也要正常。尚未做，不要声称已验证。
10. `tools_enable=False`、menu-only 在两后端需专项测试；function menu模型灵活问法真实DeepSeek测试需补。真实上游只有官方DeepSeek，不改变其他配置。
11. 检查所有新增/涉及源语法、相关旧回归、4个注册/桥接矩阵测试（完整 test_service_decorator_runtime_matrix最后“所有入口直接调用”很慢会跑业务等待，上轮中止过；选 `-k 'not service_entrypoints'` 即4个通过，上批已经把期待工具名改meta.tool_name）。不要宣称整仓全绿。
12. 做服务器隔离预检：真实63 schema，正常简短回复，真实自由插话JSON/沉默（不向群发），两种工具后端交付终止/失败退款（mock业务），真实app菜单与设置入口、管理员三种权限撤回（mock QQ），同群队列、新状态重启恢复。通过后才统一发布/restart一次，再健康ready和QQ连接/hash验证。
13. 需要更新 docs/conversation-implementation.md 勾选与验证报告，最终答复精简讲行为、测试、是否上线、平台撤回限制；不假称已给历史失败补退款，不需要再找用户确认已批准事项。


## 2026-11-16 14:57 最终发布完成（优先于上文旧待办）

已部署 conversation-20261116145354，镜像sha256:98d73f31ea21b3fc2ee7fca04588cad89b3d0af1664953307d0b2dfd700ac09a。健康ready:true，QQ OneBot14:56:30重连，38源文件哈希一致。此次仅一次最终recreate bot，NapCat/ops未动，生产Key/账本未覆盖。回滚备份/home/bylou/xuebao/backups/conversation-20261116145354。

总方案+后台画图+游戏菜单全部完成。本地243主回归通过、独立矩阵4通过、末次追加72测试通过（有重叠不相加）；真实DeepSeek服务器隔离预检、实际绘图ServiceBridge和三个实际游戏类的文字/专属图渲染预检通过。未真实QQ群试发/撤回，未POST收费画图。

用户最终背景规则：缺专属背景不发图片，只发文字；只有找到专属原图并在图片模式时才发带该原图的图片。不以通用图替代。三个专属sp.jpg/werewolf.jpg/24.jpg在本地/线上/所查备份未找到，通用background.jpg/png仍在；不表示证实专属图彻底消失。不再需要继续搜索其他磁盘（用户说算了）。本地搜索session67823已Ctrl-C结束。

注意另一个用户聊天01a1e30f-1cd5-76f1-97e3-f94bd9591758正在实现旧消息/图片引用增强，编辑conversation_state/runtime、dialog_runtime、group_reply并新增message_references.py。未经用户授权不能发消息到该聊天。我们保留工作区变更，prepare.py在相交文件锁定validated_snapshot本轮已验收版本，运行中不含新message_references增强。不要误把该聊天本地修改当本次已上线，也不要覆写它们。独立聊天后续发布应基于当前线上版本补丁。

公开验证与每文件变更说明：docs/conversation-verification-20261116.md；实施记录docs/conversation-implementation.md已勾选完成。
