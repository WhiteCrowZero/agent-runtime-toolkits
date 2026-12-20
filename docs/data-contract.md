# Edge 实验数据契约 v6

`plan.json` 冻结部署方式、三元组顺序、题目与数据摘要、模型、路径、采集档、控制组和超时。每个 case 用独立 run_id。批次分母来自计划。活动索引为 `batch.jsonl`，固定响应续跑保留原索引和旧目录。v6 单独复核一批，不混算固定与真实模式。

| 相对单题目录的路径 | 用途 |
| --- | --- |
| `manifest.json`、`result.json` | v6 版本、run 标识、文件摘要、功能与采集状态。清单校验可发现损坏，未提供独立签名 |
| `environment.json`、`config.resolved.json` | A/B 的主机名、boot_id、内核和时钟对、配置摘要、场景、路由模式。完整配置见批次计划 |
| `instances/<h>/resources/light.jsonl` | A 单调纳秒、序号、实际读取时长、cpu_us、user_us、system_us、memory_bytes |
| `instances/<h>/resources/processes.jsonl` | 组及观察组原始内核计数，PID 与启动 tick、线程、上下文切换、RSS/PSS/USS、进程 I/O、缺失项及 smaps 读取耗时 |
| `instances/<h>/resources/seconds.jsonl` | 以首个 A 快速点为起点的秒窗，记录点数、覆盖时长、时间加权内存、采样最大值和按时长分摊的 CPU 估值。超过两倍周期的空档不补点 |
| `instances/<h>/trace/events.jsonl`、`links.jsonl` | 本地事件、时间来源、附近样本及偏差，模型请求 ID → tool_call_id → invocation_id → receipt → 下一次请求 |
| `observer/meter.json`、`observer/control.jsonl` | A 分组及起止计数、原生事件、退出状态、版本、采样器和控制请求。运行时二进制摘要不代表所有 SDK 依赖 |
| `system.jsonl`、`remote/system.jsonl` | A 整机原始内核源和 B 可选整机背景。两端时钟、设备、归属独立 |
| `requests.jsonl` | B 应用层请求字节、模型输入、可见输出、工具参数、状态、首末增量、用量来源、估价、连接复用及错误。时间表示网关读写。缺用量不等于免费 |
| `tools.jsonl`、`remote/network.jsonl` | B 的调用、动作、结果、回执，工具 HTTP 及证据上传的应用层字节。整机网卡流量不能当作 Harness 字节 |

`functional_pass` 需要进程完成、模型结束、指定操作成功及工具结果进入后续上下文。固定响应还检查两次成功的模型请求和一次执行。真实模型允许多轮。无工具或关联不明会保留证据。故意关闭网关或内容捕获的对照只报告 control 状态，不能伪装完整轨迹。

`collection_complete` 是当前最小证据检查，包含可核验组、快采、进程内存、I/O、系统和模型回执等。详细字段仍可能缺失。检查 `missing`、`skipped`、`collection_issues` 和原生事件实际覆盖。报告按磁盘证据重算，分别统计缺项、归档损坏和功能失败。运行通过不自动通过开销验收。当前 smoke 一律 `overhead_verified=false`、`measurement_eligible=false`、`benchmark_scored=false`。

---

## 历史契约 v5（只读）

v5 计划的 `layout_version` 和成功封存的 Harness 归档的 `harness_layout_version` 均为 5。内部数据流版本单独管理。历史记录原地保留，不迁移、不补字段、不参与新计划的续跑与报告。

## 批次和单题

```text
<output>/
  plan.json
  batch.jsonl
  <case>/<run_id>/
    manifest.json
    config.resolved.json
    inputs.json
    environment.json
    result.json
    collector.jsonl
    requests.jsonl
    tools.jsonl
    runner.jsonl
    observer.jsonl
    system.jsonl
    harness.log
    workload.log
    instances/<harness>/
      resources/
        light.jsonl
        workload.jsonl
        host-samples.jsonl
        workload-host-samples.jsonl
        tool-snapshots.jsonl
      trace/
        events.jsonl
        context-snapshots.jsonl
        model-requests.jsonl
        tool-calls.jsonl
        context-memory.json
        tool-pipeline.json
```

