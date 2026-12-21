# Edge 实验数据契约 v7

`plan.json` 冻结部署方式、任务顺序、批次 ID、task_set、seed、trial、题目与数据摘要、模型、路径、采集档、控制组和超时。每次尝试用独立 run_id。批次分母来自计划。活动索引为 `batch.jsonl`，固定响应续跑保留原索引和旧目录。v7 单独复核一批，不混算固定与真实模式。

`plan.json` 的 `mcp_clients` 记录每个 Harness 的客户端类型。Pi 为 `adapter`，其余五个为 `native`。

选择 DSH 时，`plan.json` 的 `dsh` 字段冻结 `profile=sdk-minimal`、`reasoning_effort=high` 和 `thinking_format`。后者按 DeepSeek、BigModel、OpenAI 协议分别取 `deepseek`、`zai`、`openai`，固定 SSE 使用 `openai`。启用网关采集时，可从单题 `requests.jsonl` 的 `input` 复核发送参数。

| 相对单题目录的路径 | 用途 |
| --- | --- |
| `manifest.json`、`result.json` | v7 版本、run 标识、文件摘要、执行与采集状态。清单校验可发现损坏，未提供独立签名 |
| `environment.json`、`config.resolved.json` | A/B 的主机名、boot_id、内核和时钟对、配置摘要、场景、路由模式。完整配置见批次计划 |
| `instances/<h>/resources/light.jsonl` | A 单调纳秒、序号、实际读取时长、cpu_us、user_us、system_us、memory_bytes |
| `instances/<h>/resources/processes.jsonl` | 组及观察组原始内核计数，PID 与启动 tick、线程、上下文切换、RSS/PSS/USS、进程 I/O、缺失项及 smaps 读取耗时 |
| `instances/<h>/resources/seconds.jsonl` | 以首个 A 快速点为起点的秒窗，记录点数、覆盖时长、时间加权内存、采样最大值和按时长分摊的 CPU 估值。超过两倍周期的空档不补点 |
| `instances/<h>/trace/links.jsonl` | 模型请求 ID → tool_call_id → invocation_id → receipt → 下一次请求 |
| `observer/meter.json`、`observer/control.jsonl` | A 分组及起止计数、退出状态、版本、采样器和控制请求。运行时二进制摘要不代表所有 SDK 依赖 |
| `system.jsonl`、`remote/system.jsonl` | A 整机原始内核源和 B 可选整机背景。两端时钟、设备、归属独立 |
| `requests.jsonl` | B 应用层请求字节、模型输入、可见输出、工具参数、状态、首末增量、用量来源、估价、连接复用及错误。时间表示网关读写。缺用量不等于免费 |
| `tools.jsonl`、`remote/network.jsonl` | B 的调用、动作、结果、回执，工具 HTTP 及证据上传的应用层字节。整机网卡流量不能当作 Harness 字节 |

`execution_status` 按原生进程、模型交互和环境协议判定。无工具回答或一次工具报错不会自动判整题失败。`collection_status`、`collection_complete` 和 `collection_issues` 表示采集质量。报告另列归档校验、评分、开销与正式测量资格。

## 原生评测输入与独立评分

`workload/task.json` 保存任务标识、展示给 Agent 的题面和可用的初始图像。`episode.json` 保存动作、回答和终结窗口。`requests.jsonl` 在该子目录内单独记录用户模拟器的可观测请求。受限的 `native/input.json` 包含上游重放输入或在线评测原件。`evaluation-input.json` 使用 schema 1，记录 mode、judge、文件摘要、原生入口、身份和阻塞原因。执行失败时仍保留可获取的证据。

评分位于 `scores/<batch_id>/<run_id>/<evaluation_id>/`。评分进程在单个运行目录加文件锁，创建隐藏尝试目录，写入来源和尝试记录后调用评测器。所有文件完成后原子改名发布。只读时从正式目录重建索引。摘要检测损坏，不能替代签名或信任检查。

| 评分文件 | schema 1 内容 |
|---|---|
| source.json | batch_id、case_id、run_id、reference、题目、trial、seed、运行清单和输入索引 SHA-256 |
| report.json | 来源、evaluation_id、evaluator、group、开始和完成时间、评测状态、错误、native_metrics、evaluation_cost |
| native/result.json | 原生结果，含适用分项、原生 ops 和解释 |
| metrics.schema.json | 仅描述字段，source 是报告内的 JSON Pointer，aggregation 为 native_only |
| manifest.json | 除清单本身外的文件路径与 SHA-256 |

合法的 `false`、`0`、部分得分和空值原样保留。评分 completed 表示评测器返回可用结果。上游识别的错误哨兵保留在失败报告。模式不支持、缺凭据、缺输入或无法核验来源标为 blocked，不填默认分。仅在同组内按完成时间和 evaluation_id 取最近有效报告，跨组需指定。汇总保存在 `_aggregate/<evaluation_id>`，以有序的运行、评分、清单摘要和 trial 关联，不复制到单题。

### 上游入口

- ALFWorld 在关闭 Thor 前保存每步 get_results，使用记录序列调用 evaluate_vision_dagger，保留 res_points、res_gcs、res_steps 及官方平均值。环境结束后不可重新取状态。
- SimuHome 通过注册表指定 evaluate。qt2 和 qt4 的 feasible 使用活动 client，其他分支冻结 episode、终态、工具与策略产物。原生 aggregate_results_for_dir 按组汇总。
- τ² 将外部动作交给文本 Orchestrator，保存 Task、SimulationRun、TextRunConfig。离线 evaluate_simulation 使用 ALL、strict_replay 和原生 communicate_scoring。分域使用 compute_metrics，不生成官方多语言 benchmark frame 成绩。
- AssetOpsBench 由 load_scenarios 解析题面与评分方式，单次用独立 PersistedTrajectory 调用 Evaluator.evaluate，核对 ScenarioResult，保留 EvalReport。分组调用 build_report。
