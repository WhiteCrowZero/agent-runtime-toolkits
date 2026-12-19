# Agent Runtime Toolkits

Agent Runtime Toolkits 是一套用于运行和观测 AI Harness 实验的工具。它启动隔离任务、记录 Agent 轨迹与资源数据，并将每次运行封存为可检查的归档。研究问题和具体实验范围由当前任务确定。

## 从这里开始

先读 [AGENTS.md](AGENTS.md) 与[当前进度和历史记录](docs/progress.md)。项目不再使用旧版任务卡或固定里程碑安排工作。

| 文档 | 内容 |
| --- | --- |
| [研究问题与范围](docs/requirements.md) | 研究目标和测量边界 |
| [边缘设备上的框架性能研究](docs/edge-experiment-selection.md) | 课题边界、相关工作、瓶颈验证、轻量化路线和初步实验设计 |
| [Harness 与 Workload 候选范围](docs/edge-candidates.md) | 跨场景候选、来源、资源风险、可测性和组合规则，供选题讨论 |
| [实验设计与接入原则](docs/实验设计与接入原则.md) | 新增 Harness、Workload 或模型时的职责、约束来源与可比性判断 |
| [实验方法](docs/experiment-method.md) | 测量边界、指标口径、工作负载、Replay 和对照实验 |
| [实现说明](docs/implementation-spec.md) | 当前 CLI、配置和运行生命周期概览 |
| [实验数据契约](docs/data-contract.md) | 持久化目录、字段、回放样本和失败恢复 |
| [参考材料与复用决策](docs/references.md) | 科研项目、系统工具和各来源对设计的影响 |
| [外部 Harness 接入指南](docs/harness-integration.md) | Mini-SWE-agent、Pi Coding Agent、OpenHands SDK 和 Harness 接入契约 |
| [重构执行计划](docs/重构执行计划.md) | 三个参考仓库的源码对照、任务依赖和验收条件，已实施范围见进度文档 |

## Edge 单任务与批量采集

在已准备好外部项目的 WSL 或 Linux 中，用下面两条命令执行单题并从磁盘复核。默认使用本地流式模型响应、真实 Harness 和 Workload，启用标准采集。完整 7 × 8 矩阵、虚拟机 cgroup 委派、断点续跑和真实模型选项见 [Edge 运行指南](docs/edge-matrix.md)。

```bash
.venv/bin/art edge --harness zeroclaw --workload simuhome --output runs/one
.venv/bin/art edge-report runs/one --details
```

## 骨架快速开始

在项目根目录用 PowerShell 运行。安装锁定于 Python 3.12，以下命令可在 Windows 上验证骨架。

```powershell
uv sync --locked
uv run --locked agent-runtime-toolkits doctor --format json
$run = uv run --locked agent-runtime-toolkits smoke | ConvertFrom-Json
uv run --locked agent-runtime-toolkits inspect $run.reference --format json
uv run --locked agent-runtime-toolkits verify $run.reference
uv run --locked python -m unittest discover -s tests -v
```

`smoke` 执行固定的本地子进程并归档，验证执行、独立验收、归档和读取链路。生成的记录标为 `measurement_eligible = false`。`doctor` 默认不启动工作负载；在 Linux 环境可显式运行 `uv run --locked agent-runtime-toolkits doctor --probe --format json`，使用本地镜像验证已生效的 cgroup 限额并封存原始快照。

## 外部 Harness

在 WSL Ubuntu 中从本项目根目录运行。项目管理实验 TOML、模型选择、工作区、采样和归档。Mini-SWE-agent、Pi 和 OpenHands 的源码留在外部 checkout。

### 统一模型配置

Mini-SWE-agent、Pi 和 OpenHands 的单题与批量任务共用根目录 `.env`。首次使用可执行 `cp -n .env.example .env`，在本机填入密钥。已有文件请直接编辑，删除自定义 Harness TOML 中的旧 `[model_profiles.*]` 和 `agent_config`。三个适配器都会在每次运行时生成配置。

下面是 OpenAI Chat Completions 兼容网关的示例。密钥变量可自行命名，`MODEL_NAME` 填网关实际接受的完整模型 ID，支持 `team/model` 等带斜杠的名称。

