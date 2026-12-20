# Edge 实验数据契约 v5

新计划的 `layout_version` 和成功封存的 Harness 归档的 `harness_layout_version` 均为 5。内部数据流版本单独管理。历史记录原地保留，不迁移、不补字段、不参与新计划的续跑与报告。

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
