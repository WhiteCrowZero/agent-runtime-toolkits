# 产品形态与实现规格

## 1. 最终交付

产品是在 Linux/WSL2 中运行的 **Python CLI、锁定的实验配置、运行归档和离线报告**。一条命令执行一个实验尝试，批量命令按矩阵运行多组配置。用户输入任务、Harness、模型模式和资源预算，随后用 ID 查状态、导出数据、创建对比报告。终端打印运行 ID、执行与任务结果、归档位置及关键指标。

下面是单次终端输出的示意。尖括号中的字段来自实际归档。

```text
Run          <experiment_id>/<run_id>
Execution    <execution_status>  task=<validation_status>
Capture      <collection_status>  replay=<replay_status>
Runtime      wall=<duration>  cpu=<cpu_time>  peak_memory=<bytes>
Archive      <data-root>/<experiment_id>/<run_id>
```

| 成品 | 必备内容 |
| --- | --- |
| 可安装工具 | Python 3.12 基线、`pyproject.toml`、`uv.lock`、`agent-runtime-toolkits` 入口、三套版本固定的适配器和镜像构建定义。 |
| 开箱实验 | 无需在线模型的校准配置、Codex/OpenCode/Pi 各一套公开 Replay 配置、一个正式矩阵、脱敏的云端配置示例。 |
| 单次报告 | 配置与设备、运行与任务验收状态、关键资源、阶段与模型等待、trace 和指标覆盖、归档索引。 |
| 对比报告 | 变量、固定条件、样本数和失效原因、成功率、资源与耗时统计、阶段与瓶颈证据、对应的运行 ID。 |
| 交付证据 | 安装与复跑说明、验收清单、实际命令和归档索引、环境边界、校准及观测扰动记录。 |

对比报告的章节固定为「研究问题与范围」「实际配置与差异」「结果和样本数」「阶段观察」「证据与归档」。结果表每行给出 Harness、任务、模式、资源预算、已启动次数、通过次数、耗时中位数、CPU 时间中位数、内存峰值中位数、关键缺失指标和运行索引。比较两种预算时，各预算独立成行。

## 2. 命令契约

以下为目标命令。各项实现后进入 README 的可执行示例。

```text
uv sync --locked
uv run --locked agent-runtime-toolkits doctor --format json
uv run --locked agent-runtime-toolkits run configs/calibration/cpu.toml
uv run --locked agent-runtime-toolkits run configs/replay/codex.toml
uv run --locked agent-runtime-toolkits batch configs/matrices/baseline.toml --plan
uv run --locked agent-runtime-toolkits batch configs/matrices/baseline.toml
uv run --locked agent-runtime-toolkits inspect <experiment_id>/<run_id> --format json
uv run --locked agent-runtime-toolkits compare <experiment_id> --vary harness_id --out reports/baseline
uv run --locked agent-runtime-toolkits export <experiment_id> --out reports/baseline-data
uv run --locked agent-runtime-toolkits verify <experiment_id>/<run_id>
uv run --locked agent-runtime-toolkits recover --dry-run
```

| 命令 | 稳定行为 |
| --- | --- |
| `doctor` | 报告宿主、Docker、cgroup 和诊断能力。默认纯探测。`--probe` 执行短时资源校准并归档。 |
| `run` | 一份配置产生一次运行尝试。首版接收一个实例。配置中的 `mode` 为 `local`、`live`、`record` 或 `replay`。 |
| `batch` | 启动前校验矩阵。按轮运行并记录真实顺序、预热、失败和未启动项。独立单元失败时继续，环境不可用或归档无法持续时终止。`--plan` 只生成确定性的运行序列。 |
| `inspect` / `verify` | `inspect` 可查看部分归档和覆盖情况。`verify` 校验封存、必需文件、清单、引用和哈希，报告问题位置。 |
| `compare` / `export` | 脱机重建。`compare` 输出 `report.md`、`comparison.json`、`summary.csv`。`export` 输出 `runs.csv`、`instances.csv`、`metrics.csv`、`events.csv`、`usage.csv`。 |
| `recover` | 默认预览，`--apply` 处理可确认已失活的项目自有运行并保留现有档案。 |

全局 `--data-root` 默认 `./runs`。CLI 退出码为 0 命令成功，1 执行或验收未通过，2 参数或配置无效，3 环境或必需观测能力缺失，4 归档不完整或写入失败。读命令成功时返回 0，读取到的运行结果仍保留自身状态。`run` 在部分归档成功而实验失败时同时输出运行 ID 与失败结果。`batch` 汇总级退出码依次按 4、3、1、0 归并。

## 3. 配置与仓库布局

配置使用 TOML 和 `tomllib`。未知字段拒绝。相对路径从配置文件所在目录解析，生效配置分别记录可移植引用和实际解析信息。可执行配置锁定所有必需输入。

```toml
schema_version = 1
experiment_id = "calibration"
task_id = "cpu-fixed"
mode = "local"
timeout_s = 30

[collection]
profile = "basic"
interval_ms = 200
content = "metadata"

[resources]
cpu_millis = 1000
memory_mib = 256
swap_mib = 0
pids_max = 128

[[instances]]
id = "workload"
harness = "calibration"
```

