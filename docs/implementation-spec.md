# 当前实现说明

本文描述仓库当前实现，不是目标态路线图。CLI 的参数定义以 `src/agent_runtime_toolkits/cli.py` 为准；配置格式和运行产物以对应配置解析器、归档代码及 [数据契约](data-contract.md) 为准。

## CLI 能力

入口是 `agent-runtime-toolkits`。当前命令包括：

- 环境与配置：`doctor`、`check-config`、`harness check-config`
- 执行：`run`、`harness run`、`batch`、`harbor-async`、`smoke`
- Harbor 集成：`harbor-fixture`、`harbor-installed-smoke`、`harbor-record`、`harbor-replay`、`harbor-stream-record`、`harbor-stream-replay`、`import-harbor`
- 运行时准备：`harbor-prepare-agents`、`harbor-prepare-codex`、`harbor-prepare-public`
- 归档操作：`inspect`、`verify`、`recover`

运行 `uv run --locked agent-runtime-toolkits --help` 或子命令的 `--help` 查看当前参数。`run` 执行本地校准配置；外部 Harness 使用 `harness run`。批量执行和各 Harbor 命令分别接受各自的配置与录制输入，不是通用的所有 Harness 比较接口。

当前 CLI **没有通用的 `compare` 或 `export` 命令**。归档保留运行原始记录；当前不生成归一化的 `resource-samples.jsonl` 或资源分析报告。历史运行记录中生成的比较报告和 CSV 是当时的产物，不表示当前 CLI 仍实现这些功能。

## 单次运行和归档

执行类命令通常解析配置和输入、创建独立 workspace、启动相应 Harness/容器、采集运行证据、执行独立任务验证，最后封存归档。具体生命周期因命令而异；外部 Mini-SWE-Agent 的共享 runner 在 `harness_runner.py`，Harbor 流程在 `adapters/`、`replay/` 和 `collectors/harbor_runtime.py`。

归档是运行证据的事实来源，主要包含：

- `config.resolved.json`、`inputs.json`、`environment.json`：本次生效配置、任务输入和环境信息。
- `result.json`：执行、验证、采集与 Replay 状态及汇总。
- `instances/<instance_id>/`：Agent 原生轨迹、日志、cgroup 快照和资源样本。
- `manifest.json`：运行生命周期、产物清单和采集覆盖。

`inspect` 查看归档，`verify` 检查已封存归档，`recover` 检查或处理遗留运行。状态字段的具体语义见 [数据契约](data-contract.md)。

## 当前代码区域

```text
src/agent_runtime_toolkits/
  cli.py                 # 参数解析和命令派发
  harness_runner.py      # 外部 Harness 生命周期和采集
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
