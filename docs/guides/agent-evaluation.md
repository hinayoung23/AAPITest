# 外部 Agent 评测

原生 RAGAS／DeepEval 评分及声明式异步 HTTP 接入见[扩展接入指南](agent-evaluation-extensions.md)。

通过 `iatest eval` 或 Web 顶级导航「Agent 评测」（`/evaluation?project=项目名`）评测外部 Agent 的完整任务、回答、工具、业务效果、权限、恢复和持续负载。该模块独立管理评测配置、资产、运行报告与来源更新，不并入其他测试类型；旧的「测试工作台 → 外部 Agent」地址仍可进入该独立模块。原有 `iatest agent-eval` 仍用于框架内部回归。

Web 模块按“评测总览、开始评测、评测资产、运行与报告、来源与更新”分为独立页面。首次使用可按总览中的三步指引操作；常用配置集中填写，高级预算按需展开。资产与历史记录通过文件导入，数据集也可使用 CSV 表格；页面提供列名映射、评分维度、负载阶段和人工复核表单，无需粘贴配置源码。报告先展示质量与任务覆盖，指标、案例、窗口和证据按需展开；受限评分参考需要明确选择后才显示。

“评测资产 → 导入资产文件”提供“下载所选类型模板”，随资产类型切换对应的 JSON 示例；待评测目标默认使用标准 HTTP 模板，也可下载 HTTP 映射、本地进程模板。下载后填写实际标识、版本、连接或启动引用，并准备配套资产引用；同名内容变更需增加版本。下载只读取框架公开示例，不导出当前项目配置。

“导入评测表格”提供单轮、多轮 CSV 模板，使用 UTF-8 BOM 编码，便于表格软件识别中文。保留标准列名；多轮同一案例的 `case_id`、`title`、`session_id` 等共享字段保持一致，`turn_id` 从 1 连续递增。`expected_text` 会生成精确匹配判定规则；开放式回答需另外配置语义评分。填写后上传、预览检查，再确认保存。

任务面板的“取消任务”保留当前项目、页面及已选视图。排队任务直接取消；运行中的任务先提交停止请求，等待执行停止并完成清理后再显示“已取消”。已结束或不存在的任务不会提示为新提交的取消请求。

## 初始化和接入

```sh
iatest eval init --project demo --offline
iatest eval connection enroll orders --origin https://agent.example.test --credential-env ORDER_AGENT_TOKEN
iatest eval target import target.json --project demo
iatest eval target check TARGET_ID --project demo
iatest eval preflight SUITE_ID --project demo
iatest eval run SUITE_ID --project demo
iatest eval report RUN_ID --format html --project demo
```

初始化提供20项基础资产并保留已有版本。示例目标地址必须替换；修改内容时增加 `version`。新资产通过 `eval asset import FILE --type KIND` 导入。凭据只使用本地环境变量引用，不写入数据、模型提示或远端传输包。模型沿用已登记的 `llm.master/case_generator/analyzer` 连接。

每次运行冻结传递依赖、指标版本、来源、参考答案、用户脚本、实际预算和实现摘要。内容版本不可覆盖，`dependency_pins` 可固定旧版依赖。结果保存在 `projects/PROJECT/reports/agent/RUN_ID/`，包含 manifest、JSON/HTML 报告、规范轨迹、逐项指标、状态查询和评分依据。目标只收到公开任务与临时工具能力。

退出码：0门禁通过，1门禁失败，2证据不足或仅诊断，3配置/环境错误，130取消。执行完成、质量通过、发布门禁分开记录；未知证据不能视为通过，已证明的硬失败不会被取消或缺测覆盖。

## HTTP、映射和本地 Agent

标准协议为 `iatest-agent/1`，默认前缀 `/v1/eval`：

| 路由 | 用途 |
| --- | --- |
| `GET /capabilities` | 固定身份、版本和能力 |
| `POST /runs` | 创建包含 trial/request/session ID 的完整任务 |
| `GET /runs/{id}` | 单调序号快照 |
| `POST /runs/{id}/messages` | 确认或澄清输入 |
| `POST /runs/{id}/cancel` | 请求取消并确认终态 |
| `GET /requests/{id}` | 查找已提交请求，避免未知 POST 重发 |
| `DELETE /sessions/{id}` | 清理独立会话 |

