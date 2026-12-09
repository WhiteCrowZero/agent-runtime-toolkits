# 实验数据契约

WireMock 的 `provider-usage.json` 保存每次请求的响应状态、末帧用量和服务耗时。计时分别提供请求耗时之和与同一时钟域内的窗口并集，以便识别重叠请求。实时录制数据包含上游与代理耗时，离线回放数据来自本地侧车。ATIF 用量和 Harness 执行耗时仍保留各自来源。

首个对外版本使用 `schema_version: 1`。实现改名或变更单位时，保留旧版读法或提供显式迁移。以移动归档、验证完整性和从旧档重算为兼容性证据。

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
    resource-samples.jsonl
    instances/<instance_id>/
      native-events.jsonl
      stderr.log
      events.jsonl
      resource-samples.jsonl
      model-usage.jsonl
      diagnostics/
    validation/
    replay/
    checksums.sha256
```

- 一个 `experiment_id` 是一个实验组。一次尝试生成独立 `run_id`。实例的标识在运行内唯一。原生会话 ID、容器 ID、PID、进程启动时间和 cgroup 的定位通过实例记录关联。运行 ID 不注入可见的任务输入。复跑可用 `retry_of`、配置摘要、任务摘要和样本摘要回查。
- `manifest.json` 保存版本、运行 ID、生命周期、阶段时间、文件角色及完整性。`config.resolved.json` 保存解析后的配置。`environment.json` 保存硬件、版本、路径类型和能力矩阵。`inputs.json` 保存任务、目录快照、镜像、验证器和 Replay 的稳定引用及摘要。
- 运行根目录的 `resource-samples.jsonl` 保存整机和实验父组数据。各实例目录保存本实例数据。仅在采集档包含对应来源时写入文件，缺失来源登记在清单和结果。`validation/` 保存判定和证据。`replay/` 保存样本清单、回放兼容性、命中与失配记录。
- 归档引用使用相对于归档根的路径，或带摘要的外部材料引用。迁移验收覆盖恢复外部样本和工作区输入。派生报告指向运行 ID 与摘要，输出到独立报告目录。

## 2. 记录与状态

| 记录 | 最小字段 |
| --- | --- |
| Manifest | `schema_version`, `experiment_id`, `run_id`, `lifecycle`, `created_at_utc`, `clock_anchor`, `instances`, `artifacts`, `coverage`。 |
| Record envelope | 流内 `seq` 从 1 开始单调递增，含 `schema_version`, `run_id`, `instance_id`, `t_mono_ns`, `source`, `source_ref`。整机和父组记录的 `instance_id` 为 null，来源记录设备或组。UTC 对应关系通过 `clock_anchor` 保留。 |
| Event | `event_id`, `kind`, `phase`, `session_id`, `request_id`, `tool_call_id`, `parent_event_id`, `origin_t`, `timing_quality`, `attributes`。只归一化可确定的字段，原生事件始终可回查。 |
| Resource sample | `scope`, `scope_id`, `metric`, `value`, `unit`, `availability` 与适用的 `reason`。`scope` 为 `device`、`experiment`、`instance`、`process`、`support`。进程 `scope_id` 包含 PID 和启动时间。 |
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

## 3. 首版关键指标

| 指标 | 来源、单位与汇总 |
| --- | --- |
| `cpu_usage_usec`、`cpu_user_usec`、`cpu_system_usec`、`cpu_throttled_usec`、`cpu_nr_throttled` | cgroup `cpu.stat`。时间为微秒，次数为事件计数。每次运行取同一范围末减首。平均占用核数为任务窗口 CPU 微秒除以窗口微秒。限流计数作为独立指标。 |
| `memory_current_bytes`、`memory_peak_bytes`、`memory_sample_max_bytes`、`memory_anon_bytes`、`memory_file_bytes`、`memory_swap_current_bytes` | 分别来自 `memory.current`、`memory.peak`、窗口采样最大值、`memory.stat` 和 `memory.swap.current`。内核峰与采样峰分别命名并注明范围。新 cgroup 的全生命周期峰包含监督进程，另列任务窗口采样峰。 |
| `memory_oom_events`、`memory_oom_kill_events`、`memory_high_events` | `memory.events` 命名计数的运行增量。用于解释内存失败，实际 OOM 终态由退出状态及同一实例的事件确认。 |
| `pressure_<resource>_<level>_total_usec` | CPU、memory、I/O 的 PSI 按范围保存 `some`/`full` 的累计停顿微秒。同范围取增量并可按窗口时长给比例，注明该计数在当前作用域的定义。 |
| `cgroup_tasks_current`、`cgroup_tasks_peak`、`process_count`、`thread_count`、`process_rss_bytes`、`process_pss_bytes` | cgroup `pids.*` 与 procfs/psutil。任务计数和进程、线程数分列。角色级 CPU 或内存注明按采样聚合的覆盖。共享页会影响 RSS 加总，进程明细与 cgroup 总内存分列。 |
| `io_read_bytes`、`io_write_bytes` | `io.stat`，按设备保存和聚合。页缓存命中、路径与块设备覆盖在校准里注明。 |
| `net_rx_bytes`、`net_tx_bytes` | 容器接口计数，带网络命名空间和接口。按已列明的接口聚合，计数重置另记。主机网络粒度结果按 `device` 归档。 |
| `task_wall_ns`、`model_wait_union_ns`、`tool_wall_union_ns`、`first_response_ns` | 区间按任务窗口剪裁，同类重叠用并集。`first_response_ns` 明确是首包、事件或首个可见内容。端侧模型等待包含传输、排队和推理，模块分解需要独立计时。 |
| `input_tokens`、`output_tokens`、`cache_read_tokens`、`cache_write_tokens`、`reasoning_output_tokens` | 原始供应商字段可追查。依据协议明确缓存、推理字段是否已经包含在总量里。已计入请求级的同一范围轮次汇总只用于核对。真实云端与回放用量独立汇总。 |

同一计数器在运行期间发生重置时，注明重置及区间。优先按可核实的连续区间分段求差，无法恢复的部分标作 `partial`。阶段内 CPU 变化保存匹配窗口与分辨率。重叠模块在共享进程或资源组里的消耗不能自动拆成独占开销。

## 4. 封存与隐私

1. 输出流增量落盘。封存先完成结果和源文件，再生成最终 manifest 的临时文件及内容摘要，发布校验清单后原子切换为封存 manifest。校验列表覆盖 manifest 与受管文件，校验列表本身排除在自身摘要之外。
2. 崩溃或中断后，恢复扫描以同一宿主的实际容器标签、进程身份及归属证明确认不再受活跃进程写入。保留所有已落盘数据，追加恢复证据。重跑用新 ID。
3. 公开任务可捕获 Replay 正文。实际项目默认写结构化事件、耗时、用量和脱敏记录。采集模式决定持久化内容，脱敏在写盘前完成。凭据作为运行时引用，密钥、认证头、会话令牌与原始环境变量从归档剥离。
4. 存储失败时尽可能保存最后可靠的状态和已有数据。CLI 报出写入失败与路径。已封存的历史归档由用户单独管理，项目默认保留原始数据和错误。
