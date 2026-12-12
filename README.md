# Agent Runtime Toolkits

Agent Runtime Toolkits 是一套用于运行和观测 AI Harness 实验的工具。它启动隔离任务、记录 Agent 轨迹与资源数据，并将每次运行封存为可检查的归档。研究问题和具体实验范围由当前任务确定。

## 从这里开始

先读 [AGENTS.md](AGENTS.md) 与[当前进度和历史记录](docs/progress.md)。项目不再使用旧版任务卡或固定里程碑安排工作。

| 文档 | 内容 |
| --- | --- |
| [研究问题与范围](docs/requirements.md) | 研究目标和测量边界 |
| [实验方法](docs/experiment-method.md) | 测量边界、指标口径、工作负载、Replay 和对照实验 |
| [实现说明](docs/implementation-spec.md) | 当前 CLI、配置和运行生命周期概览 |
| [实验数据契约](docs/data-contract.md) | 持久化目录、字段、回放样本和失败恢复 |
| [参考材料与复用决策](docs/references.md) | 科研项目、系统工具和各来源对设计的影响 |
| [外部 Harness 接入指南](docs/harness-integration.md) | Mini-SWE-agent 适配和 Harness 接入契约 |

## 骨架快速开始

在项目根目录用 PowerShell 运行。安装锁定于 Python 3.12，以下命令可在 Windows 上验证骨架。

```powershell
uv sync --locked
uv run --locked agent-runtime-toolkits doctor --format json
uv run --locked agent-runtime-toolkits check-config configs/calibration/cpu.toml
$run = uv run --locked agent-runtime-toolkits smoke | ConvertFrom-Json
uv run --locked agent-runtime-toolkits inspect $run.reference --format json
uv run --locked agent-runtime-toolkits verify $run.reference
uv run --locked python -m unittest discover -s tests -v
```

`smoke` 执行固定的本地子进程并归档，验证执行、独立验收、归档和读取链路。生成的记录标为 `measurement_eligible = false`。`doctor` 默认不启动工作负载；在 Linux 环境可显式运行 `uv run --locked agent-runtime-toolkits doctor --probe --format json`，使用本地镜像验证已生效的 cgroup 限额并封存原始快照。

## 外部 Harness 首个实验对象：Mini-SWE-agent

在 WSL Ubuntu 中从本项目根目录运行。项目统一管理实验 TOML、Harness 配置覆盖、模型 key 选择、运行工作区、采样和归档；Mini-SWE-agent 源码留在外部 checkout。

~~~bash
uv run --locked agent-runtime-toolkits harness check-config configs/harnesses/mini-swe-agent.toml
uv run --locked agent-runtime-toolkits harness run configs/harnesses/mini-swe-agent.toml
~~~

项目根目录的 .env 由 MODEL_API_KEY_ENV 选择 BIGMODEL_API_KEY、DEEPSEEK_API_KEY 或 OPENAI_API_KEY。密钥只传给 Mini-SWE 进程。完整步骤、任务覆盖和后续适配接口见 [外部 Harness 接入指南](docs/harness-integration.md)。

默认 Mini-SWE 配置会同时采集主机进程树的 PSS、USS、RSS 构成与 swap，监听任务容器 Docker exec 事件，并在每次工具调用前后另取 cgroup 快照。新运行的 `instances/<instance_id>/` 按用途分组。

- `trace/` 中，`events.jsonl` 统一保存时间、状态和错误。模型、上下文和工具明细各存一处。分析工具时，从 `tool-calls.jsonl` 按 `event_id` 关联执行区间。
- `resources/` 的 `container.json` 一次记录启动时读到的容器限额。周期样本、终态和工具快照只采动态指标。用调用行的 `before_snapshot_id` 和 `after_snapshot_id` 对应快照行的 `snapshot_id`。
- `native/` 保存 Harness 原生轨迹、配置和日志。