上图为 standard 的典型成功记录。PicoClaw 另有客户端日志。light 档没有进程明细和整机数据。失败和中断时部分文件可能缺失。

- `plan.json` 记录选择、顺序、采集档位、资源范围、模型模式、限制和每个 case 的三元组。索引的 `reference` 以批次目录为根。固定响应续跑会保存原索引副本，重新执行的 case 生成新 run_id。
- `manifest.json` 记录身份、生命周期、时钟锚点、文件清单和工具快照数。`config.resolved.json` 记录实际选择与请求的分组。DSH 另记 `dsh_profile=sdk-minimal`。
- `result.json` 分开保存 `execution_status`、`collection_status`、`validation_status`、`collection_issues` 和 `coverage`。当前操作样例固定标记 `benchmark_scored=false`，验证状态为 `not_scored`。

## 双侧资源

`coverage.harness_resources` 与 `coverage.workload_resources` 使用相同的角色契约。正式采集要求 `scope=cgroup_v2`、两侧 `verified=true`、不同子组路径和完整的起止计数。每组存储 `requested`、`path`、`effective`、`joined_mono_ns`、`start`、`end`、`exit_code` 和 OOM 证据。缺失的可选内核计数见 `missing`，清理错误见 `cleanup_errno`。

| 回执 source | 文件 | 采样范围 |
| --- | --- | --- |
| light | resources/light.jsonl | Harness 快速计数 |
| workload | resources/workload.jsonl | Workload 快速计数 |
| host | resources/host-samples.jsonl | Harness 逐进程明细 |
| workload_host | resources/workload-host-samples.jsonl | Workload 逐进程明细 |
| system | system.jsonl | 整机与主控进程 |

快速流每 200 ms 记录单调时间、读取耗时、`cpu_us`、`memory_current_bytes`。显式诊断的 `scope=root_pid` 使用 `pid`、`start_ticks` 和 `rss_bytes`。快速流统计范围必须与结果、回执和计划一致。内核峰值来自组结束快照的 `memory.peak`，不可用时为 null。

standard 明细周期为 2 秒。每行 `processes` 包含进程身份、父 PID、线程、CPU、`rss_bytes`、`pss_bytes`、`uss_bytes`、RSS 构成与 swap。检查 `skipped_processes`、`skipped_reasons` 和字段可用性。两侧各自的快慢流使用同一观察窗口。采集线程 CPU、样本量、字节、间隔、覆盖率和字段缺失原因见 `collector.jsonl`。通过 `coverage.collection.receipts` 的行号定位回执。

`edge-report --details` 每题输出 `sampled_memory_metric`、`harness_sampled_peak_bytes`、`workload_sampled_peak_bytes`、按角色索引的 `kernel_peaks_bytes`，以及 `harness_full_memory_observations` 和 `workload_full_memory_observations`。后两项按进程观察计数，不代表独立 PID 的数量。

## 时间线与工具证据

- `requests.jsonl` 每次尝试一行，以轮次和尝试号关联 `trace/model-requests.jsonl`。原始请求使用单调时钟，trace 中首尾有效内容延迟相对本次尝试起点。固定模型用量为测试值。
- 事件和明细通过 `event_id` 关联。工具的 `invocation_id` 对应 `tools.jsonl` 的 `id`，后续请求的 `feedback` 需带对应标记。工具执行区间取自工作进程。
- `before_snapshot_id` 与 `after_snapshot_id` 对应 `tool-snapshots.jsonl` 的 `snapshot_id`。每条快照同时包含 Harness 和 Workload 的计数。指标差值包含同一窗口的其他活动。
- 正式批次用 `edge-report --require-cgroup` 复核。完整矩阵追加 `--require-all`，子集追加 `--require-grid`。文件缺失、证据不一致、工具反馈失配和采集不完整都使检查失败。归档校验不提供文件内容的密码学完整性保证。
