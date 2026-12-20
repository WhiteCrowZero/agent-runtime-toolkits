# Agent Runtime Toolkits

在 Linux 上串行运行 6 个 Harness 和 4 个 Workload，分别测量两侧的 CPU、内存与进程树，关联模型请求、工具执行和上下文反馈。当前每种组合有 3 个操作样例，共 72 项。默认使用固定 SSE 响应。加 `--live` 才会调用配置的模型并产生费用。

## 运行一次

需要 Python 3.12、uv、可委派的 cgroup v2，以及与本仓库同级的 `harnesses/` 和 `workloads/`。外部项目已安装各自依赖时，在本仓库根目录运行以下命令。每次新建一个输出目录。

```bash
uv sync --locked
.venv/bin/art edge --harness zeroclaw --workload simuhome --output runs/one
.venv/bin/art edge-report runs/one --require-cgroup --details
```

默认自动请求临时 systemd 用户委派。也可以指定已有的 `ART_CGROUP_PARENT`。**无法建立双侧资源组时运行失败**。无委派环境仅可显式添加 `--diagnostic-root-pid` 检查固定响应链路，此时快速采样只覆盖各自的根进程。

## 完整矩阵

| 维度 | 可用标识 |
| --- | --- |
| Harness | `pi`、`openhands`、`dsh`、`oh-my-pi`、`zeroclaw`、`picoclaw` |
| Workload | `simuhome`、`tau2-bench`、`alfworld-visual`、`assetopsbench` |

```bash
xvfb-run -a .venv/bin/art edge --harness all --workload all --task 1 2 3 --output runs/full
.venv/bin/art edge-report runs/full --require-all --require-cgroup --details > runs/full-report.json
```

DSH 使用 `sdk-minimal`。ALFWorld 仅使用视觉环境，需要有效的 X11 显示。操作样例用于验证和测量运行链路，未执行完整基准评分。在线调用前请核对[模型配置](.env.example)与[任务和费用范围](docs/edge-matrix.md)。

默认 standard 档每 200 ms 记录两组 CPU 和内存，每 2 秒记录两侧逐进程 RSS、PSS、USS 等明细和整机指标。组内存、进程 RSS 与 PSS 分开解释。新批次采用布局 v5，旧归档原样保留，不能混入新报告或续跑。

## 文档与验证

- [运行指南](docs/edge-matrix.md) · [实验方法](docs/experiment-method.md) · [数据契约](docs/data-contract.md)
- [实现说明](docs/implementation-spec.md) · [Harness 接入](docs/harness-integration.md) · [研究范围](docs/requirements.md)
- [工作约定](AGENTS.md) · [进度与历史实验记录](docs/progress.md)

```bash
.venv/bin/art --help
.venv/bin/python -m unittest discover -s tests -v
```

独立采集、Docker 校准和归档自检见[实现说明](docs/implementation-spec.md)。离线查看器位于 `runtime-viewer/`，独立维护。v5 以 `edge-report` 和原始证据为准。
