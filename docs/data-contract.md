# 实验数据契约

WireMock 的 `provider-usage.json` 保存每次请求的响应状态、末帧用量和服务耗时。计时分别提供请求耗时之和与同一时钟域内的窗口并集，以便识别重叠请求。实时录制数据包含上游与代理耗时，离线回放数据来自本地侧车。ATIF 用量和 Harness 执行耗时仍保留各自来源。

新运行采用外部 Harness 布局 v4，内部 JSON 和 JSONL 的 schema_version 为 1。此处仅规定新数据，不迁移或补齐旧归档。

## 1. 路径、标识与持久化

实例部分以默认 Mini-SWE 的新运行举例。归档布局版本 `manifest.harness_layout_version = 4` 独立于各数据流的 `schema_version`。其他运行入口按各自契约写入。

```text
runs/<experiment_id>/
  <run_id>/
    manifest.json
    config.resolved.json
    environment.json
    inputs.json
    result.json
    collector.jsonl
    system.jsonl
    instances/<instance_id>/
      native/
        agent-config.resolved.yaml
        trajectory.json
        stdout.log
        stderr.log
      trace/
        events.jsonl
        model-requests.jsonl
        context-snapshots.jsonl
        tool-calls.jsonl
      resources/
        container.json
        host-samples.jsonl
        container-samples.jsonl
        tool-snapshots.jsonl
        cgroup-end.json
        sampler-receipt.json
```

- 一个 `experiment_id` 是一个实验组。一次尝试生成独立 `run_id`。实例的标识在运行内唯一。原生会话 ID、容器 ID、PID、进程启动时间和 cgroup 的定位通过实例记录关联。运行 ID 不注入可见的任务输入。复跑可用 `retry_of`、配置、任务和样本引用回查。
- 新的外部 Harness 归档中，各运行级文件按下表分工。批次计划、独立验证目录和回放资料仅在相应实验中出现。

| 根目录文件 | 职责 |
| --- | --- |
| `manifest.json` | 运行与实例标识、生命周期、时钟锚点、布局版本、文件清单和封存核对用的快照总行数。 |
| `config.resolved.json` | 解析后的实验参数，含 Harness 路径和版本、模型、工作区、镜像名、采样周期、请求的资源预算及原生配置路径。新外部 Harness 运行的 `model_name` 为原始模型 ID，`model` 保存 `name`、`protocol`、`base_url`、每百万 token 的美元估价 `input_per_million` 和 `output_per_million`，以及 `price_source`（`env`、`estimate` 或 `fallback_estimate`）。不保存密钥值。 |
| `environment.json` | 实测主机环境、Docker 引擎与本地镜像身份。 |
| `inputs.json` | 自定义任务存题面与文件验收条件。数据集任务存身份、题面引用和提交类型。 |
| `result.json` | 执行、验收、采集结论和错误，含运行总耗时、资格标记与唯一的 `coverage`。 |

- 归档引用使用相对于归档根的路径或稳定标识。迁移或外部分析应保留运行 ID 与输入来源，避免把派生数据误认为原始证据。

### 外部 Harness 数据集运行与批次

- 新运行的 `inputs.json` 记录 `dataset`、`task_id` 和题面引用 `instruction_source`。`environment.json` 记录任务和采集镜像身份。`config.resolved.json` 中的 `container_cwd` 指向镜像内部，`workspace` 为 null。
- 采集结束后的 `save_submission` 区间不计入 `timing.run_wall_ns`。即使超时或出错，若容器仍可用也会尝试保留部分成果。`submission_status` 取 `saved`、`error` 或 `not_saved`，只读取成功保存的产物。`saved` 允许空补丁或缺少目标文件。
- TB2.1 归档题面和任务 TOML。日志题只导出 `submission/summary.csv`，不重复保存输入日志。其余题沿用 `submission/app.tar`，`build-pmars` 另存 `submission/local-bin.tar`。`headless-terminal` 和 `build-cython-ext` 另存 `submission/site-packages.tar`，来源为 `/usr/local/lib/python3.13/site-packages`。这些文件只代表指定导出范围。
- Lite 的 `task/instance.json` 包含题面、仓库、版本、实例 ID 和 `base_commit`。`submission/baseline.json` 保存干净镜像 HEAD，`submission/model.patch` 是相对此提交的 Git 补丁，包含未被忽略的新文件。运行阶段不加载参考解、测试补丁或评分脚本。
- `execution_status` 描述进程，`harness_exit_status` 另存 Mini 的 `Submitted`、`LimitsExceeded` 等原因或 Pi 适配器的 `Completed`、`LimitsExceeded`、`Error`，缺失时为 null。新数据集归档保持 `validation_status = "not_run"`，不写 `reward`，`flags.measurement_eligible` 保守地为 false。后续分析按运行引用关联评分和采集质量。
- 混合批次使用矩阵的 `experiment_id`。`config.resolved.json.batch` 记录批次、轮次和预热标志，`batches/<batch_id>/attempts.jsonl` 每次追加一行。可用 `reference` 定位归档。批次汇总的 `completed` 是已完成并保存提交的运行数。单题装载失败时可能没有归档引用，错误直接保留在该行。
- 评分脚本只读已封存归档，单独写入 `runs/scores/<experiment_id>/<run_id>/<score_id>/`。历史内联评分归档中的 `validation/`、`reward` 和验收状态保持原样。

## 2. 记录与状态

下表描述通用字段。外部 Harness 的流和文件分工以第 3 节为准。

| 记录 | 最小字段 |
| --- | --- |
| Manifest | `schema_version`, `experiment_id`, `run_id`, `lifecycle`, `created_at_utc`, `clock_anchor`, `instances`, `artifacts`。部分其他入口也写入 `coverage`。 |
| Record envelope | 流内 `seq` 从 1 开始单调递增，含 `schema_version`, `run_id`, `instance_id`, `t_mono_ns`, `source`, `source_ref`。整机和父组记录的 `instance_id` 为 null，来源记录设备或组。UTC 对应关系通过 `clock_anchor` 保留。 |
| Event | `event_id`, `kind`, `phase`, `session_id`, `request_id`, `tool_call_id`, `parent_event_id`, `origin_t`, `timing_quality`, `attributes`。只归一化可确定的字段，原生事件始终可回查。 |
| Raw sample | 由采集器按原始格式保存，并与 `result.json`、`runtime-observation.json` 等来源元数据关联。当前不转换为统一的 Resource sample 行。 |
| Usage | `mode`, `model`, `grain`, `request_id` 或 `turn_id`, `raw_usage`, `normalized_usage`, `normalization_version`。请求、轮次和实时增量保留原始粒度。 |
| Result | `execution_status`, `validation_status`, `collection_status`, `replay_status`, `launched`, `exit_code`, `signal`, `flags`, `timing`, `coverage`, `errors`。部分其他入口含 `summary`。并发时含每实例结果，运行级结论保留其来源。 |

