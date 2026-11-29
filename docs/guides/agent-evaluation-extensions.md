# 原生评分器与异步 HTTP 接入

外部 Agent 可通过声明式异步映射接入。语义评分可选择内置裁判或真实 RAGAS／DeepEval SDK；不指定 `rubric.evaluator` 时继续使用内置裁判。

## 安装和选择评分器

使用 `uv sync --extra agent-graders` 或 `pip install 'iatest-framework[agent-graders]'` 安装可选项。SDK 不进入核心依赖；未安装时选择该后端会明确报错。独立验收已覆盖 Mac/Python 3.12 和 Windows 11 AMD64/Python 3.12.14，SDK均为RAGAS 0.4.4、DeepEval 4.3.6。

可直接使用 [RAGAS rubric](../../examples/evaluation/rubric-ragas.json) 和 [DeepEval rubric](../../examples/evaluation/rubric-deepeval.json)。`evaluator.backend` 取 builtin、ragas、deepeval；`max_model_calls_per_trial` 为外部 SDK 每个 trial 的模型调用上限，默认 8，范围 2–100，包含 SDK 多步评分和最后一次引文绑定调用。

```sh
iatest eval judge run RUN_ID --project demo --model-role master \
  --rubric examples/evaluation/rubric-ragas.json \
  --max-model-calls 8 --max-tokens 80000 --timeout-seconds 300
```

Web 独立评分表单也可填写相同 rubric JSON。套件、oracle、workload 的 rubric 字段均可保存此配置。原始执行和规则成绩保留，评分生成新 GradeRevision。校准门禁要求 rubric、模型、SDK 版本和评估器实现与校准证据一致，禁止覆盖已冻结门禁的 rubric。

评分入口默认继承冻结套件的预算、采样选择和并发上限。上述CLI显式预算只可收紧；需要更大的调用数/Token或并发时，先登记对应的新套件版本。校准v2增加混淆矩阵和严重负例覆盖，默认要求各维度有严重负例；显式允许未测的业务政策及未测状态一同冻结，详见[评测指南](agent-evaluation.md)。

| 后端 | 维度 | 实际算法 | 归一化 |
| --- | --- | --- | --- |
| RAGAS | context_groundedness | Faithfulness | 原生 0–1 |
| RAGAS | 其他注册语义维度 | DomainSpecificRubrics，使用冻结维度说明构造五档标准 | 原生 1–5 转为 `(score-1)/4` |
| DeepEval | context_groundedness | FaithfulnessMetric，eval_mode=llm | 原生 0–1 |
| DeepEval | answer_relevance | AnswerRelevancyMetric，eval_mode=llm | 原生 0–1 |
| DeepEval | 其他注册语义维度 | GEval，使用冻结维度说明 | SDK 输出 0–1 |

MetricResult 保留 SDK 版本、算法、原始及归一化分数；公共 0–4 分数等于归一化分数乘 4，允许小数。通用 rubric 评分不冒充检索召回或上下文精确率。忠实度只使用冻结文档或参考答案；无依据的维度保持 not_observed。跨轮一致性要求至少两轮实际助手消息，并提供冻结对话。

SDK 在独立进程执行，复用启动守卫、主机/进程身份、清理确认与持久许可。子进程不接收模型密钥或用户配置目录，关闭 SDK 自行联网和遥测；每次模型请求都由控制器使用已登记模型执行，计入调用、Token、截止时间及 workload 父预算。超时、异常或非法分数产生 grader_error。无法确认清理时保留许可，可用 `eval resources` / `eval reconcile` 对账。

最后一次模型调用仅绑定精确引文，不能修改 SDK 分数。每个维度须引用候选回答；忠实度还须引用冻结依据。缓存和校准绑定 SDK 版本及实现摘要。批次按每 trial 上限预留调用，不足以预留的 trial 保持未选中；多维评分可显式提高上限，不隐式突破预算。

## 声明式异步 HTTP 映射

完整可导入示例见 [async-http-target.json](../../examples/evaluation/async-http-target.json)。先登记示例中的 vendor-async 连接，按供应商 API 调整端点及 JSON Pointer 后导入 target，再使用现有 suite/workload、并发及长测能力。

`mapping.mode=async` 对应 `capabilities.async_run=true`。端点存在须与 multi_turn/message、cancel/cancel、session_cleanup/cleanup、request_lookup/lookup 一致；lookup 还要求 request_idempotency。同步映射资产格式继续有效。

| 端点 | 行为 |
| --- | --- |
| start | POST/PUT 启动，带框架 Idempotency-Key；响应须投影为有效快照 |
| status | GET 轮询，不允许请求体或写方法 |
| message | POST/PUT 回复 awaiting_input，绑定 input_request_id 和新 request_id |
| lookup | GET 按 request_id 查询已提交输入；丢失响应不重新 POST |
| cancel | POST/PUT 请求取消，再通过 status 观察终态；202/204 受理确认不释放许可 |
| cleanup | 确认停止后清理会话，200/204 表示确认成功；失败保留许可 |

请求体支持递归 `{"$from":"…"}` 投影，仅限 input.text/context/messages、request.request_id/trial_id/session_id/input_request_id、remote.run_id/session_id。路径只允许上述 request/remote 身份占位符，严格验证单段标识；不允许任意主机、目录跳转、编码逃逸或查询参数。状态及查询接口不得有副作用。

response 必须声明 run_id、request_id、status 指针和 status_map；可选 snapshot_seq、text、data、remote_session_id、input_request、usage、error。供应商必须回传本次提交的 request_id。input_request 须符合 `{id,kind,data}`，kind 为 clarification 或 approval；approval 继续受可信授权规则约束。

提供远端 snapshot_seq 时严格核对类型、重复内容和状态迁移；未提供时按实际投影变化生成本地观察序号，相同快照去重。快照保持 target_reported，映射不能宣称 controlled_tools 或 tool_events 证据。

提交前保存 request/session/run 身份，接受快照后立即补存远端会话身份。响应丢失时只查 lookup；404、身份不匹配及未确认取消保持未知。重启后 `eval reconcile` 使用冻结映射和持久身份观察/取消，禁止重放输入。所有请求计入既有 HTTP 预算；清理忽略业务取消，但保留独立截止时间和全局计数限制。

接口依据：[RAGAS 自定义 LLM](https://docs.ragas.io/en/stable/references/llms/)、[DeepEval 自定义 LLM](https://deepeval.com/guides/guides-using-custom-llms)、[DeepEval 评估模式](https://deepeval.com/docs/evaluation-eval-modes)。具体接入以已安装 SDK API 和回归为准。

Windows启动使用 `-I -X utf8` 明确保证协议编码；框架在SDK网络限制和导入前创建内部事件循环，结束时关闭，SDK模型请求仍全部经过框架代理。SDK、框架和采集器版本分别记录；验收需使用实际安装的版本，历史结果不能替代新版本验证。