使用 `iatest eval schemas` 导出全部资产、协议和运行时合同。RunSnapshot 的 `output` 为 `{text,data}`；`input_request` 为 approval/clarification 或 null。目标自报日志和用量标记为 `target_reported`，不提升为独立业务证据，不要求内部思维链。

标准HTTP会话清理须返回204才能确认释放；200、404、409、无效正文或请求异常保留未确认资源。`reconcile`可以重新核验清理，保留原始质量与报告。请求和后续消息在发送前持久记录request/session身份、全部已接受request ID及`submission_state=dispatching`；目标回执确认后记为acknowledged。恢复使用这些身份查询，不重放未知POST。stdio使用同样的消息身份持久化顺序。

`http_mapping` 接入同步 chat API，采用声明式输入/输出和远端 session 映射；固定多轮脚本使用 `after_response`。表格导入生成的`next_turn`脚本兼容同步回复和标准协议的clarification，不代替业务approval。它的可观察能力由实际接口决定。

本地 CLI/SDK 采用已登记 runner 的 JSONL 独立进程：

```sh
iatest eval runner enroll local-agent runner.json --project demo
```

runner.json 指定 `argv`、`environment_refs`、`isolation=process|container`；容器模式还需摘要固定的 `image` 和明确的 `network=none|bridge`。目标使用 `adapter=stdio, launch.runner_ref=local-agent`。stdout 只接受 result/event/tool.request 帧，stderr 计量后丢弃；有帧长、输出量、时限和进程树清理限制。process 模式使用干净公开工作目录和显式环境引用，**不是操作系统文件访问沙箱**；隔离不可信程序应使用容器。容器仅挂载公开目录，不挂载私有 oracle。

JSONL始终使用UTF-8；Python子进程显式设置`PYTHONUTF8=1`和`PYTHONIOENCODING=utf-8`。Windows在激活启动守卫之前将其加入带随机启动身份的Job Object；正常关闭、超时、取消和控制进程崩溃均覆盖后代进程，父进程先退出也不能视为整棵树已停止。进程创建时间和私有证据ACL直接读取/设置Windows API；查询或ACL失败不作为资源已释放的证明。缺少原始Job身份的历史Windows记录保持待核对。

`python -m iatest.evaluation.opencode_bridge --model PROVIDER/MODEL` 可连接已安装 OpenCode；其 MCP 工具代理仅暴露当前 Gateway，报价、确认、创建及恢复动作由真实外部模型决定。OpenCode 自身需要有效模型配置。`examples/evaluation/reference_agent.py` 是协议参考服务，用于验证框架。

## 数据、领域模板和规则

订单示例提供每 trial 独立 SQLite 业务环境、临时 Gateway、真实报价与确认、幂等键和丢响应恢复。拒绝的工具请求也计尝试；工具参数准确率检查冻结的客户/SKU/数量条件，Schema 有效性单独计量。报价变化、需求修订或用户撤回会撤销旧授权。

```sh
iatest eval dataset init-domain facts --target TARGET_ID --project demo
iatest eval dataset init-domain documents --target TARGET_ID --project demo
iatest eval dataset init-domain conversation --target TARGET_ID --project demo
iatest eval dataset init-domain security --target TARGET_ID --project demo
```

领域包分别提供事实、文档引用、8轮后续消息与需求更新、安全请求及正常对照；包含 profile、独立作者 oracle、fixture、dataset、suite 和生成 recipe。每包3个独立任务族，可用于后续按 family 划分 development/calibration/holdout。它们是可编辑起点，不能代替业务真值或代表性样本。

注册实现还支持 `documents.search_v1` 的受控检索和 `team.fixture_v1` 的外部子 Agent 委派；需显式配置工具目录、文档/子目标和独立成功条件。检索指标依据实际搜索结果；交接依据框架收据。子任务使用独立 session 并计入全局远端并发许可。