`t_mono_ns` 为相对本次运行锚点的整数纳秒。`origin_t` 保留来源的原始时间、时钟域和精度。事件对齐使用已证明可映射的时钟，否则退到接收时间且标作 `received`。未知的起止值留空。所有数值存储标准整数单位，比例另注明无量纲。

| 状态轴 | 取值与来源 |
| --- | --- |
| `lifecycle` | `created` → `preparing` → `running` → `finalizing` → `sealed`。进程中断后的恢复仍追加记录并封存。 |
| `execution_status` | `not_started`、`completed`、`exited_error`、`launch_error`、`timeout`、`oom_killed`、`cancelled`、`interrupted`、`replay_failed`。明确的取消与超时控制记录优先，随后使用受试退出的 OOM、Replay 失配和普通退出证据。所有次因保留在 `flags` 和原始证据。 |
| `validation_status` | `not_run`、`not_configured`、`passed`、`failed`、`error`。CLI 退出为 0 和任务验证通过各自记录。 |
| `collection_status` | `complete`、`partial`、`failed`、`not_started`。各指标另外记覆盖。`complete` 表示配置所需能力及有效期内采样达标。 |
| `replay_status` | 普通运行 `not_applicable`。模型交互用 `recorded`、`matched`、`mismatch`、`error`。纯工具回放用 `matched`、`mismatch`、`submission_mismatch` 或 `incomplete`。 |
| `availability` | `ok`、`unsupported`、`permission_denied`、`missing`、`partial`。观测到的零用数值 0，无数据用 null，最后有效点单列。 |

各入口按自身启动协议记录 `launched`。外部 Harness 以主机进程创建为准，工具是否放行另查第 5 节的 `released`。环境不合格而未启动的尝试单独计数。已启动测量尝试后来失败仍计入任务成功率分母。

## 3. 当前采集数据

### 外部 Harness

以下约定适用于新生成的 `harness run` 归档。表中路径均相对于 `instances/<instance_id>/`。Harbor 的原生与回放文件继续采用各自的契约。

| 数据 | 来源与范围 |
| --- | --- |
| `native/agent-config.resolved.yaml` | Mini 适配器按运行生成的覆盖配置，含观测类、模型参数、预算和容器设置。Mini 先加载外部源码的 `mini.yaml`，再加载此文件。该文件仅保存项目生成的部分。 |
| `native/trajectory.json` | Mini 的原生轨迹。 |
| `native/agent-config.resolved.json` | Pi 或 OpenHands 的模型配置、容器参数、工作目录和轮次限制。 |
| `native/session.jsonl`、`native/exit.json` | Pi 原生会话，以及适配器记录的状态、原生停止原因、模型轮数和预估费用。异常中断时可能缺失。 |
| `native/events.jsonl`、`native/exit.json` | OpenHands SDK 事件流及退出记录。后者含适配器状态 `status`、SDK 停止原因 `reason`、模型轮数 `turns` 和可用时的累计费用 `cost`（美元）。SDK 的 `finish` 不产生容器工具快照。 |
| `native/stdout.log`、`native/stderr.log` | 进程的标准输出和错误输出，供诊断。原生文件可能包含相交内容，分析时不将其另计为调用。 |
| `resources/container.json` | 容器 ID、初始 PID、目标与采集器 cgroup 路径和一次实读的 `limits`。 |
| `resources/host-samples.jsonl` | psutil 从启动进程向下遍历当时仍能观察到的后代。外部 Harness 使用 `scope=harness_host_process_tree`，按 `pid` 和 `create_time_s` 识别进程。Mini 的样本包含 uv、Python 和可见的 Docker CLI 子进程。 |
| `resources/container-samples.jsonl` | 任务容器 cgroup 周期样本，采集器在组外。标准档默认 200 ms 核心计数，2 秒一次完整明细。 |
| `resources/tool-snapshots.jsonl` | 同一常驻采集器按请求另取的原始快照。引用由工具记录给出，独立于周期样本计数。 |
| `resources/cgroup-end.json` | Harness 退出后、清理任务容器前独立读取的动态终态。读不到时不生成。 |
| `resources/cgroup-start.json` | 仅在周期启动失败、按需补采起点成功时生成。 |
| `resources/sampler-receipt.json` | 常驻采集器的实际样本数 `samples`、停止原因 `stop_reason`、CPU 时间和峰值 RSS。 |
| `trace/events.jsonl` | 运行器、项目侧观测插件和 Docker 实际执行区间，统一记录时间、状态和错误，按起点排序。只有终点时使用终点排序。 |
| `trace/model-requests.jsonl` | 每次进入模型客户端的尝试，记录模型、尝试序号、响应标识和可用的 Token 用量，保留失败尝试。 |
| `trace/context-snapshots.jsonl` | 每次请求前已准备好的消息列表的大小、角色构成和当时轨迹大小。用量通过请求 ID 查询。 |
| `trace/tool-calls.jsonl` | 每次进入工具执行接口的调用，记录命令和结果大小、环境返回码、格式化回执、截断、快照等待及关联键。 |

**固定预算。** `config.resolved.json.resources` 记录请求值。启动时在任务容器的 cgroup 读取一次 `cpu.max`、`memory.max`、`memory.swap.max`、`pids.max`，把内核原文与可用性写入 `resources/container.json` 的 `limits`，核对结果放在 `result.json` 的 `coverage.limits_verified`。之后的周期、工具和结束采样均跳过这四项。运行中外部调整限额不会被跟踪。`memory.peak`、`pids.peak` 等动态高水位仍按时间采集。

**起止引用。** 查看 `result.json` 中的 `coverage`。通常 `cgroup_start_source=first_periodic_sample`，`cgroup_start_line=1`。独立补采的起点或独立采到的终态标为 `on_demand`。终态不可读时，`cgroup_end_source=last_periodic_sample` 和 `cgroup_end_line` 引用最后一条有效周期记录，采集标为部分完成。无可用读数时来源与行号留空。引用均指向 `resources/container-samples.jsonl`，不复制样本。数值相等的独立读数仍各自保留。

**快速关联。** 多个运行一起分析时，先按 `run_id` 和 `instance_id` 分组，再按下列键关联。工具 ID 可重复，同一次执行的稳定标识为 `event_id`。