采集质量只看 `result.json` 的 `coverage`，周期采集器的样本数、开销和停止原因看 `resources/sampler-receipt.json`。采集来源、时间窗口与开销见[数据契约](docs/data-contract.md#3-当前采集数据)。外部 Mini-SWE checkout 无需修改。

### 切换数据集

使用同一份 Mini-SWE 配置，通过 `--task-config` 选择任务。每次 `harness run` 只运行一个实例，省略任务配置时仍运行 smoke。

| 数据集 | 任务配置 | 默认任务 | 验收 |
| --- | --- | --- | --- |
| Terminal-Bench 2.1 | [tb21-log-summary.toml](configs/tasks/tb21-log-summary.toml) | `log-summary-date-ranges` | 独立容器检查 CSV |
| SWE-bench Lite | [swe-lite.toml](configs/tasks/swe-lite.toml) | `django__django-11049` | 在全新的实例容器应用补丁并跑测试 |

### 跑一个 SWE-bench Lite 任务

默认读取 `../workloads/swe-bench-lite/` 下的 `data/test-00000-of-00001.parquet`、`first-batch/pulled-images.tsv` 和 `.venv-lite/bin/python`。需要这个独立环境中的 `pyarrow` 和 `swebench==4.1.0`、本地对应实例镜像及 `python:3.12-slim`。如需迁移数据，修改配置中的 `dataset_root`。

```bash
uv run --locked agent-runtime-toolkits harness run configs/harnesses/mini-swe-agent.toml \
  --task-config configs/tasks/swe-lite.toml
```

在命令末尾追加 `--task-id sympy__sympy-12454` 可切换到本地清单中的其他 Lite 实例。默认上限 300 秒、16 步。查看 `runs/swe-lite/<run_id>/validation/model.patch` 和 `report.json`，分别对应模型提交和评分结果。详见[独立评分方式](docs/harness-integration.md#benchmark-task-and-evaluation)。

### 跑一个 Terminal-Bench 2.1 任务

目前外部 Harness 支持单独运行 `log-summary-date-ranges`。Mini-SWE 从任务镜像的 `/app/logs` 读取日志，按题面生成 `/app/summary.csv`。评分在独立容器中执行原题的两项 pytest 测试。

在项目根目录运行。需要上述 Mini-SWE 环境、`python:3.12-slim` 和本地 TB2.1 任务镜像。默认数据在 `../workloads/terminal-bench-2.1/terminal-bench-2-1/log-summary-date-ranges`，可在[任务配置](configs/tasks/tb21-log-summary.toml)中修改相对该 TOML 的 `task_dir`。第一次构建评分镜像需要联网安装依赖。

```bash
docker build --pull=false -t agent-runtime-toolkits/tb21-log-verifier:1 benchmarks/tb21
agent=configs/harnesses/mini-swe-agent.toml
task=configs/tasks/tb21-log-summary.toml
uv run --locked agent-runtime-toolkits harness check-config "$agent" --task-config "$task"
uv run --locked agent-runtime-toolkits harness run "$agent" --task-config "$task"
```

`check-config` 检查配置及本地任务文件摘要。运行会调用 `.env` 选定的模型，任务和评分容器均断网。预算为 1 核、2048 MiB、300 秒、12 步，模型费用限制沿用 Harness 配置。省略 `--task-config` 仍运行 smoke。

用返回的 `reference` 执行 `uv run --locked agent-runtime-toolkits verify <reference>`。在 `runs/tb21-log-summary/<run_id>/` 查看 `result.json` 的执行、评分和采集状态。提交的 CSV、评分日志与 CTRF 报告位于 `validation/`。详见[任务接入和评分](docs/harness-integration.md#benchmark-task-and-evaluation)。

## 科研 Harness 小任务

Ubuntu / WSL2 中已准备 Harbor 0.28.0 后，可以用本地固定响应验证 Terminus-2、容器采集和独立验收：

```bash
uv run --locked agent-runtime-toolkits harbor-fixture benchmarks/harbor/write-ok
```

固定响应的结果标为合成模型，仅用于验证链路。真实 GLM 执行与合成夹具各自在自己的实验目录归档。

### 录制真实 Ollama 响应并离线复跑

在 Ubuntu / WSL2 准备好 Harbor 0.28.0、Docker cgroup v2、项目的锁定依赖和可从回环访问的 Ollama `qwen3:0.6b`。在项目旁边准备锁定的 AgentSysPerf 源码：

```bash
git clone --filter=blob:none --no-checkout https://github.com/intel/agentsysperf.git ../agentsysperf
git -C ../agentsysperf sparse-checkout set src/replay
git -C ../agentsysperf checkout 3f3219036b7d77e4897adcd68596edfb20a3ab94
```

从项目目录设置以下路径。WSL2 使用 Linux 原生工作目录启动 Docker 实验，数据仍写入项目的 `runs`。

```bash
project="$PWD"
engine="$(realpath ../agentsysperf)"
cd /tmp
record="$(uv run --project "$project" --offline --locked agent-runtime-toolkits \
  --data-root "$project/runs" harbor-record "$project/benchmarks/harbor/write-ok" \
  --agentsysperf "$engine")"
ref="$(printf '%s\n' "$record" | python3 -c 'import json,sys; print(json.load(sys.stdin)["reference"])')"
uv run --project "$project" --offline --locked agent-runtime-toolkits \
  --data-root "$project/runs" harbor-replay "$ref" --agentsysperf "$engine"
uv run --project "$project" --offline --locked agent-runtime-toolkits \
  --data-root "$project/runs" verify "$ref"
```

录制使用两轮非流式调用，保存任务快照、原生 ATIF、模型版本与摘要、响应、用量和采样。回放从封存记录读取任务快照。发起回放的 Linux 网络命名空间只有回环接口，任务容器使用 `network_mode: none`。当前时序策略即时应答，匹配采用 AgentSysPerf 的首条用户消息规范化摘要与轮次。该小任务用于功能验证，报告分别列出 Harbor 进程树与受试容器的指标。 [AgentSysPerf](https://github.com/intel/agentsysperf)

### 按列表顺序运行 Harness 任务

编辑 [harness-tasks.toml](configs/matrices/harness-tasks.toml) 的 `tasks` 列表，每行指定任务配置，可用 `task_id` 指定不同的 Lite 实例。可混排两个数据集，也可以只保留同一数据集的任务。默认不预热，每项一次。执行 `uv run --locked agent-runtime-toolkits batch configs/matrices/harness-tasks.toml` 会逐项调用真实模型，预热与重复也会产生费用。批次目录下的 `attempts.jsonl` 记录每次的任务、得分和归档引用。

### 批量执行校准

```bash
uv run --project "$project" --offline --locked agent-runtime-toolkits batch "$project/configs/matrices/calibration.toml" --plan
uv run --project "$project" --offline --locked agent-runtime-toolkits --data-root "$project/runs" \
  batch "$project/configs/matrices/calibration.toml" --benchmark-root "$project/benchmarks"
```

矩阵可按轮交替或逐配置执行。计划摘要、各配置快照、预热和正式尝试、运行引用与批次状态保存在 `runs/<experiment_id>/batches/<batch_id>/`。

### OpenCode 和 Pi 的本地小任务

在 Ubuntu / WSL2 中，从项目根目录设置以下路径。先准备包含 OpenCode 1.19.6、Pi 0.85.1 的 npm 前缀及 `node:22.22.3-bookworm-slim` 镜像。

```bash
project="$PWD"
agent_prefix="$HOME/.local/share/agent-runtime-toolkits/agents"
cd /tmp
uv run --project "$project" --offline --locked agent-runtime-toolkits --data-root "$project/runs" \
  harbor-prepare-agents "$agent_prefix" --dockerfile "$project/benchmarks/harbor/installed/Dockerfile"
uv run --project "$project" --offline --locked agent-runtime-toolkits --data-root "$project/runs" \
  harbor-installed-smoke pi "$project/benchmarks/harbor/write-ok"
uv run --project "$project" --offline --locked agent-runtime-toolkits --data-root "$project/runs" \
  harbor-installed-smoke opencode "$project/benchmarks/harbor/write-ok"
```

构建采用已安装的固定版本依赖与本地基础镜像，构建阶段禁网。运行使用容器内 Harness 和 Windows Ollama `qwen3:0.6b`。每次归档保留任务快照、原生事件、ATIF、独立验收和运行资源。CLI 只有在正常退出、验证通过且记录到工具动作时返回 0。此配置用于功能验证。

### 三套 Harness 的流式录制与断网回放

WSL2 使用已准备的 Harness 镜像与 `wiremock/wiremock:3.13.2`。从项目根目录设置路径，录制时确保本地 Ollama 正在运行。回放只需已封存的样本与本地镜像。

```bash
project="$PWD"
cd /tmp
record="$(uv run --project "$project" --offline --locked agent-runtime-toolkits \
  --data-root "$project/runs" harbor-stream-record opencode "$project/benchmarks/harbor/write-ok")"
ref="$(printf '%s\n' "$record" | python3 -c 'import json,sys; print(json.load(sys.stdin)["reference"])')"
uv run --project "$project" --offline --locked agent-runtime-toolkits \
  --data-root "$project/runs" harbor-stream-replay "$ref"
uv run --project "$project" --offline --locked agent-runtime-toolkits \
  --data-root "$project/runs" harbor-stream-replay "$ref" --change-input
```

把录制参数 `opencode` 换成 `pi` 可录制该 Harness 的独立样本。录制以完整的 Chat Completions 请求生成严格 JSON 规则，保留 SSE 正文及末帧用量。回放试验容器和 WireMock 只连接同一个 Docker 内部网络，校验 Ollama 不可达及请求、响应摘要匹配。末条命令故意修改目标文件名，产生 `replay_failed` 归档并返回 1。回放即时发送已录制的正文，模型响应中的 SSE 帧内容可重放，原始网络分块与各帧等待时间未复原。 [WireMock Record and Playback](https://wiremock.org/docs/record-playback/)

Codex 使用 Responses API。先将已安装的 Linux Codex 0.174.0 原生可执行文件打包进本地镜像。`$codex_binary` 使用已安装 npm 包内 `vendor` 目录下的 Linux 可执行文件路径。在录制时，Ollama 需要已配置 `num_ctx 8192` 的 `qwen3:0.6b-ctx8192` 标签。

```bash
uv run --project "$project" --offline --locked agent-runtime-toolkits --data-root "$project/runs" \
  harbor-prepare-codex "$codex_binary" \
  --dockerfile "$project/benchmarks/harbor/installed/Dockerfile.codex"
uv run --project "$project" --offline --locked agent-runtime-toolkits --data-root "$project/runs" \
  harbor-stream-record codex "$project/benchmarks/harbor/write-ok"
```

把最后一条输出的 `reference` 交给同一个 `harbor-stream-replay`。Codex 的规则仅对运行生成的消息与会话标识、环境日期和工具执行计时采用限定格式匹配。任务指令、工具参数、输出与退出码仍参与匹配。归档分别保存原始录制与回放规则。 [WireMock Request Matching](https://wiremock.org/docs/request-matching/)

### 从已资格验证的资源组装公开任务

在 WSL2 将已有 Terminal-Bench 任务与评分镜像组装成三套 Harness 共用的运行环境。`$qualification` 指向含 `manifest.json` 和 `source.tar` 的资格验证目录。

```bash
uv run --project "$project" --offline --locked agent-runtime-toolkits --data-root "$project/runs" \
  harbor-prepare-public "$qualification" \
  --dockerfile "$project/benchmarks/harbor/public/Dockerfile.runtime"
```

输出目录有两项任务的快照和镜像锁。`harbor-stream-record` 可接收其中任一任务目录，并把 `qwen3:0.6b-ctx8192` 用于本地资格试验。

矩阵也可用 `recordings` 代替 `configs`，并提供 `experiment_id`。`recordings` 中按顺序写封存录制的 `reference`。`batch --plan` 校验录制并输出固定顺序，执行批次时记录每次使用的录制摘要、预热标记和归档引用。

## 当前能力边界

当前 CLI 能执行校准、Harness 任务、批量矩阵、录制/回放和指定的并发实验，并把每次运行的数据写入归档。可用 `inspect` 查看单次归档、用 `verify` 检查封存记录。CLI 不提供通用的离线 `compare` 或 `export` 命令；需要分析时直接读取归档中的原始记录或使用外部分析工具。当前不生成归一化的 `resource-samples.jsonl`。

WSL2 结果用于功能和采集链路验证。涉及边缘设备性能的结论应单独标注并基于对应 Linux 真机证据。历史实验记录见[进度文档](docs/progress.md)，其中曾使用但现已移除的命令不属于当前 CLI。

## 异步同机监测

在 WSL2 项目根目录运行以下命令。传入此前成功录制的 OpenCode 与 Pi 运行引用。实验无需模型在线。

```bash
uv run --offline --locked agent-runtime-toolkits harbor-async \
  "$opencode_recording" "$pi_recording" --repetitions 2
```

每轮先在独立工作区分别单跑，再让两个实例异步启动。各实例的离线服务先就绪，之后一起放行。根据 Harbor 原生时间戳记录 Agent 执行窗口是否重叠，并保留每次尝试的执行、验证和 Replay 状态。批次结果保存在 `runs/harbor-concurrency/batches/<batch_id>/`。当前该命令不生成资源汇总报告；原始采样文件仍留在各次运行归档中。

## CPU 配额与采集档对照

在同一 WSL2 环境以同一封存录制做 CPU 对照。`harbor-stream-replay --cpu-millis 500` 通过 Harbor 设置工作负载容器配额。`result.json` 保留从 cgroup 实读的配额、累计 CPU 和限流增量。请求值与实读值不同时，CLI 返回非零并保留归档。

`batch` 的 `recordings` 也接受带 `reference`、可选 `cpu_millis` 或 `collection_profile` 的表。交替对照可用下面的配置，将 `<reference>` 替换为同一个通过评分的录制引用。

```toml
schema_version = 1
experiment_id = "opencode-cpu-quota"
order = "round_robin"
warmups = 0
repetitions = 5
recordings = [
  { reference = "<reference>", cpu_millis = 1000 },
  { reference = "<reference>", cpu_millis = 500 },
]
```

采集档 `minimal` 只读一次资源限额并记录轨迹，`basic` 以 200 ms 周期采样，`diagnostic` 以 50 ms 周期采样。归档将容器采集器的 CPU 时间、峰值 RSS 和原始周期样本分别记录。可直接依据封存的运行配置和样本开展后续分析。
