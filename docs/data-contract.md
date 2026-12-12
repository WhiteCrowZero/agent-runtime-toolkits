# 实验数据契约

WireMock 的 `provider-usage.json` 保存每次请求的响应状态、末帧用量和服务耗时。计时分别提供请求耗时之和与同一时钟域内的窗口并集，以便识别重叠请求。实时录制数据包含上游与代理耗时，离线回放数据来自本地侧车。ATIF 用量和 Harness 执行耗时仍保留各自来源。

首个对外版本使用 `schema_version: 1`。实现改名或变更单位时，保留旧版读法或提供显式迁移。以移动归档和从旧档重算为兼容性证据。

## 1. 路径、标识与持久化

```text
runs/<experiment_id>/
  experiment.json
  batches/<batch_id>/
    plan.json
    attempts.jsonl
  <run_id>/
    manifest.json
    config.resolved.json
    environment.json
    inputs.json
    result.json
    instances/<instance_id>/
      native-events.jsonl
      stderr.log
      events.jsonl
      control/samples.raw.jsonl
      cgroup-start.json
      cgroup-end.json
      model-usage.jsonl
      diagnostics/
    validation/
    replay/
```

- 一个 `experiment_id` 是一个实验组。一次尝试生成独立 `run_id`。实例的标识在运行内唯一。原生会话 ID、容器 ID、PID、进程启动时间和 cgroup 的定位通过实例记录关联。运行 ID 不注入可见的任务输入。复跑可用 `retry_of`、配置、任务和样本引用回查。
- `manifest.json` 保存版本、运行 ID、生命周期、阶段时间和文件角色。`config.resolved.json` 保存解析后的配置。`environment.json` 保存硬件、版本、路径类型和能力矩阵。`inputs.json` 保存任务、目录快照、镜像、验证器和 Replay 的稳定引用。
- 当前归档保存采集器产生的原始样本、终态快照和运行元数据；不生成归一化的 `resource-samples.jsonl`，也不在归档流程中计算资源样本的派生汇总。`validation/` 保存判定和证据。`replay/` 保存样本清单、回放兼容性、命中与失配记录。
- 归档引用使用相对于归档根的路径或稳定标识。迁移或外部分析应保留运行 ID 与输入来源，避免把派生数据误认为原始证据。

## 2. 记录与状态

| 记录 | 最小字段 |
| --- | --- |
| Manifest | `schema_version`, `experiment_id`, `run_id`, `lifecycle`, `created_at_utc`, `clock_anchor`, `instances`, `artifacts`, `coverage`。 |
| Record envelope | 流内 `seq` 从 1 开始单调递增，含 `schema_version`, `run_id`, `instance_id`, `t_mono_ns`, `source`, `source_ref`。整机和父组记录的 `instance_id` 为 null，来源记录设备或组。UTC 对应关系通过 `clock_anchor` 保留。 |
| Event | `event_id`, `kind`, `phase`, `session_id`, `request_id`, `tool_call_id`, `parent_event_id`, `origin_t`, `timing_quality`, `attributes`。只归一化可确定的字段，原生事件始终可回查。 |
| Raw sample | 由采集器按原始格式保存，并与 `result.json`、`runtime-observation.json` 等来源元数据关联。当前不转换为统一的 Resource sample 行。 |
| Usage | `mode`, `model`, `grain`, `request_id` 或 `turn_id`, `raw_usage`, `normalized_usage`, `normalization_version`。请求、轮次和实时增量保留原始粒度。 |
| Result | `execution_status`, `validation_status`, `collection_status`, `replay_status`, `launched`, `exit_code`, `signal`, `flags`, `timing`, `coverage`, `summary`, `errors`。并发时含每实例结果，运行级结论保留其来源。 |

`t_mono_ns` 为相对本次运行锚点的整数纳秒。`origin_t` 保留来源的原始时间、时钟域和精度。事件对齐使用已证明可映射的时钟，否则退到接收时间且标作 `received`。未知的起止值留空。所有数值存储标准整数单位，比例另注明无量纲。

| 状态轴 | 取值与来源 |
| --- | --- |
| `lifecycle` | `created` → `preparing` → `running` → `finalizing` → `sealed`。进程中断后的恢复仍追加记录并封存。 |
| `execution_status` | `not_started`、`completed`、`exited_error`、`launch_error`、`timeout`、`oom_killed`、`cancelled`、`interrupted`、`replay_failed`。明确的取消与超时控制记录优先，随后使用受试退出的 OOM、Replay 失配和普通退出证据。所有次因保留在 `flags` 和原始证据。 |
| `validation_status` | `not_run`、`passed`、`failed`、`error`。CLI 退出为 0 和任务验证通过各自记录。 |
| `collection_status` | `complete`、`partial`、`failed`、`not_started`。各指标另外记覆盖。`complete` 表示配置所需能力及有效期内采样达标。 |
| `replay_status` | `not_applicable`、`recorded`、`matched`、`mismatch`、`error`。`matched` 代表必需响应序列匹配且已消耗。 |
| `availability` | `ok`、`unsupported`、`permission_denied`、`missing`、`partial`。观测到的零用数值 0，无数据用 null，最后有效点单列。 |

`launched` 以受试启动握手为准。环境不合格而未启动的尝试单独计数。已启动测量尝试后来失败仍计入任务成功率分母。

Mini-SWE 的周期数据以原始 `control/samples.raw.jsonl` 保存；运行器也保留 cgroup 起止快照和采集器回执。当前不会把周期快照转换为统一指标行，也不会据此生成资源汇总文件。

## 3. 当前采集数据

运行器目前只保存采集器原始输出、运行状态、时间、覆盖信息及已有来源明确提供的摘要字段。采样点的计数器差值、峰值、跨实例资源对齐和统计汇总不在当前归档流程中计算；需要这些指标时，可在外部分析原始归档，并保留来源运行引用。

## 4. 封存与隐私

1. 输出流增量落盘。封存先完成结果和源文件，再原子写入封存状态与文件清单。
2. 崩溃或中断后，恢复扫描以同一宿主的实际容器标签、进程身份及归属证明确认不再受活跃进程写入。保留所有已落盘数据，追加恢复证据。重跑用新 ID。
3. 公开任务可捕获 Replay 正文。实际项目默认写结构化事件、耗时、用量和脱敏记录。采集模式决定持久化内容，脱敏在写盘前完成。凭据作为运行时引用，密钥、认证头、会话令牌与原始环境变量从归档剥离。
4. 存储失败时尽可能保存最后可靠的状态和已有数据。CLI 报出写入失败与路径。已封存的历史归档由用户单独管理，项目默认保留原始数据和错误。