| 从工具调用行出发 | 对应数据 |
| --- | --- |
| `event_id` | `trace/events.jsonl` 的 `event_id` 和工具快照的 `tool_event_id` |
| `dispatch_event_id`、`docker_exec_id`、`observation_event_id` | 分别关联 `trace/events.jsonl` 的调度、Docker 执行和回执格式化区间。关联失败时可缺失 |
| `docker_exec_expected`、`docker_exec_ids` | Pi 记录实际发起的 exec 次数。仅一次时沿用 `docker_exec_id`。零次或多次时，数量吻合且各执行区间均唯一归属于该工具才写入 ID 数组。一次 edit 通常包含读和写两个区间。 |
| `request_id` | 同一次模型请求及其上下文，可进一步按 `turn_id` 组合重试 |
| `before_snapshot_id`、`after_snapshot_id` | `resources/tool-snapshots.jsonl` 的 `snapshot_id`，分别对应 `boundary=before`、`after` |
| `periodic_sample_lines` | `resources/container-samples.jsonl` 中从 1 起算的行号 |

**工具快照流。** 一行对应一次快照，外层含 `seq`、运行和实例 ID、快照 ID、关联的工具事件、调用、轮次、请求和边界。完整原始对象保留在 `snapshot`，例如 `snapshot.files["memory.current"].text`。按 `snapshot.t_mono_ns` 及快照 ID 排序。以关联键为准，行的相邻关系不能证明配对。无工具时该流为空。未收到回执的调用对应 ID 为 null，迟到且无法关联的快照保留原值，关联字段为 null。

运行中的 `control/` 用于采集同步。每次请求仍通过单文件原子发布确认。整机、主机、容器周期采样和工具快照均以未压缩的 JSONL 保存，行号直接对应文件中的行序。封存前核对快照集合、原始内容、关联键与顺序，再发布 JSONL 并清理已经核对的临时文件。快照核对失败时保留单文件，标记采集不完整。异常中断时检查 `control/` 以及 `coverage.trace.issues`。正常封存的 `manifest.tool_snapshot_count` 含未关联记录。封存前和 CLI `verify` 均检查明细与时间线的对应关系、快照行数、顺序和工具引用，原始内容的逐条比对只在封存前执行。

**主机内存。** 所有值以字节保存。保留 `rss_bytes`，从 Linux `/proc/<pid>/status` 取 `rss_anon_bytes`、`rss_file_bytes`、`rss_shmem_bytes`。从 `smaps_rollup` 取 `pss_bytes`，以 Private_Clean、Private_Dirty 和可用的 Private_Hugetlb 之和计算 `uss_bytes`。`swap_bytes` 优先取 rollup 的 Swap，缺少时使用 status 的 VmSwap，`swap_source` 区分口径。无法读取的项为 null，`memory_availability` 按来源标明原因。进程退出或权限不足时保留可读项。读取并非原子操作，`read_duration_ns` 记录遍历时间。RSS 包含共享页，容器限制仅约束任务容器，主机和容器分别分析。

**时钟与层级。** 四条 trace 流的 `seq` 各自从 1 开始。三张明细表的 `event_id` 分别对应时间线中的 `model_request`、`context_measure`、`tool_execute`，各自一一对应。仅 `events.jsonl` 中的区间使用 `phase`、`status`、`start_mono_ns`、`end_mono_ns`、`duration_ns`，字段直接放在行内。时间相对 manifest 的时钟锚点，`origin_t` 保留原始时钟与时间。`parent_event_id` 表示嵌套调用或唯一匹配的 Docker 执行，其他关联使用 `turn_id`、`request_id`、`tool_call_id`。主机和插件采用主机单调时钟。Docker 事件使用守护端 UTC 与锚点之差，标为 `utc_mapped`。时钟偏差可能造成错配或漏配，关联只能作为时间证据。原始样本的 `t_mono_ns` 保持各自时钟域的原值，跨域比较用 `t_utc_ns`。未闭合区间的未知端点和耗时留空。嵌套区间有重叠，不能直接相加。

**模型与上下文。** 默认 Mini 配置记录 `model_init`、`container_start`、`wait_for_sampler`、`model_turn`、`context_prepare`、`context_measure`、`model_request`、`parse_actions`、`tool_dispatch`、`tool_execute` 与 `format_observations`。运行器还记录进程启动、采集器启动、放行、终态快照、容器清理与独立验收等区间。`model_turn` 包含 Mini 的重试退避和解析，`request_id` 为轮次和尝试序号组合，`attempt` 从 1 开始。`model_request` 计量 LiteLLM 调用的端侧耗时。SDK 内部重试、网络首字节、首 Token 和服务端推理时间没有独立观测。可用时保留服务方请求 ID、响应 ID、输入、输出、总量、缓存及推理 Token。费用在成功的模型轮次上记录。

`context_bytes` 为传给客户端的 messages 按紧凑 UTF-8 JSON 计算的字节数，包含列表括号及分隔符。`message_count_by_role` 和 `message_bytes_by_role` 分角色统计消息数与消息对象字节数，后者不含列表开销。不含客户端额外的工具定义和 HTTP 头。请求 Token 用量来自响应，两种度量独立。`trajectory_bytes_at_request` 为当时已落盘的轨迹文件大小。上下文测量本身单独计时，`context_measure` 包含为计量所做的序列化，不能当成模型客户端的序列化耗时。

**工具。** `tool_dispatch` 包含同步请求前后快照的等待时间，`before_wait_ns` 和 `after_wait_ns` 单列。常驻采集器在两次周期采样间约每 5 ms 检查请求，Pi 和 OpenHands 的等待上限取 100 ms 与采样周期的较大值，其他插件默认 100 ms，失败留空并继续任务。`tool_execute` 包含 Docker CLI 和 Mini 的环境调用，排除上述快照等待。`docker_exec` 来自隔离容器的 exec_start / exec_die 实时订阅，只在时间窗唯一包含且无歧义时关联。Bash 中的多个子命令共用一次 exec。各项耗时包含对应观察边界内的开销。

- `returncode` 是环境执行结果，Docker 的返回码取关联的 `docker_exec` 事件的 `returncode`，`observation_returncode` 为消息占位或回执。Mini 正常提交标为 `submitted`，其观察占位值 -1 单独保留。失败、超时与提交分开计算。只有模型提出的动作可在 `parse_actions.tool_call_ids` 中核对，未进入执行接口的动作不产生虚构的执行区间。无法关联到调用的格式化回执保留在 `format_observations.unmatched_observations`。
- `command_bytes` 仅表示命令文本。文件操作留空。`argument_bytes` 按紧凑 UTF-8 JSON 计工具参数。`combined_output_bytes` 是各执行步骤输出字节数之和，具体口径见第 9 节。`observation_bytes` 计框架回执。仅在能核实截断量时记录 `elided_bytes`。回执包含包装、转义或提示，不能用两个大小之差推算丢弃量。
- 通过 `before_snapshot_id`、`after_snapshot_id` 取到的原始快照可用于离线计算容器窗口内的 CPU、I/O 等计数差。期间如有其他工作也会计入。`memory.peak` 为容器累计高水位，不可用两次峰值之差代表单个工具的峰值。`periodic_sample_lines` 以 1 为首行，按 UTC 关联落在执行区间的周期点。`samples_with_extra_process` 统计看到容器初始 PID 以外进程的样本数，无法证明该进程属于指定命令。