```dotenv
MODEL_API_KEY_ENV=GEEK_API_KEY
MODEL_BASE_URL=https://www.geek2api.com
MODEL_NAME=deepseek-v4.1-flash
MODEL_PROTOCOL=openai
GEEK_API_KEY=
```

只填域名会补上 `/v1`，上述请求发往 `https://www.geek2api.com/v1/chat/completions`。已有路径的基础地址原样使用，去掉末尾的斜杠。不要填写完整的 `/chat/completions` 路径、凭据或查询参数。自定义网关报错时不会切换到官方地址。

**切回官方**时清空或删除 `MODEL_BASE_URL`，并一起切换以下三项。密钥变量名只决定读取哪一把密钥。

| MODEL_PROTOCOL | MODEL_API_KEY_ENV 示例 | MODEL_NAME 示例 | 默认基础地址 |
|---|---|---|---|
| `openai` | `OPENAI_API_KEY` | `gpt-4o` | `https://api.openai.com/v1` |
| `deepseek` | `DEEPSEEK_API_KEY` | `deepseek-flash` | `https://api.deepseek.com/v1` |
| `bigmodel` | `BIGMODEL_API_KEY` | `glm-5.3-flash` | `https://open.bigmodel.cn/api/paas/v4` |

`harness check-config` 在本地检查所选密钥是否非空，输出模型、实际基础地址和预算估价。它不请求模型，也不显示密钥。只有主机 Harness 获得选中的密钥。Pi 和 OpenHands 要求网关支持工具调用和 SSE 流式响应。

费用预算可通过 `MODEL_INPUT_USD_PER_MILLION` 和 `MODEL_OUTPUT_USD_PER_MILLION` 一起指定每百万 token 的美元单价。缺省时使用项目估价，未知模型按输入 2.5、输出 10 估算，标记为 `fallback_estimate`。这会影响预算停止时机，实际收费以服务商账单为准。

### 运行与检查

~~~bash
uv run --locked agent-runtime-toolkits harness check-config configs/harnesses/mini-swe-agent.toml
uv run --locked agent-runtime-toolkits harness run configs/harnesses/mini-swe-agent.toml
~~~

切换到 Pi 时使用 [pi.toml](configs/harnesses/pi.toml)。需要本地 `../harnesses/pi` 源码、已安装的 npm 依赖和 Node.js。下面第二条命令会调用模型执行一次 smoke。

~~~bash
uv run --locked agent-runtime-toolkits harness check-config configs/harnesses/pi.toml
uv run --locked agent-runtime-toolkits harness run configs/harnesses/pi.toml
~~~

