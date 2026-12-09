# Agent Runtime Toolkits

Agent Runtime Toolkits 是一套面向边缘设备的 Harness Runtime 实验工具集。模型在云端，Codex CLI、OpenCode、Pi 等 Harness 在本地。项目用同一种方式启动、观测和比较实验，回答单次任务需要多少本地资源、受限时在哪里阻塞，以及多个实例同机运行时何时开始退化。

## 从这里开始

[学习笔记](docs/learning-notes/README.md)简要记录重要操作与验证方法。

实施 Agent 先读 [AGENTS.md](AGENTS.md) 和 [当前进度](docs/progress.md)，再按任务卡逐项执行。

| 文档 | 内容 |
| --- | --- |
| [需求与交付目标](docs/requirements.md) | 研究问题、范围、优先级和验收条件 |
| [实验方法](docs/experiment-method.md) | 测量边界、指标口径、工作负载、Replay 和对照实验 |
| [执行规划](docs/execution-plan.md) | 技术路线、任务链、依赖、里程碑与当前起点 |
| [产品形态与实现规格](docs/implementation-spec.md) | 最终 CLI、配置、仓库结构、集成方式和运行生命周期 |
| [逐项实施任务卡](docs/implementation-tasks.md) | T01–T16 的依赖、实施步骤、文件范围、产物和完成条件 |
| [验收规范](docs/acceptance.md) | A01–A14 的检查场景、通过判据、证据和里程碑 |
| [实验数据契约](docs/data-contract.md) | 持久化目录、字段、回放样本、完整性和失败恢复 |
| [参考材料与复用决策](docs/references.md) | 科研项目、系统工具和各来源对设计的影响 |
| [外部 Harness 接入指南](docs/harness-integration.md) | Mini-SWE-agent 首个适配及后续 Harness 接入契约 |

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

`smoke` 执行固定的本地子进程并归档，验证执行、独立验收、归档和读取链路。生成的记录标为 `measurement_eligible = false`。`doctor` 默认不启动工作负载。可在 T01 的 Linux 环境显式运行 `uv run --locked agent-runtime-toolkits doctor --probe --format json`，使用本地镜像验证已生效的 cgroup 限额并封存原始快照。

## 外部 Harness 首个实验对象：Mini-SWE-agent

在 WSL Ubuntu 中从本项目根目录运行。项目统一管理实验 TOML、Harness 配置覆盖、模型 key 选择、运行工作区、采样和归档；Mini-SWE-agent 源码留在外部 checkout。

~~~bash
uv run --locked agent-runtime-toolkits harness check-config configs/harnesses/mini-swe-agent.toml
uv run --locked agent-runtime-toolkits harness run configs/harnesses/mini-swe-agent.toml
~~~

项目根目录 .env 中由 MODEL_API_KEY_ENV 选择 GLM_API_KEY、DEEPSEEK_API_KEY 或 OPENAI_API_KEY。选择 GLM_API_KEY 时，适配器把它映射为 LiteLLM 所需的 BIGMODEL_API_KEY。密钥不进入运行归档。完整步骤、任务覆盖和后续适配接口见 [外部 Harness 接入指南](docs/harness-integration.md)。

## 科研 Harness 小任务

Ubuntu / WSL2 中已准备 Harbor 0.28.0 后，可以用本地固定响应验证 Terminus-2、容器采集和独立验收：

```bash
uv run --locked agent-runtime-toolkits harbor-fixture benchmarks/harbor/write-ok
uv run --locked agent-runtime-toolkits compare harbor-fixture --out runs/reports/harbor-fixture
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

输出目录有两项任务的快照和镜像锁。`harbor-stream-record` 可接收其中任一任务目录，并把 `qwen3:0.6b-ctx8192` 用于本地资格试验。正式横向比较要先分别取得通过独立评分的公开任务录制。

矩阵也可用 `recordings` 代替 `configs`，并提供 `experiment_id`。`recordings` 中按顺序写封存录制的 `reference`。`batch --plan` 校验录制并输出固定顺序，执行批次时记录每次使用的录制摘要、预热标记和归档引用。

## 当前状态

已完成 T01–T05 的 WSL2 基础校准，Docker 固定使用 cgroup v2。Terminus-2 的 GLM 小任务有云端工具动作和独立验证证据。Ollama 对照已完成真实录制、离线复跑和输入失配验收。完整云端性能基线、公开任务跨 Harness 对比与 Linux 真机测量列在实施进度。

正式对比默认采用非交互的、任务级批量运行。长期驻留和交互会话作为待验证的运行形态，在主线基线完成后按实测价值决定是否纳入正式实验。默认用 WSL2 开发和做功能验收，边缘性能结论以 Linux 真机实验为依据。

## 异步同机监测

在 WSL2 项目根目录运行以下命令。传入此前成功录制的 OpenCode 与 Pi 运行引用。实验无需模型在线。

```bash
uv run --offline --locked agent-runtime-toolkits harbor-async \
  "$opencode_recording" "$pi_recording" --repetitions 2
```

每轮先在独立工作区分别单跑，再让两个实例异步启动。各实例的离线服务先就绪，之后一起放行。根据 Harbor 原生时间戳验证 Agent 执行窗口重叠。受测容器的 CPU、内存、线程、进程、网络和轨迹各自封存，批次结果保存在 `runs/harbor-concurrency/batches/<batch_id>/`。这个小任务实验以现有 WSL2 和 cgroup v2 验证监测链路，使用容器自己的资源限制，未设置测试组的共享父 cgroup 预算。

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

采集档 `minimal` 只读一次资源限额并记录轨迹，`basic` 以 200 ms 周期采样，`diagnostic` 以 50 ms 周期采样。归档将容器采集器的 CPU 时间、峰值 RSS 和原始周期样本字节数分别记录。通过 `compare --vary cpu_millis` 可生成 CPU 对照报告。