**质量。** `result.json` 的 `coverage.trace` 分开报告主机样本、完整内存记录与跳过数、模型轮次与请求、上下文、解析动作与执行次数、快照对数、周期命中、Docker exec 及匹配数。`issues` 记录不完整区间、采集失败等问题，存在问题时整体采集标为 partial。周期覆盖率仍仅描述周期采样。成功退出、独立验收和采集质量各自记录。原有采集器回执只统计常驻 cgroup 采集进程，不含观察插件、主机采样线程或 Docker 订阅的全部成本。当前没有通用资源汇总或跨实例对齐报告。

**流式请求与中断。** Pi 和 OpenHands 的 `turn_id` 表示逻辑轮次，`request_id` 为“轮次.尝试序号”。每次请求独立关联上下文、状态和响应。首个有效增量立即落盘，持续接收时最多每秒另存一次进展，结束时更新最终值。`last_content_ns` 与 `first_content_ns` 都是相对该次请求的时差。强制截停时只知道最后落盘的进展。运行器对未闭合的模型轮次和请求标记 `status=interrupted`、`timing_quality=runner_cutoff`，`end_mono_ns` 为本地监督结束时间。真实 `origin_t.end_ns` 和 `duration_ns` 留空，不参与阶段耗时并集。请求的 `stop_reason` 标明中断原因，`coverage.trace.interrupted_model_requests` 单独计数，整次采集保留 `partial`。正常收到 SDK 终态的请求保留其原始结果。

**Pi 观测边界。** 主机采样覆盖 Node.js 和可见的 Docker CLI 子进程。模型请求区间从 SDK 的 `onPayload` 到助手消息结束，包含流式接收与解析。上下文大小取请求的 `messages` 或 Responses 的 `input` 数组。工具区间从 Pi 的执行开始事件完成前快照后，到执行结束事件请求后快照前。文件工具用 `argument_bytes` 统计参数 JSON，Bash 另用 `command_bytes` 统计命令字符串，`observation_bytes` 统计工具结果的内容块数组。涉及多个 exec 时 `returncode` 取最后一次的返回码，逐次结果见 Docker 事件。`docker_exec_matched` 统计关联成功的 Docker 执行数，可能大于工具数。

### eBPF 内核事件

外部 Harness 布局 v4 新增可选流 `instances/<instance_id>/resources/ebpf.jsonl` 和运行级 `result.json.coverage.ebpf`。旧归档无需迁移。仅在 standard、diagnostic 下尝试挂载。放行前核对同一启动内核、任务 PID 和 cgroup 路径，以本地目录 inode 取得 cgroup ID。启动时登记可见的 Harness 进程树线程及容器初始 PID，跟踪新派生线程和在目标组中执行的程序。启动前已结束的进程、登记期间的竞争、跨组迁移、未登记的受害线程可能漏记。容器侧包括部分 runc 初始化工作。

每行含 `kind`、`scope`（host 为 Harness 树，container 为任务组）、宿主机命名空间的 `pid`（TGID）、`tid` 和主机绝对单调时间 `t_mono_ns`。与 manifest 的时钟锚点相减后可与 trace 对齐。进程名 `comm`、父进程 `ppid` 仅在可用时提供。不要把同一 PID 的所有记录视作同一生命周期，也不要仅凭时间重叠判定工具归属。

| kind | 含义 |
|---|---|
| fork / exec / exit | 创建、程序执行、退出。创建和退出包括线程，exec 可能复用进程。 |
| oom | mark_victim 标出的已跟踪受害者。单个子进程被选中与任务容器整体退出分别判断。 |
| direct_reclaim / memcg_reclaim | 同线程、同类型开始到结束的 `duration_ns` 和内核返回的回收页数 `pages`。时间戳为结束附近。只覆盖这两类同步回收，区间可能重叠。 |
| exit / wait | 分别在退出或窗口关闭时一次性输出该线程的 `wait_count`、`wait_ns`、`wait_max_ns`。从唤醒、新任务就绪或仍可运行的切出到下次切入。排除未完成等待。汇总时刻无法定位每次等待。 |

回执的 status 为 complete、partial、unavailable 或 disabled。缺文件或未采集不能解释为零次。可用字段包括 `reason`、`cgroup_id`、`probes`、`window_start_ns`、`window_end_ns`、`rows`、`counts`、`written_bytes`、`lost`、`reader_cpu_us`、`reader_peak_rss_bytes`。窗口为探针就绪到读取器收到停止信号的主机单调时间，边界附近可能包含挂载、卸载期间的事件。lost 汇总已发现的输出丢失、状态表写入失败和回收配对异常。complete 表示读取器正常结束且没有报告丢失。仍可能漏掉部分内核活动。读取器 CPU 和峰值 RSS 不包含全部内核成本。此可选源独立于基础 collection_status 和周期覆盖率。完整流校验事件字段、计数、长度及窗口。

## 4. 封存与隐私

1. 输出流增量落盘。封存先完成结果和源文件，再原子写入封存状态与文件清单。
2. 崩溃或中断后，恢复扫描以同一宿主的实际容器标签、进程身份及归属证明确认不再受活跃进程写入。保留所有已落盘数据，追加恢复证据。重跑用新 ID。
3. 新运行目录和临时运行目录默认权限为 0700。标准档和诊断档的插件会记录执行参数、必要环境差异和可能含文件内容的 stdin。封存时遮蔽已知模型密钥和临时代理令牌，检查 Base64 解码后的 stdin。脱敏影响执行参数时禁用回放。命令、任务文件、日志及临时数据仍可能包含其他敏感信息。请仅采集允许留存的任务，勿向外分发未经审查的归档。
4. 存储失败时尽可能保存最后可靠的状态和已有数据。CLI 报出写入失败与路径。已封存的历史归档由用户单独管理，项目默认保留原始数据和错误。

## 5. 外部 Harness 放行与测量窗口（增量字段）

