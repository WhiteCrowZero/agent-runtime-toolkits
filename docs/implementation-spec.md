# 当前实现说明

本文描述仓库当前实现，不是目标态路线图。CLI 的参数定义以 `src/agent_runtime_toolkits/cli.py` 为准；配置格式和运行产物以对应配置解析器、归档代码及 [数据契约](data-contract.md) 为准。

## CLI 能力

入口是 `agent-runtime-toolkits`。也可使用 `art`，其中 `art run` 和 `art batch` 对应原有 `batch`，`art calibrate` 对应原有 `run`。以下使用长命令名。

- 环境与配置：`doctor`、`check-config`、`harness check-config`
- 执行：`run`、`harness run`、`batch`、`replay-tools`、`harbor-async`、`smoke`
- Harbor 集成：`harbor-fixture`、`harbor-installed-smoke`、`harbor-record`、`harbor-replay`、`harbor-stream-record`、`harbor-stream-replay`、`import-harbor`
- 运行时准备：`harbor-prepare-agents`、`harbor-prepare-codex`、`harbor-prepare-public`
- 归档操作：`inspect`、`verify`、`recover`

运行 `uv run --locked agent-runtime-toolkits --help` 或子命令的 `--help` 查看当前参数。`run` 仍可执行用户提供的本地校准配置，仓库不再附带校准 TOML 示例。外部 Harness 使用 `harness run`。批量执行和各 Harbor 命令分别接受各自的配置与录制输入。

当前 CLI **没有通用的 `compare` 或 `export` 命令**。归档保留运行原始记录；当前不生成归一化的 `resource-samples.jsonl`。本地扰动实验的统计脚本只处理该实验的配对日志。历史运行记录中生成的比较报告和 CSV 是当时的产物，不表示当前 CLI 仍实现这些功能。

## 单次运行和归档

执行类命令通常解析配置和输入、创建独立 workspace、启动相应 Harness/容器、采集运行证据，最后封存归档。Mini-SWE-agent、Pi Coding Agent 和 OpenHands 共用 `harness_runner.py` 兼容入口和 `executor.py` 执行器，Harbor 流程在 `adapters/`、`replay/` 和 `collectors/harbor_runtime.py`。

归档是运行证据的事实来源，主要包含：

- `config.resolved.json`、`inputs.json`、`environment.json`：本次生效配置、任务输入和环境信息。
- `result.json`：执行、验证、采集与 Replay 状态及汇总。
- `instances/<instance_id>/`：Agent 原生轨迹、日志、cgroup 快照和资源样本。
- `manifest.json`：运行生命周期和产物清单。外部 Harness 的质量结论放在 `result.json`。

`inspect` 查看归档，`verify` 检查已封存归档，`recover` 检查或处理遗留运行。状态字段的具体语义见 [数据契约](data-contract.md)。

## 外部 Harness 的数据集运行

`harness run --task-config` 使用 TB2.1 或 SWE-bench Lite 的本地题面和镜像，`--task-id` 可覆盖默认任务。两者都在采集结束后导出提交，随后清理容器并封存。评分脚本独立位于 [scoring/](../scoring/README.md)。默认 smoke 与手动指定的文件检查沿用原有流程。