- `local` 使用合成任务，`live` 调用获授权的云端模型，`record` 录制获授权的任务样本，`replay` 要求样本摘要和时序策略。云端配置只保存接口、模型标识和凭据引用。
- 任务清单保存来源、版本、工作区内容摘要、执行入口或提示词、前置要求与独立验证器。每次从同一内容建立隔离工作区。
- 矩阵含 `schema_version`、有序配置路径、`warmups`、`repetitions` 和 `order`。计划输出轮次、单元、预热标记与配置摘要。真实执行引用计划摘要。
- 采集档为 `basic`、`diagnostic` 和扰动实验专用的 `minimal`。200 ms 为校准起点，正式实验使用 T05/T11 验证后锁定的频率。

```text
src/agent_runtime_toolkits/
  cli.py                 # 参数、退出码、命令派发
  config.py              # 配置解析与模式校验
  runner.py              # 生命周期和批量编排
  runtimes/docker.py     # 容器、标签、资源边界和网络
  collectors/           # cgroup、procfs、Docker 网络、psutil
  adapters/             # calibration、codex、opencode、pi
  replay/               # 上游回放适配与命中统计
  archive/              # 写入、读取、封存、校验和恢复
  reporting/            # 指标汇总、分组比较、导出
configs/                 # 校准、Replay、云端示例、实验矩阵
benchmarks/              # 任务锁定清单与校准用例
tests/                   # 契约、离线样本和真实入口冒烟
docs/                    # 规格、进度、运行与复现说明
```

按任务创建所需文件。最小适配接口随实际调用建立。归档是事实来源，可选上游结果索引从归档生成。

## 4. 生命周期与资源边界

1. **准备。** 校验配置与数据根，分配运行 ID 并写初始清单。解析任务、镜像和输入摘要。Docker Engine 报告的受测进程须能在采集侧映射到同一 Linux PID 与正确的 cgroup。Docker Desktop 或远程 daemon 也必须通过这一探针。
2. **创建并布防。** 以项目和运行标签创建容器，记录实际 driver、PID 和资源组。容器内最小监督进程等待启动信号。先采起始快照，再放行受试进程。监督进程记录退出状态并在可行时保持 cgroup 到末次采样，开销单独校准。
3. **执行。** 受试命令以参数数组启动。设置独立工作区、配置目录与权限。采集器在受测组外。按宿主单调时钟记录启动、退出和接收时间，保留原生时间。准备、任务、验证和清理各自计时。
4. **收尾。** 保存退出证据、OOM 事件和末次累计量，再关闭监督进程并回收有归属的实例资源。超时发送停止信号并记录宽限期。若整个容器消失，保留最后有效的时间点和覆盖缺口。
5. **验证并封存。** 验证器位于受试资源组外。执行异常时默认跳过验证，能安全核对的验证器可显式支持异常后的检查。最后写结果、校验清单和封存状态。

首版验收能证明每实例独立 cgroup。T14 通过 Docker `--cgroup-parent` 或 driver 对应机制校验共享父组确实执行总预算。Replay 服务按独立组件计量。内存与 swap 按 Docker 的合计参数映射后，以 cgroup 生效值为准。网络统计从独立网络命名空间采集。 [Docker 资源约束](https://docs.docker.com/engine/containers/resource_constraints/) · [Linux cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html)

## 5. 适配器与集成

| 接口 | 稳定输入与输出 |
| --- | --- |
| Harness 适配器 | 输入任务、实例、模型模式与捕获设置。输出命令、启动条件、版本、能力清单与原生日志映射。 |
| Docker 运行端 | 输入命令、锁定镜像、隔离目录、限额与网络。输出稳定的容器 ID、资源组定位、启动和退出证据。 |
| Collector | 输入测量范围、时间窗与采样频率。输出带时间、单位、来源和可用性的指标。 |
| Replay 适配 | 输入协议、样本摘要与固定时序。输出受控入口、命中数、未消耗条目、失配和上游日志。 |
| 归档与报告 | 归档写运行结果和流式原始证据。报告仅依赖归档，输出可回查的分组和指标。 |

Codex 从 `exec --json` 切入。OpenCode 与 Pi 从各自锁定版本的程序化 JSON 入口切入。T06/T08 用实际 CLI 的帮助、原始样本和验证器证明成功。未知事件保留并计数。进程角色只按有可回查依据的映射识别。 [Codex 非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode) · [OpenCode CLI](https://opencode.ai/docs/cli/) · [Pi](https://github.com/earendil-works/pi)

Replay 先验证 AgentSysPerf，兼容不足再验证现有候选。录制协议响应、流终止、工具调用及用量。匹配规则按协议和序列冻结，允许按白名单去掉已证实无语义影响的字段。正式回放关闭云端退路，使用仅联通 Harness 与 Replay 的内部网络，并把在线端点不可达的测试结果归档。失配保存差异并以失败结束。 [AgentSysPerf](https://github.com/intel/agentsysperf) · [Docker 内部网络](https://docs.docker.com/reference/cli/docker/network/create/)