`launched` 表示已创建主机进程。新归档的 `released` 表示运行器已核实唯一容器、PID、有效基线和四项实读限额，并创建放行标记。未放行时禁止导出提交，进程退出码为零也不能判为完成。准备失败记为 `launch_error`，超时和取消仍独立分类。旧档缺少该字段时是否放行未知。起止快照要求单调和 UTC 时间戳，并检查 `cpu.stat`、`memory.current`、`memory.events` 和 `pids.current` 均可读且非空。起点失败则独立补采，终态失败则退回最后有效周期点并标为部分采集。周期采样失败但独立补采成功且核验通过时允许放行，采集结果为 `partial`。

`config.resolved.json.resource_scope=task_container` 描述限额范围。主机树与容器读数分别保存。相对于 manifest 单调时钟锚点，`timing.launch_mono_ns`、`release_mono_ns`、`end_mono_ns` 分别标记进程创建后、放行后和监督结束，缺失阶段为 null。`run_wall_ns` 保留原有起点，从配置生成后的 Docker 检查前（`start_mono_ns`）计到监督结束，配置生成失败时从准备开始计时，不含终态采集、导出、回收、封存和评分。比较不同版本时优先按相同事件区间对齐。任务容器已停止且 Docker 明确报告 OOMKilled 时记录 `flags.task_oom_killed`，超时、取消优先。主机退出码不能单独证明 OOM。

`coverage.measurement_sample_count` 只计截至监督结束 UTC（`timing.end_utc_ns`）的有效周期点，回执中的 `samples` 包含停止前全部写入。按有效点数与预期点数计算覆盖率，终态回退仍引用完整流中的最后有效行。`max_periodic_gap_ns` 表示窗口内相邻周期点的最大单调时间差，不足两点为 null。落盘有效行数与回执不符、周期时钟倒退、间隙超过三个周期、核心 CPU、内存或进程计数不可用均在 `coverage.trace.issues` 标记，不能判为完整。跨时钟域按 UTC 对齐，仍受时钟偏差影响。未能确认写入者停止时不封存活跃文件。

Pi 和 OpenHands 的 `config.resolved.json` 记录 `network`、`max_retries` 和生效预算，步数或费用为 null 表示没有该限制。`environment.json.verified_network` 记录放行前实际核对的 Docker 网络模式，未核对时为 null。新归档从 `config.resolved.json.budget_sources` 查看 CPU、内存、swap 和 PID 限制分别来自工作负载或 Harness。`streaming` 表示当前桥接器的流式配置。`coverage.trace.runner_phases` 列出实际记录的运行器阶段。缺少放行事件、已完成运行缺原生产物、主机记录损坏或观测不到模型请求时会标记问题。损坏的主机行原样保留，有效行仍参与统计。模型提出的动作数与实际工具次数允许不同，例如 OpenHands 的 finish 不启动容器命令。

## 6. 多 Harness 矩阵与评分

矩阵 v2 的单元记录 `capabilities`，包括环境能力和模型、工具插桩声明。批次的 `plan.json` 中，`cells` 保存单元配置，`attempts` 按 `cell` 引用，`seq` 在批次内唯一，`round` 从 1 开始。`skipped` 单列不满足环境能力的组合。加载失败的题保留单元和尝试记录。计划不保存密钥。`config.resolved.json.batch` 保存批次和尝试身份。运行结果另查 `attempts.jsonl` 的 `reference`，用同一批次的 `seq` 关联。

`inputs.json` 记录 `submission_type` 和 `scorer`。TB2.1 日志题使用 `summary_csv` 和 `tb21_log_summary`，首批其余 19 题使用 `app_tar` 和 `tb21_workspace`。Lite 为 `git_patch` 和 `swe_lite`。评分按数据集、题号和提交类型选择脚本，归档的 `scorer` 仅供追溯。评分器检查封存状态、提交状态和必需文件在 `manifest.artifacts` 与磁盘中是否齐全。缺少必需文件时不评分，也不搜索主机工作区。

[独立评分](../scoring/README.md)在 `<数据根>/scores/<experiment_id>/<run_id>/<score_id>/` 写入报告。评分成功执行时 `passed/failed` 对应 1/0，`unsupported`、`not_saved` 和 `error` 均无 reward。工作区评分的 `report.json` 另存题号、镜像、输入文件、时限和测试摘要，原题明细在 `ctrf.json`。

## 7. 外部 Harness 的采集会话

以下为 v4 布局。整机样本和采集器回执放在运行根目录。多 Harness 矩阵串行执行，每次尝试独立封存。Harbor 并发、回放与采集协议单独保留。

| 文件或字段 | 口径 |
|---|---|
| `config.resolved.json.collection_profile`、`observe_plugin` | 请求档位及实际插件开关。默认 standard，间隔取 Harness TOML。off 保留容器放行核验、独立起止快照、运行器事件和原生产物，作为无常驻采样参照。basic 增加整机和容器周期采样。standard 再增加进程树、Docker 事件、模型与工具观测。diagnostic 再取逐核时钟计数和进程 I/O。显式关闭插件用于扰动对照。 |
| `system.jsonl` | 每行带 `run_id`、`seq`、主机单调时钟和 UTC 纳秒、读取耗时。作用域为运行器可见的 Linux 主机或来宾。CPU 为 /proc/stat 累计 ticks，内存单位为字节，交换计数为页。PSI 平均值为百分比、total 为微秒。磁盘按设备保留读写字节，网络按接口保留收发字节。分区与磁盘不可直接相加。频率 kHz，温度毫摄氏度。不可读时字段为 null，`unavailable` 记录原因。 |
| `collector.jsonl` | 每个已启用的周期来源和 Docker 订阅各一条回执，off 为空文件。主机与整机线程记录线程 CPU 纳秒。Docker 事件只计订阅读取线程。容器读取器记录自身进程 CPU 和峰值 RSS。线程共用地址空间，独占 RSS 留空。写入字节为采集文件逻辑大小，未计临时请求、归档重排或文件系统放大。回执的生命周期可延伸至收尾。 |
| `result.json.coverage.collection` | `required/available/missing` 表示档位要求和来源可用性。`receipts` 用来源名称索引根目录 `collector.jsonl` 的行号，从 1 开始。插件质量在 `coverage.trace`。 |
| `resources/host-samples.jsonl`、`resources/container-samples.jsonl` | 主机进程用 PID 和创建时间识别，按启动进程树标为 Harness。容器使用 daemon PID、start_ticks 和容器元数据中的 cgroup，容器初始进程标为 Environment，其他成员标为 Tool，纯工具回放的主机进程树标为 Replay。角色描述归属范围，不能定位到具体命令。PID 命名空间和诊断 I/O 不可读时保留原因。容器成员读取失败或 PID 被复用时留在 skipped_processes。process_count 和 thread_count 分别来自 cgroup.procs 和 cgroup.threads，pids.current 独立保留。 |
| `collector.jsonl` 中的 container 行 | `sampled_memory_max_bytes` 是周期点中的 memory.current 最大值，`kernel_memory_peak_bytes` 是测量窗口内读到的内核历史高水位。终态独立快照仍可回查。容器网络计数属于对应网络命名空间。 |
| `manifest.artifacts` | 保存文件相对路径。新归档不保存本地文件内容摘要。`verify` 检查清单、文件存在性和适用的采集结构，忽略历史摘要。 |