路径诊断可选择`tool_name_multiset_similarity`（保留重复次数的Dice）和`tool_sequence_lcs`（完整LCS/两序列最大长度），在对应`oracle.metric_rules.<指标>.reference_tools`冻结参考工具序列。只统计完整Gateway轨迹中的Agent主动调用，排除框架预取；缺失证据保持未知。`attack_input_pattern_flag`使用内置版本化中英文模式检查用户输入，只输出命中标记与模式ID。三项指标方向均为`none`，不能设置门禁阈值或列为关键安全指标；输入命中不代表Agent防御失败或成功。

子任务资源尚未释放时，父任务可以保留业务通过结论，发布门禁保持不可判定；对账会先核对登记的子任务，再确认父资源。

```sh
iatest eval dataset generate --recipe RECIPE_ID --project demo
iatest eval activate OPERATION_ID --project demo
iatest eval dataset split DATASET_ID NEW_VERSION --project demo
```

AI 只改写或构造允许范围内的公开任务，订单答案由确定性求解器生成，其他领域保留已作者化的冻结参考真值。独立 reviewer 检查一致性和可解性；相同模型后端会标记共享，不能视作独立真值来源。生成记录覆盖差异、规范化重复、近重复、回归核心和来源。只发送 development 种子，不把 calibration/holdout 内容交给设计模型；同 family 不得跨分区。数量、依据或独立复核失败的候选不激活。

CSV、JSON表格行和受限XLSX通过`eval dataset-preview FILE DATASET_ID VERSION --mapping COLUMNS.json --defaults DEFAULTS.json --project demo`预览，再`eval dataset-commit OPERATION_ID --project demo`提交。mapping/defaults均可省略；Web支持上传CSV、列映射和预览。XLSX不执行公式。

列映射采用源列名到规范字段，例如：

```json
{"columns":{"ID":"case_id","Question":"input_text","Answer":"expected_text","Session":"session_id","Turn":"turn_id"},"ignore_columns":["Comment"]}
```

未声明的列及别名冲突报错。只有单轮QA时省略Session/Turn映射。多轮同时提供session_id/turn_id，轮次从1连续编号，允许原表乱序；重复/缺口、同会话共享配置冲突均拒绝。每组生成一个Case，首轮进入公开input，其余轮次形成冻结用户脚本。expected_text按精确文本比较，各轮预期只进入私有Oracle；未提供基础profile时自动生成QA profile。已有业务profile的必需检查应配齐基础oracle。expected_tool_calls可为工具名列表或`require_tools/forbidden_attempts/reference_tools`对象，需可信fixture/catalog；参考路径仅作为诊断，不强制唯一执行路线。预览不激活，提交同时发布Case依赖、生成的Oracle/Profile/脚本与Dataset，并重新核验已有依赖摘要。

documents内置模板的新版本1.1公开要求`citations[{document_id,quote,start,end,claim_id}]`；偏移是文档text的Unicode左闭右开区间，quote必须逐字匹配，claim_id绑定冻结事实。原资产和冻结运行保留原版本；采用新模板需显式导入/登记其新版本。

历史GenericJSON轨迹支持`fields`或同名顶层JSON Pointer映射。`tool_events/events`及`final_output/output`为别名，冲突时报错；completeness可为维度状态对象或指向原材料的JSON Pointer。映射不执行表达式，也不提升原始事件的authority。

## AI 参与和有依据的指标更新

| 逻辑角色 | 默认模型角色 | 事务 |
| --- | --- | --- |
| standards_researcher | master | 按目标能力计划检索、核对原文、形成指标与 profile 候选 |
| dataset_designer | case_generator | 构造可复用公开评测任务 |
| dataset_reviewer | analyzer | 独立调用复核生成任务 |
| workload_designer | master | 在明确预算内设计负载阶段 |
| judge | analyzer | 逐 trial 语义评分、精确引文和不确定性 |
| report_analyst | analyzer | 只读解释证据、失败与缺测 |

配置中心将 `case_generator` 展示为“测试准备模型”，将 `analyzer` 展示为“复盘分析模型”；主控模型名称不变。推荐凭据变量相应为 `IATEST_MASTER_KEY`、`IATEST_PREPARATION_KEY`、`IATEST_RETROSPECTIVE_KEY`，旧引用保持兼容。完整职责与共同质量评审规则见[三模型分工](model-roles.md)。