OpenHands 使用 [openhands.toml](configs/harnesses/openhands.toml)。需要在 `../harnesses/openhands` 的 `.venv` 中安装该仓库的 OpenHands SDK。主机运行 SDK，shell 命令在单个任务容器里执行。下面第一条命令检查配置，第二条会调用所选模型。无需线上额度的[离线验收](docs/harness-integration.md#openhands-sdk)使用本地模拟响应。

```bash
uv run --locked agent-runtime-toolkits harness check-config configs/harnesses/openhands.toml
uv run --locked agent-runtime-toolkits harness run configs/harnesses/openhands.toml
```

Pi 的原生会话和退出原因见 `instances/pi/native/session.jsonl` 和 `exit.json`。工具、运行限制及验证说明见[接入指南](docs/harness-integration.md#pi-coding-agent)。

三套 Harness 默认使用 standard。每 200 ms 记录 Harness 的 CPU、内存和容器核心计数，每 2 秒读取整机、进程树 PSS、USS、RSS 构成、swap 及容器明细。Docker exec 事件独立监听，每次工具调用前后另取完整 cgroup 快照。新运行的 `instances/<instance_id>/` 按用途分组。

- `trace/` 中，`events.jsonl` 统一保存时间、状态和错误。模型、上下文和工具明细各存一处。分析工具时，从 `tool-calls.jsonl` 按 `event_id` 关联执行区间。
- `resources/` 的 `container.json` 一次记录启动时读到的容器限额。周期样本、终态和工具快照只采动态指标。用调用行的 `before_snapshot_id` 和 `after_snapshot_id` 对应快照行的 `snapshot_id`。
- `native/` 保存 Harness 原生轨迹、配置和日志。运行根目录 `config.resolved.json` 的 `agent_config` 字段指向本次生成的配置。Mini 保存叠加到上游 `mini.yaml` 的 `agent-config.resolved.yaml`，Pi 和 OpenHands 保存 `agent-config.resolved.json`。

先看 `result.json` 的 `coverage.collection` 和 `coverage.trace`。按 `receipts` 中从 1 开始的行号读根目录 `collector.jsonl`，检查每个来源的覆盖率、字段缺失原因和开销。`complete` 只保证所选档位的必需项。容器读取器另有原始 `resources/sampler-receipt.json`。整机、主机、容器周期采样和工具快照均保存为未压缩的 `.jsonl` 文件。关联和时间窗口见[数据契约](docs/data-contract.md#7-外部-harness-的采集会话)。

### 可选的 eBPF 内核事件

三套外部 Harness 默认保留 standard、200 ms。Linux 上可[构建和启用 libbpf 读取器](ebpf/README.md)，记录进程和线程生命周期、OOM 受害者、直接与内存组回收、线程调度等待。standard 和 diagnostic 查找 `ART_EBPF_HELPER` 指定的程序，未设置时查找 PATH 中的 `art-ebpf`。权限不足或程序缺失时照常执行，单独检查 `result.json → coverage.ebpf`。在[离线查看器](runtime-viewer/RuntimeViewer.html)中打开「资源监控 → 内核事件 · eBPF」。

### 切换数据集

单题和批量共用同一套 Harness 配置。Pi 和 OpenHands 的 TB2.1 任务容器遵循原题联网策略，其他入口默认断网。Harness 在主机调用 `.env` 选定的模型。Agent 退出后结束采集，保存提交、回收容器并封存。数据集运行无需评分镜像或 SWE-bench 评分包。省略 `--task-config` 仍运行 smoke 并检查输出文件。

| 数据集 | 任务配置 | 默认任务 | 保存的提交 |
| --- | --- | --- | --- |
| Terminal-Bench 2.1 | [tb21.toml](configs/tasks/tb21.toml) | `log-summary-date-ranges` | `submission/summary.csv` |
| SWE-bench Lite | [swe-lite.toml](configs/tasks/swe-lite.toml) | `django__django-11049` | `submission/model.patch` |

从仓库根目录选择一条运行。两个数据集都可以用 `--task-id` 选择本地清单中的题目。

```bash
agent=configs/harnesses/mini-swe-agent.toml
# 切换时使用 agent=configs/harnesses/pi.toml 或 agent=configs/harnesses/openhands.toml
uv run --locked agent-runtime-toolkits harness run "$agent" --task-config configs/tasks/tb21.toml --task-id regex-log
uv run --locked agent-runtime-toolkits harness run "$agent" --task-config configs/tasks/swe-lite.toml --task-id django__django-11049
```

需要本地 `python:3.12-slim`、任务镜像以及各数据集 `dataset_root` 中的 `first-batch/pulled-images.tsv`。TB2.1 从 `../workloads/terminal-bench-2.1/terminal-bench-2-1/<task_id>/` 读取任务。Lite 使用 `../workloads/swe-bench-lite/.venv-lite/bin/python` 中的 PyArrow 读取本地测试集 Parquet。旧版自定义任务配置请移除 Lite 的 `test_sha256` 和 TB2.1 的 `[sha256]` 表。

### Pi 和 OpenHands 复跑 TB2.1 五题

[tb21-retest.toml](configs/matrices/tb21-retest.toml) 包含 `build-cython-ext`、`headless-terminal`、`chess-best-move`、`gcode-to-text`、`write-compressor`。每个 Harness 各跑一次，串行共 10 次，无预热。第一条命令只预览。检查 `cells` 中的模型地址、版本、限时、费用和联网策略。第二条命令才会调用真实模型。最后一条给该实验目录的运行独立评分，评分镜像要求见[评分说明](scoring/README.md)。

```bash
.venv/bin/art batch configs/matrices/tb21-retest.toml --plan
.venv/bin/art batch configs/matrices/tb21-retest.toml
.venv/bin/python scoring/score.py runs/tb21-retest
```

- 只按每题 `agent.timeout_sec` 限制放行后的时间。这五题原题均为 900 秒。删除自定义 TB2.1 TOML 的 `task_timeout_s` 和 `model_step_limit`。两套 Harness 不继承 smoke 步数或费用限制。
- 默认没有美元保护线。如需保护，在 [tb21.toml](configs/tasks/tb21.toml) 顶层设置正数 `model_cost_limit`，单位为美元每题每次运行。请核对 `.env` 中两项单价。SDK 按轮检查估算费用，单次请求可能超出余额。
- 仅临时模型故障最多额外重试三次，受剩余题目时间和 SDK 分类约束。两套 Harness 对长推理和中断的处理见[接入指南](docs/harness-integration.md#pi-coding-agent)。
- 原题允许联网或无明确限制时使用 Docker bridge，显式禁网时使用 none。TB2.1 容器不挂载宿主工作区，不传入模型密钥。bridge 能访问的目标取决于宿主网络和防火墙，可能包含内网。请在隔离实验环境运行。评分、模型回放和工具回放仍断网。

### 批量运行

原有两份 v1 矩阵默认使用 Mini-SWE。将矩阵里的 `harness_config` 改为 `"../harnesses/pi.toml"` 或 `"../harnesses/openhands.toml"` 即可切换到 Pi 或 OpenHands，任务列表和评分脚本保持不变。

- [single-task.toml](configs/matrices/single-task.toml) 逐条指定 `task_id`，当前每个数据集各一题，共两题，`experiment_id` 为 `single-tasks`。
- [batch-task.toml](configs/matrices/batch-task.toml) 通过 `task_list` 读取两个数据集的 `first-batch/tasks.txt`，`experiment_id` 为 `batch-task`。每行一个任务 ID，忽略空行和以 `#` 开头的行。保留顺序及重复项。只跑一个数据集时，删除矩阵里另一个数据集的条目。

加 `--plan` 可预览任务和加载错误。去掉该参数会**实际调用模型**。当前 batch-task 的两份清单共 50 题，默认串行各跑一次，无预热。每个任务的预算单独计算。

```bash
uv run --locked agent-runtime-toolkits batch configs/matrices/single-task.toml --plan
uv run --locked agent-runtime-toolkits batch configs/matrices/batch-task.toml --plan
uv run --locked agent-runtime-toolkits batch configs/matrices/batch-task.toml
```

查看 `runs/<experiment_id>/batches/<batch_id>/attempts.jsonl`，通过 `reference` 找到每题的运行目录。先看 `execution_status`、`harness_exit_status`、`collection_status` 和 `submission_status`。`completed` 只表示进程正常退出并保存了产物，答案是否正确留给[独立评分脚本](scoring/README.md)判定。批量命令不会启动评分。再次运行同一矩阵会创建新批次，重新执行列表中的任务。

### 对已完成的 TB2.1 运行补评分

[独立评分脚本](scoring/README.md)覆盖首批 20 题。首次使用先按说明构建评分镜像。提交来自封存归档的 `submission/`，无需复制主机的 `workspaces/`。单次运行、整个实验和批次目录均可作为参数，支持一次指定多个目录。

```bash
.venv/bin/python scoring/score.py "runs/$experiment_id"
.venv/bin/python scoring/score.py --tb21-root ../workloads/terminal-bench-2.1 "runs/$experiment_id/batches/$batch_id"
```

评分容器断网，不调用模型。报告单独写入数据根目录下的 `scores/`。默认从项目旁的 `../workloads/terminal-bench-2.1` 读取原题测试。`build-pmars` 需要额外的安装目录归档，`headless-terminal` 和 `build-cython-ext` 需要全局 Python 包归档。缺失必要归档时不计分。

### 同一矩阵运行三个 Harness

[three-by-two.toml](configs/matrices/three-by-two.toml) 使用矩阵 v2。按 `harness_configs` 顺序对每个 Harness 展开相同的任务列表。示例是 Mini-SWE-agent、Pi 和 OpenHands 分别配 TB2.1 日志题和 Lite Django 题。1 轮预热、2 轮测量，共 18 次尝试。只支持串行。模型和密钥仍由项目根目录 `.env` 选择。

```bash
uv run --locked art run configs/matrices/three-by-two.toml --plan
```

`art run` 与 `agent-runtime-toolkits batch` 等价。原有 `agent-runtime-toolkits run` 保留校准含义，短命令为 `art calibrate`。预览不会启动 Docker、写运行目录或请求模型。检查 `cells` 中的版本、镜像、资源来源和错误，能力不足的组合列在 `skipped`。每次命令按当前配置生成一次计划，执行时直接使用该计划。去掉 `--plan` 会实际调用模型，预热同样消耗额度。

**测量边界**　当前资源限额仍只约束任务容器。主机进程树、容器样本、模型请求及工具快照分别归档。检查 `result.json` 中的 `released`、`collection_status`、`coverage.trace.issues`。启动了主机进程但未通过容器核验时不会放行工具。批次中 `completed` 只表示执行完成并保存提交。用[独立评分入口](scoring/README.md)检查实际答案。

本地验证需要三个已准备的 SDK、两道题的真实镜像及本地数据。下列测试使用临时配置和回环模型，不使用项目密钥。采集后关闭夹具并逐个复跑工具，加 `ART_TEST_3X2_SCORE=1` 对原提交与复跑提交分别评分，加 `ART_TEST_3X2_OUTPUT=runs` 保留归档，否则使用临时目录。

```bash
ART_TEST_3X2_DOCKER=1 .venv/bin/python -m unittest discover -s tests -p test_three_by_two.py -v
```

### 采集档位和回放

外部 Harness 默认使用 `standard`。轻量档 `light` 只记录 Harness 快速计数。基础档 `basic` 记录整机和容器。标准档合并这些来源并按开销分频，另有进程树、模型与工具观测。`diagnostic` 全频采集明细并增加逐核和逐进程诊断。仅在测扰动时用 `off` 关闭常驻采样。各档均核验任务容器限额。可在 Harness TOML 根部设置 `collection_profile` 和 `collection_interval_ms`，单题用 `--profile`、`--interval-ms` 覆盖。

**只复跑工具。** 对可信的新运行，先看 `result.json` 的 `coverage.trace.tool_replay.eligible` 和 `reasons`。标准或诊断档的插件会保存执行参数和可能含文件内容的 stdin，请只用于允许留存的任务。无需提前录制模型响应。把下方的引用换成原运行的 `reference`。

```bash
ref='<experiment_id>/<run_id>'
.venv/bin/art replay-tools "$ref"
```

命令用本机已有的同一镜像 ID 创建新断网容器，直接重跑可验证的串行 Docker 执行步骤，不启动原 SDK 或模型。运行归档在 `runs/tool-replay/<新 run_id>/`。`matched` 表示工具输出和退出码匹配，数据集提交已保存。提交内容由评分脚本检查。不匹配时查 `instances/tool-worker/native/tool-receipt.json`。数据集结果可再用 `.venv/bin/python scoring/score.py runs/tool-replay/<新 run_id>` 评分。[适用范围与拒绝条件](docs/data-contract.md#9-纯工具回放)。

**保留 Harness 的固定响应回放。** 下列录制命令会实际请求配置的模型，归档存储响应正文，仅用于可公开的任务。回放使用同一模型名、协议、Harness、镜像和干净初始工作区。把示例引用替换为录制返回的 `reference`。

```bash
agent=configs/harnesses/pi.toml
.venv/bin/art harness run "$agent" --profile standard --interval-ms 200 --record
.venv/bin/art harness run "$agent" --replay "$reference" --timing immediate
```

回放默认立即返回，也可用 `--timing recorded` 保留响应到达节奏。核对 `replay/receipt.json` 的 `status=matched` 和 `upstream_requests=0`。未命中或有未消耗轮次会失败。正常在线运行不需要增加参数。查看 `system.jsonl`、`collector.jsonl` 及 `result.json` 中的 `coverage.collection`，详细口径见[数据契约](docs/data-contract.md)。不使用项目模型密钥的[校准与扰动实验](docs/experiment-method.md)另有本地脚本。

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

当前 CLI 能执行校准、Harness 任务、批量矩阵、录制/回放和指定的并发实验，并把每次运行的数据写入归档。可用 `inspect` 查看单次归档、用 `verify` 检查文件清单、轨迹关联和采集质量。项目不计算本地文件的内容摘要，无法据此判断文件封存后是否被修改。CLI 不提供通用的离线 `compare` 或 `export` 命令；需要分析时直接读取归档中的原始记录或使用外部分析工具。当前不生成归一化的 `resource-samples.jsonl`。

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

### 独立轻量采集（Linux）

```bash
.venv/bin/python -m agent_runtime_toolkits.collectors --output /tmp/art-example --interval-ms 200 -- sleep 3
```

输出目录须不存在。该命令只跟踪根 PID，可用 `--interval-ms 0` 作为运行器参照。外部 Harness 执行器也支持 `--profile light --interval-ms 200`，按配置可采独立 cgroup。light 不请求同步快照或模型插桩。扰动脚本支持 light100、light200 和 light1000。详见[数据契约](docs/data-contract.md#11-轻量采样)。

小内存设备可直接使用原生 Linux 读取器（内核支持 pidfd_open），运行时无需 Python。

```bash
mkdir -p .build
cc -O2 scripts/light_sampler.c -o .build/art-light
.build/art-light /tmp/art-native 200 -- sleep 3
```

两种入口均使用新目录，保持子进程退出码。原生版报告另有 errors，分析前检查为零并核对样本数。只统计根 PID，无法反映独立工作进程或多进程总量。

### Linux 上的临时委派和常驻对照

在有用户级 systemd 的 Linux 机器中，从仓库根目录执行。以下命令不请求外部模型。第一个实验使用本地 Pi 源码运行常驻 RPC，各档默认有四段 30 秒空闲和三轮各 100 次 get_state。第二个实验使用本地 SDK、Docker 和回环固定响应。每次使用新输出路径。

```bash
mkdir -p .build runs
cc -O2 -Wall -Wextra -Werror scripts/light_sampler.c -o .build/art-light
scripts/with_cgroup.sh .venv/bin/python scripts/measure_gateway.py --reader .build/art-light --output runs/rpc
.venv/bin/python -m agent_runtime_toolkits.collectors.analyze --samples runs/rpc/0-200/light.jsonl --events runs/rpc/0-200/spans.jsonl
scripts/with_cgroup.sh .venv/bin/python scripts/measure_overhead.py --harness pi --variants off light200 standard200 --pairs 1
```

其他本地程序可用 `scripts/with_cgroup.sh .build/art-light runs/target 200 --cgroup -- PROGRAM`。独立模式不启用 Docker。资源边界和回执见[数据契约](docs/data-contract.md#15-linux-常驻采集与校准)。

### ZeroClaw 与 PicoClaw 的常驻对照

使用上面编译的原生读取器和已经构建的两个 Gateway。默认二进制位于 `../harnesses/zeroclaw/target/release/zeroclaw` 与 `../harnesses/picoclaw/build/picoclaw-linux-amd64`。脚本使用独立临时 HOME、回环端口、无模型健康查询，不加载个人配置。

```bash
scripts/with_cgroup.sh .venv/bin/python scripts/measure_claws.py --output runs/claws --pairs 5 --idle-seconds 1.5
.venv/bin/python scripts/claw_report.py runs/claws
```

每轮依次测两个 Gateway，轮换 off、light1000、light200、light100 和 standard200。默认每次两轮各 300 个 HTTP 请求。输出目录须不存在。看 `summary.json` 中的配对请求延迟和请求批次耗时变化，读数边界见[实验方法](docs/experiment-method.md#9-轻量-gateway-的-http-对照)。standard200 在此仅启动主机采集模块。真实 SDK、工具和容器的联合开销请用上一节的回放实验测量。