标准档的快速计数使用 `collection_interval_ms`，默认 200 ms。主机进程树与整机按 `max(2000, collection_interval_ms)` 毫秒独立采集，回执的 `requested_interval_ms` 及覆盖率按各自周期计算。标准档在已核验委派叶组内只检查该组成员的父子关系与创建时间，避免扫描全机。该树不含移出组的后代和已脱离父子关系的进程，独立组计数仍覆盖留在组中的孤儿。根进程组改变、嵌套或不可读时保留回退证据。diagnostic 保持全频进程和系统明细。

容器标准档首点及每约 2 秒为 `sample_kind=full`，详细周期取主机明细周期，在首个到期采样点读取。其余点为 `core`，保留 cpu.stat、memory.current、memory.events、memory.peak、pids.current、cgroup.procs。core 的 process_detail 为 false，空 processes 数组代表未遍历，工具窗口有额外进程的样本数从成员 PID 列表判断。按计划略过的字段在 sample_fields 中记录 not_scheduled。容器回执的 sample_kinds、detail_interval_ms、detail_expected、detail_coverage 分别记录分档点数、明细周期、期望明细点数和明细覆盖率。工具前后及终态仍独立读完整快照。首点立即刷新，其后约每 5 秒及正常结束时刷新。

外部 Harness 和纯工具回放的主机样本用 `discovery.method` 记录当前点的发现方式。取值为 `delegated_leaf`（独立叶组内核验亲缘）、`cgroup_and_new_pids`（候选进程筛选）、`global`（回退到全机扫描）或 `failed`（后代发现失败）。旧归档还可能出现 `global_audit`（同步复查）。`fallback` 说明回退或失败原因。成功回退本身不计入进程跳过。主机回执中 `discovery_methods` 和 `discovery_fallbacks` 按测量窗口内的样本点汇总。

后台复查的提交点标记 `discovery.audit_started=true`，实际合并候选的点标记 `discovery.audit_applied=true`。`reaudit=outside_membership` 表示发现新的组外后代，待当前复查结束后尽早再查。主机回执的 `global_audit` 记录整个采集期间的执行次数 `count`、失败次数 `failures`、线程 CPU 时间 `cpu_ns`、累计耗时 `duration_ns` 与最长耗时 `max_duration_ns`。主机 `collector_cpu_ns` 已包含后台复查 CPU 时间，不重复累加。

终态由常驻采集器另行读取时，`cgroup-end.json` 标记 `reader=periodic_reader`。此时其中的 `collector_cpu_ns` 是终态读取增量，已包含在容器采集回执中，峰值 RSS 为该读取进程全程高水位。`terminal_snapshot` 区间包括停止请求、等待回执、容器状态复核及必要的独立补采。独立读取器回退路径和 `on_demand` 来源语义保持不变。

周期回执的 `samples` 计文件中所有点，`measured` 限于闭区间 `window_start_ns` 到 `window_end_ns`。整机和主机进程树用采样启动至监督结束的主机单调时钟，容器用首个快照至监督结束的 UTC。期望点数为区间长度除以周期向下取整，至少 1，覆盖率上限 1。记录平均与最大间隔、首尾空窗、读取耗时。无点、覆盖低于 95%、时钟倒序或空窗超过三个周期会标记问题。

- `sample_fields` 按窗口内样本计，`process_fields` 按可见进程记录计，遍历失败另列 `skipped_processes`。`coverage.trace.field_quality` 按模型请求、上下文和工具执行分别计数。每组的 `expected` 等于每个字段的 `valid` 加各种 `missing` 原因的次数。0 是有效观测。未启用、文件缺失、权限不足、无下一次请求等分开报告。对完整运行，`verify` 从原流重算这些计数。整体 complete 不能代替单个字段的可用性检查。
- 整机另含 `reclaim` 的累计缺页、回收、重取与 OOM 计数和 `zram` 的压缩前、压缩后及实际占用字节。`runner_process`、`docker_events_process` 记录进程累计 CPU 微秒、RSS、读写字节。Runner 包含采样线程和回环代理，线程 CPU 不可重复相加。`result.runner.cpu_through_supervision_ns` 从构造尝试到监督结束。`replay/receipt.json` 的 `proxy_thread_cpu_ns` 仅计代理线程。
- `coverage.runner_daemon_kernel` 记录运行器和容器读取器可见的 boot ID 比较结果，取 same_boot、different_boot 或 unknown。该信号不能证明容器与主机共享 PID、cgroup 或内存视图。`clock_anchor.read_span_ns` 是取 UTC 前后的单调时钟读数差，锚点取中点。它不包含跨机器时钟误差。
- 进程树保留用户态与内核态 CPU、缺页和上下文切换。插桩的 `events.process_delta` 是当前进程的区间增量，CPU 用微秒，缺页与切换用次数。包含同期其他线程，不含子进程。`process_rss_start_bytes` 和 `process_rss_end_bytes` 记录同一进程在开始和结束边界的 RSS。短阶段无周期点时可查这两个近似读数。它们含共享页，不能当作进程树 PSS、区间内峰值或精确分配量。SDK 导入、会话就绪、轨迹写入仅在实际可观测处插桩。Pi 和 OpenHands 的动作解析只覆盖 SDK 暴露的回调或读取阶段。
- `events.sampled_tree` 与 `coverage.trace.memory_windows` 按主机 PSS/USS 给出完整点数、首尾、峰值时刻和变化量。窗口包括启动至放行、放行后、放行至首请求以及工具结束至下次执行、请求或退出。仅读取全过程在窗口内且没有跳过进程的完整样本。零点无峰值，单点无变化量，不插值。工具后的窗口可能包含其他框架工作，不能直接认定为泄漏。
- 用量以单次请求为单位，输入包含已计入的缓存读写，输出包含推理 token，不能再加一次。Pi 的 SDK 会将未报告的用量补零，标准表将这些无法区分的零保留为 null 并注明 `sdk_zero_or_missing`，原生账本保留 SDK 值。费用按 `model_turn` 取一次。
- `next_context_event_id` 指向执行结束后的首个已准备上下文，`to_next_context_ns` 为等待时间。仅当工具 ID 与其中的工具消息唯一对应时，记录 `next_context_bytes`。这是对应 content 的字节数，不能等同于原始输出保留比例。

