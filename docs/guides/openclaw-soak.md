# 隔离 OpenClaw 长时验收

此流程用于验证已登记外部 OpenClaw 目标的完整任务、持续调度和恢复行为。日常 Gateway、频道、会话、记忆和普通工作目录与评测隔离；普通 Gateway 只作健康与资源观察。

## 准备

1. 使用固定的 IATest 安装包和独立评测项目，登记本地 runner、目标、模型凭据引用、工具目录及可信业务环境。
2. 准备短时资格与长时 workload，冻结数据集、案例、目标、门禁、并发、资源和累计用量预算。
3. 为监督器准备明确的 policy 文件，固定框架、监督器、外部程序及配置摘要，声明健康阈值、停止条件和预算。
4. 确认目标模型账户可用、普通 Gateway 健康、必要频道在线，主机有足够 CPU、内存和磁盘。长测会实际使用目标模型额度。

适配桥支持已有 env/store 凭据引用，选定的提供者元数据和临时凭据仅用于隔离调用。工具只暴露本次 trial 的 Gateway 能力；外部模型自行决定动作。

## 显式启动

仓库提供 `scripts/run_openclaw_soak.py`。以下路径均由操作者填写，普通安装和打开 Web 页面不会启动长测：

```sh
python scripts/run_openclaw_soak.py \
  --snapshot-dir /path/to/frozen/site-packages \
  --root /path/to/evaluation-workspace \
  --project openclaw-evaluation \
  --output /path/to/private-results \
  --source-config /path/to/openclaw-config.json \
  --policy /path/to/approved-policy.json \
  --short-ref assets/agent/workloads/openclaw-qualification.json \
  --soak-ref assets/agent/workloads/openclaw-24h-soak.json \
  --executable /path/to/openclaw
```

输出目录已有启动记录时拒绝重复启动。恢复和重新验收使用新输出目录，先处理上一轮未确认资源；不能重放未知投递的任务。

## 阶段与保护

监督器依次观察无评测基线、执行短时资格、检查实际峰值和空闲回落、执行预热，再进入正式测量。业务资格通过不代表资源准入通过，资源阈值必须在调用前明确固定。

普通 Gateway 不健康、必要频道断连、评测进程超预算、主机资源压力、配置或程序摘要变化、未知用量、限流及资源未结清等情况按 policy 触发停止。监测缺口和主机睡眠不能算作持续观察。

`execution_goal=strict_evaluation` 按严格质量条件运行。`framework_endurance` 仅在明确受控的本地订单环境、已知工具权限与副作用合同内允许继续采样；违规仍被拦截并保留失败，不放宽发布质量门禁。异常副作用、证据冲突或未知权限始终停止。

任务输入、目标响应、工具事件、业务状态和清理记录分别保存。目标报告用量的 0 费用不表示免费；实际计费以服务方为准。

## 判定与结束

正式结果分别保存实际测量、框架耐久与质量门禁状态：`measurement_completed`、`endurance_completed`、`evaluation_passed`，并保留停止原因和覆盖时间。仅有任务退出或报告生成不表示通过。

真实 24 小时验收需要实际持续至少 86400 秒且具有相应测量覆盖。软件包单元测试、参考服务和短时资格不能替代。每个框架、桥接器、目标或配置版本都需要对应验证。

停止时仅结束本次评测拥有的资源，随后按身份对账。公开仓库不包含本机 policy、凭据、设备资料或历史运行记录。通用接入及恢复命令见[Agent 评测指南](agent-evaluation.md)。