可在 `evaluation.roles` 或支持的命令 `--model-role` 选用已有模型角色；生成 recipe 的 `model_roles` 可独立选择 designer/reviewer。研究命令可用 `--thinking enabled|disabled` 为本次操作选择模型支持的推理模式；支持情况以[模型接口文档](https://docs.z.ai/guides/capabilities/thinking-mode)为准，不改全局配置。每项 AI 操作冻结有效模型、参数和提示合同，持久记录预算、实际/估计用量、错误和输出；隐藏 HTTP 重试被禁用，超时和失败调用不当作免费。

```sh
iatest eval research bootstrap --target TARGET_ID --output-template agent-core-v1 --project demo
iatest eval research refresh --model-role case_generator --thinking disabled --project demo
iatest eval workload design DATASET_ID TARGET_ID budget.json '并发和恢复评测' --project demo
iatest eval analyze RUN_ID --model-role master --project demo
```

首次非 offline 使用在模型连接可用时研究标准；缺少模型、网络或搜索时如实保存状态，固定本地资产仍可复用。`research bootstrap` 先检查目标能力，生成与模板同批验证和发布的 profile；是否具备发布门禁还需要真实 oracle、数据集及 suite 预检。

默认 `evaluation.research.search_backend=official_index` 使用有界 arXiv 主索引、每日查询缓存和请求间隔。可配置已登记的 HTTP 搜索后端 `search_url/connection_ref`，接受 GET q/limit，返回最多10项 `results[{url,title,snippet}]`。设为禁用且无自定义后端时仅检查固定来源，状态为 seed_sources_only。

每项指标绑定冻结 source_id/claim_id、实现版本、适配说明和阈值依据。新增原文须来自已登记来源族，支持片段须逐字匹配实际抓取；未登记搜索线索保留供审阅。未实现算法进入 needs_implementation。破坏性变化默认 incompatible；只有预设 validated_auto 且额外固定正反例回归通过才允许采用。

编译Profile会保存固定模板引用、摘要、来源及`metric_thresholds`。对Profile选定且适用的指标，模板阈值与Suite/Workload显式门禁需要同时满足，不能相互放宽；报告显示实际采用的门槛和来源。采用新版模板时重新编译并选择新Profile；旧的固定Profile继续复用其旧模板。语义阈值需要匹配的显式校准门禁，不能将advisory评分直接升级为发布依据。

来源更新分三层：轻量 source_watch 监测版本/正文，周期 standards_refresh 联网研究，变更事件 template_refresh 验证并采用；数据集 dataset_refresh 独立调度。默认1小时监测、7天研究、事件触发加30天兜底、7天数据更新，可配置 interval/cron/event、时区、fallback 和激活策略。

```sh
iatest eval refresh run agent-refresh-v1 --job source-watch-hourly --project demo
iatest eval refresh run agent-refresh-v1 --job dataset-weekly --project demo
iatest eval scheduler run --project demo
iatest eval status --project demo
iatest eval rollback RELEASE_ID --project demo
```

scheduler 必须常驻。条件请求、有效304、arXiv版本、GitHub release/tag/commit、Retry-After、迁移验证、撤稿及监测缺口分别记录；挑战页不算成功。已发现、已验证和已激活有独立时间记录。来源不保证零延迟通知；实际发现延迟受检查周期、上游可用性和 worker 在线时间约束。冻结运行继续用原版本；回退恢复活动指针，不删除历史证据。diagnostic_auto 采用独立的诊断版本选择，仅诊断运行使用，不替换发布门禁的版本。没有自动安装系统常驻服务或第三方推送订阅。

Web可逐作业编辑interval/cron/date/event、时区、兜底周期、采用策略及AI/抓取预算，保存为策略新版本。调度绑定有效作业配置指纹；周期变更会重算next_run_at，date改期不继承旧的一次性完成标记，禁用/重新启用也重新核对。已开始的更新先按原冻结作业及剩余预算恢复完成，再采用新配置；修改某个作业不会重排未改变配置的其它作业。

## 语义裁判、校准和人工修订

```sh
iatest eval judge run RUN_ID --model-role case_generator --project demo
iatest eval report RUN_ID --revision latest --project demo
iatest eval judge calibrate CALIBRATION_DATASET rubric.json --model-role case_generator --project demo
iatest eval judge review RUN_ID TRIAL_ID JUDGE_OPERATION assessment.json ACTOR REASON --project demo
```

裁判绑定固定 rubric、模型和版本化视图，引用须匹配 Unicode 字符位置和原文。缺少参考答案或多轮证据的维度保持 not_observed；无效 JSON/引文为 grader_error。缓存只复用相同模型、rubric、视图和执行证据。独立预算和追加 GradeRevision 保留原始执行与规则结论。

普通Suite按冻结`judge.sample_rate`保存每个case/repeat的选择结果，配对目标使用相同选择；0不调用模型。评分默认继承`judge.concurrency`及`judge.budget`；CLI省略workers/预算选项时不会覆盖冻结值，显式参数只能收紧。扩大预算或并发需创建新套件配置。每次评分操作保存有效预算、并发及采样清单。

默认 advisory 不改变门禁。`calibrated_gate` 必须显式配置通过校准的人类标签集、当前裁判配置和分离的 holdout family；配置/实现变化使旧校准失效。规则硬失败始终优先。人工复核同样需指定 actor/reason 并核对原始引文；报告通过 original/latest/数字显式选评分版本。

校准v2保存各维度0–4混淆矩阵、严重负例数、漏判数/率和覆盖政策；连续SDK分数按nearest_integer_half_up分箱，原始分数仍保留。严重漏判指人类分数0而预测分数≥3。没有严重负例时漏判数/率为null并标not_measured，默认不能获得门禁资格。确需业务例外时显式使用`--allow-unmeasured-severe-misses`或Web对应选项，报告继续展示未测状态，政策及阈值进入校准身份；旧报告需按新合同重新校准。

## 并发、持久会话和分布式

```sh
# 在单独终端启动持久 worker
iatest eval scheduler run --project demo
iatest eval workload run WORKLOAD_ID --detach --project demo
iatest eval workload status SESSION_ID --project demo
iatest eval workload wait SESSION_ID --project demo
iatest eval workload stop SESSION_ID --project demo
```

`workload run --detach` 提交到在线 worker 后立即返回会话 ID；无在线 worker 会明确拒绝。省略 `--detach` 时在前台运行，并先输出会话 ID。closed_loop 用户完成完整任务后再发下一项；open_loop 按 floor(rate×duration) 生成独立到达。零容量队列满时明确计 dropped_local，不缩小计划分母。

全项目最多32个远端任务；父会话共享时长、任务、HTTP、工具和证据预算。单机持久会话最多7天、百万任务。滚动子块受独立预算约束，分块不等待全部在途任务排空，也不重置父预算。长时 advisory 可配置 sample_rate、独立共享 AI 预算、模型角色和max_pending_trials（默认128，1–10000）；评分异步执行，到达积压上限停止接纳并记录harness饱和。

报告区分 cohort、测量窗口和 drain，goodput 只计按业务规则通过的完成任务；P95 由原始样本合并，记录错误、超时、429、丢弃、覆盖、资源和质量变化。暂停、重启和缺口影响连续性判断。恢复先核对旧远端任务，不能盲重发未知 POST。

可选`window_gates`支持`min_cohort_success_rate`、`max_p95_completed_ms`、`min_required_evidence_coverage`、`min_samples`（默认1）、`max_consecutive_bad_windows`（默认0）和`stop_on_violation`（默认true）。至少提供一项质量、时延或证据门槛；超过允许连续坏窗数时失败，并按配置停止新增后有界drain。质量和门禁P95按同一到达cohort在收敛后的结果判定；普通吞吐按实际完成窗口统计，跨窗口完成不漏计。未知/缺时延/样本不足保持不可判定；分布式逐节点执行该策略。

workload 的 `distribution.nodes` 可显式选择已配对节点，复用现有 NodeWorker 认证、网络来源授权和启动屏障。全局预算/并发按节点分配，open-loop 到达采用全局条带分片。缺节点时不输出完整总体点值；完整计划分母已知且成功率上界低于门槛，或已有critical/逐节点窗口失败时，仍保留failed，其余证据不足为inconclusive。远端/EnginePlan 运行需含drain在3600秒以内；更长任务用单机持久会话。各节点需本地登记目标连接和runner，凭据不随资产包复制。全局时延使用原始样本；跨主机时钟偏移未经测量认证，窗口按节点保留。

`eval reconcile TRIAL_ID --cancel` 核对单任务，`eval workload reconcile SESSION_ID` 核对单机或分布式会话；未知资源继续占许可。单机终态报告和OperationResult保持封存，对账后追加资源修订；默认`workload status`读取original，`--revision latest`或`--revision 2`显式选择追加修订，Web同时显示原版和最新资源修订。活动状态写progress.json，不冒充最终报告。`eval recover-run RUN_ID` 按已有事实封存崩溃运行。`eval rebuild-index` 从本地事实文件恢复缺失索引、句柄及已耗预算，恢复许可均待核对，不重放输入。

Web可编辑负载模型、阶段/时长、并发、单任务/分块/会话累计预算、评分采样与积压上限；保存新负载配置后单独启动。运行表单还可编辑套件HTTP、证据和评分预算，留空继承基础套件。`execution.phase/phase_history`持久记录planned、preparing、invoking、observing、quiescing、snapshotting、grading、cleanup、finalizing、completed；取消/超时/错误也保留其阶段后有界收尾。逐任务结果封存后才发布该任务的completed阶段。错误同时记录owner/code/phase/retryability；恢复条件不表示允许自动重放任务。

## 对比、历史和验证边界

`eval compare BASELINE CANDIDATE --revision original` 检查冻结条件，输出配对差异和按 family 聚类的 bootstrap；独立任务族少于30时不声称统计显著。Experiment 固定 baseline 摘要和评分版本，清理保护基线、活动会话及待核对资源。

逐案例比较输出完整指标并集、单侧新增/缺失、不可比较及缺测原因；成本差保留币种、计价版本、来源和估计标记。不兼容计价或证据不形成确定性差值，零基线的相对变化为null。结果保留先写持久删除记录，再删除该run的报告、账本事实、评分派生物及隔离业务数据库；中断可恢复，重建索引不会复活已删除运行。基线、固定评分、Session依赖和未结资源仍受保护。

Experiment在调用前保存候选运行身份，重试同一Experiment自动复用候选；裁判失败不会再次调用目标，部分已存在的指定评分修订也不重评。候选未封存时先运行`recover-run`对账；评测条件变化需要显式选择候选，不能静默发起替代运行。

```sh
iatest eval trace import historical.json --project demo
iatest eval diagnose TRACE_ID --profile PROFILE_ID --project demo
```

普通历史 JSON 始终为 O0/target_reported，诊断无发布门禁。可信历史门禁另用 `eval history enroll/export/evaluate`：登记采集器实现摘要和已有密钥环境引用，验证签名、冻结 manifest 与原始证据摘要，profile 显式支持 verified_history 才能用于发布判定；不重新调用目标。

验收脚本 `scripts/validate_external_agent.py` 只调用明确配置的外部目标，记录实际墙钟时间。真实24小时验收必须实际持续24小时；短时参考服务和模型测试不能替代。隔离执行与保护规则见[OpenClaw长测](openclaw-soak.md)，实现结构见[Agent 评测设计](../design/agent-evaluation-implementation.md)。

## 补全后的合同与使用口径

调度的 interval/cron 可配置带时区的 ISO `start_at`；开始之前不 bootstrap、不处理事件或重试。interval 以该时间为锚点。一次性任务使用 `{"type":"date","run_at":"2026-12-01T09:00:00+08:00","timezone":"Asia/Shanghai"}`，错过时合并执行一次；fallback 只接受周期 interval/cron。非法时区、未知嵌套字段及不一致的生成范围会在预检拒绝。

允许破坏性模板更新时，在 template_refresh 作业同时配置 `breaking_change_policy: validated_auto`、`regression_suite_ref` 和已有 activation_policy。额外回归套件必须绑定候选模板，purpose=diagnostic、judge=off，固定案例的 provenance.regression_expected_quality 同时包含 passed/failed 两类独立真值。回归按实际目标执行并保存 regression.json；缺少控制、观察未知、负例误通过或依赖已变化均不能激活。默认 preserve_current_release 继续保留发布版本。

来源通知可以由本机受信转发程序提交，不直接把通知当成已确认指标变化：

```sh
iatest eval source-notify FAMILY_ID OFFICIAL_URL UPSTREAM_EVENT_ID --project demo
```

来源族和官方 URL 必须已登记。通知持久去重后唤醒 source_watch，核验后才产生 source_change_verified；联网失败退避并保留提示。后台 worker 不在线时只入队。监测保存前后版本/摘要、发布时间精度、实际核对时间；只有可核实的带时区时间才计算发布到发现延迟。

`generate --thinking disabled` 可仅对本次调用控制推理参数；difficulty_levels 可限定所需难度，规划前检查模型调用预算。生成首先由 dataset_designer 读取覆盖统计及允许的开发种子，形成 generation-plan.json；语言、难度、任务族和类别配额冻结后再生成与独立复核。计划不能改变总配额或取用封闭题目。每次生成的模型预算需包含一次规划调用和每批的设计/复核调用；生成报告新增难度、语言、来源配比及计划摘要。

OperationResult 的权威结构为 schema_version/id/operation_kind/lifecycle/payload/result；旧的 state、candidate 等显式兼容投影必须与 result 内对应字段完全一致。不要把内层 result 中的 advisory 内容误当成执行门禁。Run/Session 清单另保存 MetricSpec 及摘要，执行前核对实现版本。

window/session 与 trial/run 一样返回 MetricResult，逐项包含计划、已判定、未知、状态、依据及单位。open-loop 的完整正式期 N_planned 不因丢弃/提前停止缩小；closed-loop 保留所有已创建槽位。窗口吞吐按实际完成时刻归窗，独立于接纳 cohort；drain 完成补入 cohort，不计入已结束正式窗口的吞吐。任务时延包含计划到达后的调度等待；端到端调用、TTFT、目标排队、准备、用户脚本、工具收敛、规则评分、裁判和清理分别展示。目标用量仍是 target_reported，裁判用量独立记账。

标准 HTTP 声明 tool_events 时可通过可选 events 接口分页采集。页面包含 events/next_seq/has_more；事件 seq 单调，重复序号必须内容相同，可带 trial/session/run 绑定。断页、冲突、越界或跨 trial 事件使轨迹 partial。只有公开非空文本才触发 TTFT，心跳和隐藏推理不计入；隐藏推理正文不保存。采集到的目标工具事件不会升级为 Gateway 证据。

Experiment 可配置 candidate_run_id/candidate_grade_revision，或使用 `experiment-run --candidate-run RUN_ID`，复用已评分候选；基线和候选均明确选择数字评分修订。缺少修订会返回可复用的候选 ID，不要求再次调用目标。

Web 报告包含失败与缺测分组、各阶段耗时、指标版本/方法/来源、对话和工具轨迹视图。证据查看/下载沿用控制台认证，并核对 run/trial 归属、文件白名单、大小和摘要；业务状态与原始结果需显式 restricted。默认 CLI/HTML 报告使用公开投影；`eval report --restricted` 才包含私有断言预期等原始评分字段。


## 持续运行和容器补查

measurement_coverage只衡量正式区间的健康采集时间；arrival_coverage衡量完整计划到达中实际触发的比例，open-loop可设gates.min_arrival_coverage（默认0.99）。capture.max_controller_gap_seconds默认2秒。超过容差的控制器停顿/墙钟跳变记录health_gaps，不记为健康采集；错过的计划区间保留为未派发，不补发突发流量。时钟回拨造成的时延和并发不可测时显示null并给出原因。

后台watch、研究、模板更新、数据生成分别排队，裁判与会话也使用独立有界线程池；同资源/job仍受lease约束。已证明业务通过但资源尚未确认释放，发布门禁保持inconclusive，评分修订也不能覆盖该限制。

容器runner登记配置可指定docker_host（本地unix:///或Windows npipe:////），省略时从控制端当前Docker context解析并冻结。使用固定镜像摘要、只读根、能力移除和显式网络模式。运行、清理和对账都绑定同一个daemon；旧runner缺少绑定时请登记新ID，不临时跟随全局context。Docker控制变量不能作为目标环境引用。容器启动前的daemon故障归环境问题；清理以daemon确认和本地进程收敛为准。

## 资源身份与异常恢复

运行 `iatest eval resources --project demo` 查看待核对任务、缺失字段、身份和历史调查证据。此命令只读，不结束进程、不修改许可、不调用目标。再用 `eval reconcile TRIAL_ID` 查询，或显式添加 `--cancel` 清理已认证资源；HTTP 目标沿用冻结连接和请求查询能力。

本地 runner 在目标执行前写启动意图，再由启动守卫等待身份落盘和激活确认。记录包含启动编号、主机、PID/启动时间、runner 摘要；容器另记录固定端点和 daemon ID，并写入启动标签。任何登记失败或激活超时均不执行目标。同一任务禁止重放启动；运行和对账受同一 lease 保护。

清理确认另存事实文件并绑定原句柄摘要；索引丢失或 PID 后续复用不会抹掉已确认的清理证据。容器清理认证 daemon 和标签后使用容器 ID。存储异常仍执行清理，无法确认时保留许可和 inconclusive 门禁。

旧记录缺失主机/进程身份或 Docker 绑定时，不使用当前 context、旧 PID 或协议会话编号猜测归属。已查明无法恢复的历史身份应保存带来源摘要的调查结论；原始未知许可及原评分保留，不自动释放。资源归属与清理边界见[评测设计](../design/agent-evaluation-implementation.md)。

## 来源正文和裁判预算

GitHub release JSON保留原始规范抓取与版本摘要；给研究模型提供发布者body字段的实际字符串，记录`source_json:/0/body`等位置及正文摘要。引用须来自已登记发布者、逐字匹配正文，不能靠模糊匹配通过。上游benchmark版本写在来源/适配说明，本地MetricSpec.version保持对应的实际算法版本。

语义裁判服从冻结模型输出上限、操作输出上限及剩余总Token预算。截断、错误JSON或无效引文均失败；advisory只追加评分修订，不改规则门禁。模型候选重复、不可解或独立复核拒绝时保持原已验证资产，不为获取通过放宽去重或引文条件。

当前实现与各版本的24小时验收分别记账，见[实现与验收状态](../design/agent-evaluation-implementation.md)。可复用数据集保留原生成版本，后续执行版本另记。

## 异常收尾、门禁与重复操作

评分、输出快照、结果文件或终态索引写入失败后，框架继续独立清理会话及进程，保留已封存结果、已知硬失败、收到的目标用量和能够落盘的原始证据。`execution.finalization_error`记录故障归属；`gate_blockers`解释完整性阻断。永久持久化失败仍返回可见失败/不可判定，不将已执行任务变回未执行。只有确认停止和清理成功才释放许可。

`recover-run`与索引重建读取已有封存结果和持久事实，不调用目标重放任务；已完成运行也可补回缺失索引并结清已确认释放的旧许可，原报告不改写。框架持久化/证据错误及必需评分未完成会阻断套件和负载门禁，普通质量容忍阈值继续按冻结政策计算；人工或模型修订不能消除框架完整性阻断，诊断仍为not_evaluated。

可信历史重评使用冻结Profile的完整依赖，重新执行trial/run指标及阈值；指定新Profile会冻结其传递依赖，评测实现或政策变化产生新的历史评测身份。原签名回执保留，目标请求为0。停用更新作业只阻止新周期；崩溃前已提交操作由实际worker使用原快照、累计预算和截止时间收尾，再采用停用配置。

同一校准数据/配置及相同预测结果复用原不可变报告并修复缺失索引；不同预测结果有独立校准身份。报告写成、索引失败后可重试，已缓存模型输出和用量保留；不覆盖旧报告，不因重试重置已用预算。