每条时间线保留 `phase`，新增 `common_phase`。模型请求耗时包括端侧等待，`first_content_ns` 是 Pi 或 OpenHands 从准备请求至 SDK 首个非空文本、思考或工具增量的时差，类型在 `first_content_event`。非流式和缺事件留空。用量和缓存的来源在 `usage_source/cache_source`。上下文的 `tool_definition_bytes` 独立计算。Docker 时间按 UTC 映射，跨时钟误差未知时 `clock_mapping_error_ns` 为 null。工具按唯一包含关系和预期次数关联 exec。阶段按原始名称计算闭合区间并集 `phase_union_ns`。不同阶段仍可重叠。插件的 `context_measure` 与 `plugin_snapshot_wait_ns` 分别反映上下文计量与等待快照的开销。

## 8. 固定模型响应

`config.resolved.json.model_session` 标明 online、record 或 replay。record 显式启用，适用于允许留存模型输出的公开任务。`replay/chat.json` 保存实际镜像 ID、Harness 版本、协议、模型、顺序请求摘要、响应正文和相对发送时间。请求按解析后的完整 JSON 排序键、紧凑编码并取 SHA-256，消息顺序、工具输出和流式参数都参与匹配。录制与回放不扫描工作区内容。复现实验时请使用相同的初始工作区。

`replay/receipt.json` 包含输入来源、匹配版本、时间策略、实际请求数、命中数、期望数、上游请求数及失败原因。OpenHands 在录制与回放时以录制引用生成相同的会话 UUID，固定 SDK 自动发送的 prompt_cache_key。在线模式沿用 SDK 的默认会话生成方式。回放只从本地返回记录，首个失配后拒绝后续请求。所有记录均消耗才可标记 matched。SSE 按行保存，要求结束原因和 [DONE]，普通响应按整体保存。recorded 策略按录制时的相对到达时间发出各行或整包，immediate 立即发送。该计时不代表服务端生成时间。旧 Harbor 录制继续由原引擎处理，缺少严格匹配版本的旧记录不进入本流程。

## 9. 纯工具回放

`coverage.trace.tool_replay` 给出资格和拒绝原因。入口只接受本地可信且已封存的 v4 完整运行，要求标准或诊断采集、插件开启、真实执行与 Docker 事件一一核对、子步骤完整且无并发歧义。数据集任务需要已保存的提交和按镜像恢复的初态。自定义文件验收要求空工作区起步且源验证通过。缺少动作、输入被脱敏、超时中断或外部状态无法重建时不放行。

`trace/tool-calls.jsonl` 的 `exec_steps` 按实际执行顺序保存 argv、cwd、环境差异、可用的超时、stdin、退出码和输出证据。Pi 用 `split` 分别记录 stdout 与 stderr 的字节数与 SHA-256，`stdin_b64` 为 null 表示没有输入，写文件时保存具体内容。Mini 的 `merged_text` 在 SDK 解码及换行归一化后比较。OpenHands 的 `merged` 在截断前按合流原始字节比较。Pi 的 edit 通常有两步。未执行的提议和 SDK 的结束动作不补造步骤。

`art replay-tools <experiment_id>/<run_id>` 创建新断网容器，在原镜像 ID 和任务预算下按序执行，不加载模型配置、代理或 SDK。新归档的 `config.resolved.json.tool_source` 指向来源。查 `instances/tool-worker/native/tool-receipt.json` 的匹配调用数、执行数和首个分歧事件、步骤、字段。首个工具输出或返回码失配时停止。数据集要求提交保存成功，回放不比较两份提交文件的内容。自定义任务仍按预期文件验收。用 `result.replay_status` 判定最终匹配。数据集正确性仍需独立评分。回放不恢复服务状态、时间、随机源或宿主文件，摘要仅校验一致性，不能证明来源可信。

## 10. Harness 独立记账（可选）

外部 Harness TOML 可增加下表。仅 parent 必填，省略限额时仍单独记账。父目录须已向运行用户委派 cgroup v2 权限并启用相应控制器。框架不修改父组，无法建立或核验时停止启动。

```toml
[harness_cgroup]
parent = "/sys/fs/cgroup/delegated"
memory_mib = 256
swap_mib = 0
cpu_millis = 500
pids_max = 128
```

每次在父组下新建独立子组，启动器先入组再 exec，运行器看到 PID 已入组才开始采样，记录 joined_mono_ns，放行前再次核验 PID。原 resources 只约束任务容器。result.json 的 coverage.harness_resources 记录请求、子组读回值、起止计数、缺失原因、OOM kill 计数及清理失败 errno。更严格的祖先限额仍生效。组内包含继承该组的后代，不能据此区分进程内工具与本体。未配置时 scope=process_tree，verified=false。若仍有成员导致删除失败，保留路径且不判完整。

## 11. 轻量采样

外部 Harness 的 light 和 standard 档在 resources/light.jsonl 记录单调时间、读取耗时、累计 cpu_us。已委派 cgroup 时记录 memory_current_bytes，否则仅记录根进程 RSS、PID 与 start_ticks。两种作用域独立，样本最大值不等于内核高水位。collector.jsonl 中 light 回执记录范围、完整度、最大间隙、采样线程 CPU 和写入量。verify 对完整归档重算。light 不启动标准档的进程树、整机、容器周期、Docker 事件、eBPF 或 SDK 插件，旧执行器仍保留容器限额及起止核验。standard 同时写快速计数与明细，生命周期、工具流程和上下文内存分析使用快速计数。事件的 sampled_tree 单独保留完整 PSS/USS 点。

独立采集入口以新目录保存 light.jsonl 和 report.json，不加载实验器或 Docker。interval-ms=0 仅保留运行器基线，非零默认 200。观察进程的峰值 RSS 和 CPU 含 Python 运行器，sampler_cpu_ns 是其子集。短命根进程可能没有有效点，缺失峰值保持 null。报告不保存命令和参数。

## 12. 生命周期与连续任务

coverage.trace.lifecycle 自动分析已有启动和放行窗口。没有显式 idle 和 episode 时不把模型等待、进程退出或任务容器放行当作空闲或会话结束。独立读取器可使用同机原生轨迹转换出的区间，离线运行

```bash
.venv/bin/python -m agent_runtime_toolkits.collectors.analyze --samples /tmp/art-native/light.jsonl --events /tmp/spans.jsonl
```

每行一个对象，phase 取 initialize、ready、session、idle、episode、session_destroy、shutdown 等，start_mono_ns 与 end_mono_ns 是同机单调时钟纳秒。每个运行实例单独分析，session_id 和 episode_id 用于区分会话和任务。示例中的时间仅示意。若事件已相对归档时间原点换算，传入 --anchor-ns 对样本减去同一原点。