`batch` 逐项复用单任务 runner。每个 `tasks` 条目指定 `config`，并可选 `task_id` 或 `task_list`。路径相对矩阵文件。条目按列表顺序展开，遵循已有的重复、预热和轮次设置。单题数据缺失、启动失败、超时或提交保存失败会记入日志并继续，公共配置错误、归档错误或取消会停止后续执行。详见 [README](../README.md#批量运行)。

Pi 和 OpenHands 运行 TB2.1 时，`tasks/tb21.py` 从原题读取 `agent.timeout_sec`、`environment.allow_internet`。任务配置仅可额外指定每题费用保护线。任务放行后重新起算整题时限，启动等待有独立保护。两者都不受 smoke 的步数、时间和费用配置影响。显式禁网题及离线回放使用 none，其余 TB2.1 在线任务使用 bridge。运行器在放行前核对网络模式。

### 规划与执行的分工

1. `tasks.WORKLOADS` 注册两个数据集模块。`TaskSpec` 提供公开题面、输入文件、镜像、目录、资源覆盖、提交与评分标识。`bind_task` 将其与指定 Harness 合并为可执行的 `Task`。数据集模块不导入 Harness 配置，也不加载测试补丁。
2. `planner.py` 解析单题或矩阵，按能力匹配。v1 单 Harness 矩阵保持原计划格式。v2 只接受任务矩阵，使用非空 `harness_configs` 列表和 `concurrency = 1`。同题加载一次后绑定到各个 Harness。`round_robin` 按轮执行，`by_cell` 按单元执行。重复 ID 保留。单题直接提交一个已解析的尝试，没有额外批次目录。
3. v2 每次命令只解析一次矩阵。启动时检查模型公开参数和 Harness 版本。预览中的镜像是数据集锁定的引用，实际镜像身份运行时核对和记录。
4. `executor.Attempt` 管理一次准备、启动、放行、终态、导出、清理和封存。`runtimes/environment.py` 负责任务容器的网络与资源参数、按标签接管、身份复核和回收。容器仍由各桥接器创建，Runner 只接管一次。数据集导出走独立环境句柄，采集已停止。旧 Harbor、校准和 Replay 保留原入口。
5. `collectors/harness_session.py` 管理主机线程、容器读取器与 Docker 订阅。可选的 [eBPF 读取器](../ebpf/README.md)在放行前挂载，在终态快照前收到停止请求，独立记录状态和开销。限额不一致或基线无效时中止等待放行的进程。周期采样启动失败时可用独立起点核验，采集标为部分完成。若写入进程仍可能活跃，保留未封存归档供恢复。

### 容器发现与主机采样

- 外部 Harness 和纯工具回放在所有档位按 run 标签订阅 Docker 容器启动事件。从启动前的时间戳回查，收到数据或流关闭时立即走原接管流程。流静默时至多每 5 秒检查一次，短任务取超时预算的四分之一作为间隔上限。监听失败或通知后容器尚未就绪时从 150 ms 开始退避，最长 2 秒，并受短任务上限约束。事件只触发查找，放行仍要求 run 和角色标签唯一、容器 ID、PID、启动时间一致，采样基线和限额核验通过。
- 主机采集器留在进程树外。标准档对核验过的独立叶组直接从 cgroup.procs 筛选后代，组路径变化、成员不一致或嵌套时回退并记录原因。未指定独立组或选择诊断档时，Linux 上首轮及之后每 5 秒向后台线程提交一次 psutil 全机复查，最多一项在途，不排队。正常采样不等待结果。每轮比较 /proc 的 PID 和目录 inode，合并新出现或可能复用的 PID、上轮后代与当前叶子 cgroup 成员。复查完成后才合并返回的 PID，并把提交时的目录快照作为新基线，以覆盖复查期间新建的进程。每轮先从 stat 筛选父子关系，再核对实际后代的父 PID、创建时间和存活状态。首次复查完成前，已有组外后代可能延后出现。两次采样之间退出的短命进程仍可能不可见。
- 新发现组外后代会提前请求复查。同一后代持续在组外不会逐点触发。组路径变化、根组、嵌套组、成员不一致、读取或复查失败、候选超过 64 个时，仍回退到同步全机扫描以保证归属判断。停止采样后回收后台线程。主机和整机采样按单调时钟目标时刻调度，超期后不补写历史点。
- 同一采样点复用进程 status 中的线程数、上下文切换与内存信息。诊断档复用整机 stat 的总计与逐核计数。温度、频率、zram 的文件列表每 5 秒重新发现，新设备可能延后出现。各点重新读取已知路径的值，读取失败记为缺失。标准档用 light 线程以配置周期读取组内存与 CPU，未委派时只取根 PID。PSS、USS 和系统指标每 2 秒读取一次，若配置周期更长则服从配置。诊断档全频采集明细。工具前后快照和 Docker exec 监听保持独立。

### 采集和回放

外部 Harness 采用布局 v4。矩阵和运行配置分别记录适配器的观测声明和本次启用的能力。模型、工具插桩可以独立声明，无插件时仍保留所选档位的外部观测。`collectors/quality.py` 在测量窗口内按来源、可见进程、请求和调用统计有效值与缺失原因。`collectors/attribution.py` 按完整进程树采样计算窗口内 PSS/USS，并通过显式工具 ID 关联下一次上下文。封存后 `verify` 按原流重算完整运行的字段覆盖。

`art replay-tools` 经 `replay/tools.py` 校验归档和执行清单，复用 Attempt、容器放行、监督、采集、提交导出与清理流程。它不查询项目模型配置。`replay/tool_worker.py` 在新任务容器内依次执行 `replay/steps.py` 校验过的步骤，逐项比较输出摘要和退出码。工作进程只记录执行结果，命令参数仍留在源归档。任务正确性留给独立评分。

`collectors/session.py` 管理线程、采样窗口及来源回执，`collectors/system.py` 读取运行器可见的 Linux 系统。容器、主机和整机读数按作用域分列。观测档位由 Harness TOML 选择，`observe_plugin = false` 可在标准档中关闭语义事件和快照请求以单独测量插件扰动。矩阵 v2 记录档位和插件配置。单题可以覆盖档位和周期。

`replay/chat.py` 为外部 Harness 提供即时或按记录时间的顺序回放。单题 `--record` 与 `--replay` 互斥。未指定时仍直连项目模型。回放需要同名模型及协议配置，可留空所选密钥。录制和回放时 SDK 使用临时回环地址与一次性令牌，只有录制代理能向原上游发送请求。现有 Harbor 命令不变。

## 外部 Harness 的观测路径

OpenHands 通过 `harnesses/openhands_adapter.py` 启动外部 SDK 环境中的 `openhands_bridge.py`。SDK 在主机串行调用模型和分派工具。适配器在 Chat Completions 传输层记录消息大小和请求，在任务容器里执行 shell 并采集前后快照。会话初始化后显式注册带观测的模型，使 SDK 能执行已配置的费用保护。启用流式回调和原生重试，首次加最多三次重试。

Pi 通过 `harnesses/pi.py` 和 `pi.mjs` 加载外部 TypeScript SDK。在主机调用模型，将四种工具转发到任务容器。工具串行执行，使用会话级最多三次额外重试，关闭提供商层重试和上下文压缩。`pi-observer.mjs` 在请求发送前及 Agent 事件中记录边界，沿用共享的快照协议。预算在工具轮结束时检查，单次调用可能超过预估费用上限。

`harnesses/model.py` 从项目根目录 `.env` 解析模型 ID、协议、网关和估算单价，将密钥与可归档配置分开返回。`harness check-config` 与单题、批量执行共享该解析逻辑。未指定网关时由协议选择官方地址，见[统一模型配置](../README.md#统一模型配置)。三个适配器按运行生成配置，共用 `harnesses/docker_task.py` 生成容器参数。Mini 的加载器要求 `.yaml` 后缀，适配器用兼容 YAML 的 JSON 语法生成覆盖配置。Pi 和 OpenHands 直接使用 `.json`。`harness check-config` 只检查输入，输出中的 `agent_config` 为 null。

`harness run` 通过 `executor.py` 和 `collectors/harness_session.py` 管理主机采样、任务容器、常驻 cgroup 读取器和 `collectors/docker_exec.py` 的事件订阅。共享的 `collectors/boundaries.py` 仅依赖标准库。Mini-SWE 在自己的 Python 环境中通过动态配置指定的环境类和模型类调用它，记录工具、模型与上下文边界。插件只在外部 Harness 进程中导入相应的上游依赖。

外部 Harness 启用固定预算模式。常驻采集器在启动时将容器身份和四项限额写入 `container.json`，从周期、工具边界和终态读取列表移除限额。正常起点引用首条完整周期样本。标准档中间的核心样本复用文件描述符读取计数并另取进程成员列表，约每 2 秒记录完整样本。工具和终态快照始终完整读取。工具请求优先由 Linux inotify 唤醒，另有最长 100 ms 轮询兜底，通知不可用时沿用 5 ms 轮询。常驻采集器收到停止标记后复核目标 cgroup，单独读取终态，再发布停止回执。运行器复核 Docker PID 和核心计数器，缺少有效终态时启动独立读取器补采。终态不计入周期点数。

结束时 `collectors/harness_trace.py` 合并区间、关联时间窗和快照 ID，将时间线与模型、上下文、工具明细按 `event_id` 分表。采集器停止后，`archive/harness_layout.py` 将周期文件原样移入 `resources/`，合并并逐条核对工具快照。整机采样保留在运行根目录的 `system.jsonl`。所有采样与工具快照均以未压缩的 JSONL 封存。原生轨迹、配置和日志放在 `native/`。封存前检查明细关联。采集质量写入 `result.json` 的 `coverage`，采集器开销留在回执中。执行成功、采集完整且封存成功后，清理本次运行的临时配置、轨迹、边界日志和同步标记。Harbor 实验沿用其原有采集入口和主机进程范围。字段与缺失口径见[数据契约](data-contract.md#3-当前采集数据)。

## 当前代码区域

```text
src/agent_runtime_toolkits/
  cli.py                 # 参数解析和命令派发
  harness_runner.py      # 外部 Harness 单题入口
  executor.py            # 单次执行、监督、提交与封存
  planner.py             # 单题规划、能力匹配与有序矩阵
  tasks/                 # Workload 注册、任务解析与提交导出
  harnesses/             # Harness 配置与适配器
  adapters/              # Harbor 与已安装 Agent 集成
  replay/                # 录制和回放适配
  collectors/            # 环境、进程和资源数据采集
  runtimes/              # Docker、资源组和监督进程
  archive/               # 归档写入、读取、验证和恢复
  batch.py               # 批量配置执行
  concurrency.py         # 固定录制的并发运行
tests/                   # 当前保留的功能和契约测试
docs/                    # 实现、数据和实验说明及历史记录
```

仓库不再维护固定路线图或任务队列；当前工作以用户明确提出的任务为准。

## 独立采集与离线分析

[数据契约第 10–14 节](data-contract.md#10-harness-独立记账可选)描述独立资源组、light、生命周期、工具与上下文。新入口 `python -m agent_runtime_toolkits.collectors` 和 `scripts/light_sampler.c` 可直接运行 Linux 命令，不依赖任务容器。采样和原生事件可在进程退出后通过 `python -m agent_runtime_toolkits.collectors.analyze` 合并。现有外部执行器仍按任务配置核验 Docker 并在封存时生成派生报告。light 本身不注入工具或上下文事件，未提供事件的阶段留空。