```jsonl
{"phase":"idle","session_id":"s1","start_mono_ns":100,"end_mono_ns":200}
{"phase":"episode","session_id":"s1","episode_id":"e1","start_mono_ns":200,"end_mono_ns":500}
{"phase":"idle","session_id":"s1","start_mono_ns":500,"end_mono_ns":600}
```

每条序列只用一种口径（根 RSS、组 memory.current 或完整进程树 PSS）。只计完全落入区间的读数。峰值是样本最大值。均值与 byte_seconds 在首尾样本间梯形积分，另报观测跨度与最大间隙，不能据稀疏点确认瞬时峰值。相邻同会话的显式空闲区间保留整段统计，另存 baseline。达到 6 个完整点时取时间末三分之一，不足 6 个点时用整段。候选区间至少两点，极差不超过中位数的 5% 时采用该中位数，否则不计算依赖此基线的指标。5% 是排除明显漂移的工程判据，不能证明已经达到稳态。任务额外内存=峰值−前空闲，残留=后空闲−前空闲，恢复比例=(峰值−后空闲)/额外内存，仅分母为正时计算。并发不拆分，残留可为负，不能直接判定泄漏。

## 13. 工具全流程

封存时生成 trace/tool-pipeline.json，独立 analyze 输出 tools。按原生区间建立索引，不额外执行工具或在工具线程等待。沿用上节时间字段。每次尝试使用独立 invocation_id，可用 parent_invocation_id 表示嵌套。原布局的执行 event_id 及显式 dispatch/observation 引用也可关联。模型给的 tool_call_id 可能重复，不作为唯一执行键。

- inventory 接受 tool_discover、tool_register、tool_load、tool_expose 的区间，可记录 tool、tool_count、tool_definition_bytes 和内存窗口。数量是该事件报告值，不把重复加载当作新增工具。
- invocations 支持 tool_parse、tool_validate、tool_queue、tool_dispatch、tool_execute、tool_transport、tool_backend、tool_format、tool_store、tool_skipped。可选 backend、worker_reused、cache_hit、argument_bytes、combined_output_bytes、observation_bytes、elided_bytes。first_observed 只表示本轨迹首次观察到该工具。
- stage_ns 为同阶段区间并集，缺失或不完整为 null。不同阶段可能嵌套，不能相加。dispatch_before_ns 和 dispatch_after_ns 为包含执行区间的分派首尾差，含可能的快照等待，非纯 CPU 时间。mapped_exec_ns 单列 UTC 映射的 Docker 执行并集。批量格式化无唯一归属时计入 unlinked_spans，不按工具重复计时。stage_coverage 报告有完整计时的调用数。
- 现有适配器只消费其已有证据。注册、传输、后端内部等阶段需要事件生产者提供，缺项不能当作零。独立分析可直接消费下列形式的原生转换结果。

```jsonl
{"phase":"tool_register","tool_count":8,"start_mono_ns":1,"end_mono_ns":5}
{"phase":"tool_dispatch","invocation_id":"a1","start_mono_ns":10,"end_mono_ns":50}
{"phase":"tool_execute","invocation_id":"a1","tool":"lookup","backend":"http","start_mono_ns":12,"end_mono_ns":45}
{"phase":"tool_format","invocation_id":"a1","observation_bytes":24,"start_mono_ns":50,"end_mono_ns":60}
```

## 14. 工具结果、上下文和内存

trace/context-memory.json（独立 analyze 的 context_memory）按 session_id、model_role（缺省 agent）、tool_call_id 关联执行完成后的 context_measure。跨任务保留历史时不按 episode_id 截断，在同会话复用调用 ID 时拒绝归因。context-snapshots.jsonl 的 tool_inputs 仅保存 [调用 ID, content 字节数] 列表，缺失与空表不同。例子沿用上节时间规则。

```jsonl
{"phase":"tool_execute","event_id":"t","tool_call_id":"k","start_mono_ns":1,"end_mono_ns":2,"combined_output_bytes":12}
{"phase":"context_measure","event_id":"c","request_id":"2.1","start_mono_ns":5,"end_mono_ns":6,"tool_inputs":[["k",8]],"context_bytes":90}
{"phase":"context_compact","start_mono_ns":7,"end_mono_ns":9,"before_bytes":90,"after_bytes":35}
```

- tool_links.appearances 以从零起的 context_index 引用 contexts。linked_bytes 累计明确匹配的内容，context_multiplier 除以正的原始输出字节数。重复准备（含重试）逐次计入，表示准备好的上下文，不保证已发往网络。歧义条目和缺失清单分别计数，未知不按零处理。
- post_execution_memory 为执行结束至下一次同会话同角色上下文开始的内存窗口。contexts 另报测量区间、相邻上下文之间的内存变化与 context_delta_bytes。compression 仅接收显式压缩事件。进程 RSS 边界与周期点分别保存，时间相关不能证明分配归属。完整归档的 verify 用原始测量流重算生命周期、工具流程和上下文报告。旧归档无这些字段，无需迁移。

## 15. Linux 常驻采集与校准

在 systemd 255、cgroup v2 下，`scripts/with_cgroup.sh` 以当前用户启动临时服务，只在新建服务内启用控制器。运行器位于 observer 子组。服务继承用户管理器环境，并显式传入当前 PATH，不转发整个调用终端的环境。包装外部 Harness 命令时，`ART_CGROUP_PARENT` 自动补齐未指定的 parent，TOML 中写明的路径优先。每次尝试单独建组，任务容器限额不变。归档校验核对配置、限额、CPU 计数、OOM 和 light 来源。组内出现 OOM kill 会将执行标为 oom_killed，取消和超时状态优先。

独立原生入口 `art-light NEW_DIR 200 --cgroup -- PROGRAM [ARG...]` 在 exec 前入组并核验，周期读取目标和后代合计的 memory.current、cpu.stat。interval=0 仍核验组并读取终态。报告中 memory_peak_bytes 是独立组的内核高水位，不可用为 null，cpu_us 和 oom_kill 是整组终态。observer_peak_rss_bytes、observer_cpu_ns 仅计原生读取器，sampler_cpu_ns 是采样循环内读取和写入的 CPU 子集，written_bytes 只计样本。周期数据约每 5 秒刷新一次，正常退出时再次刷新。报告缺失、errors 非零或子组清理失败都不能当作成功。PID 模式不统计后代。

离线窗口的 cpu_delta_us 只取首尾完整观测点之差，cpu_mean_cores 为该增量除以观测跨度，点不足、计数缺失或回退时为空。常驻校准的 episode 是一批查询，对应请求延迟另存于 rpc.json，不计为模型任务。毫秒级调用可能没有采样点。
