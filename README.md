# Agent Runtime Toolkits

在 Linux 边缘端运行 Harness，通过 HTTP 访问另一台机器上的任务环境和模型服务。Edge v6 按计划串行执行 6 个 Harness × 4 个 Workload × 3 个操作样例，共 72 项。可按组合和题号选择子集。操作样例验证执行、工具反馈和采集链路，不提供完整 benchmark 成绩。

## 两端运行

两端都使用 Python 3.12 和 `uv sync --locked`。按[部署与运行指南](docs/edge-matrix.md)修改 [configs/remote.toml](configs/remote.toml)，在两端准备相同的独立控制密钥。示例采用 Windows VMnet8 转发到 WSL。直接使用 Linux 服务端时请将 URL、监听地址和端口改为实际可达值。

在服务端 B 准备 Workload 及其数据。视觉环境需要 X11。先启动固定响应服务，这一模式不读取模型密钥。

```bash
xvfb-run -a .venv/bin/art serve --config configs/remote.toml
```

在边缘端 A 准备 Harness、C 编译器和可委派的 cgroup v2。A 不需要 Workload 目录、Unity、X11 或模型供应商密钥。

```bash
.venv/bin/art edge --config configs/remote.toml --plan-only
.venv/bin/art edge --config configs/remote.toml --harness zeroclaw --workload simuhome --task 1 --output one
.venv/bin/art edge --config configs/remote.toml --output fixed
```

回到 B 复核批次。省略 `--output` 时，A 用本地时间（如 `20261221-153020`）命名新批次并打印名称。指定 `--output` 时沿用指定名称。批次保存在 B 的 `output_root` 下。默认清单会运行全部 72 项。

```bash
.venv/bin/art edge-report runs/remote-v6/fixed --require-plan --require-all --require-cgroup --details
```

真实调用会产生费用。固定批次完成后，在 B 停止固定服务并重启为 `--model real --live --env-file .env`，A 的 `edge` 同时指定 `--model real --live`，单独使用新的输出标签。详见[费用和失败处理](docs/edge-matrix.md)。

## 结果边界

- A 的独立 C 进程默认每 200 ms 读 Harness 组 CPU 与内存，每 2 s 采进程、网络、I/O 和系统明细。B 的低频系统监控可以关闭。
- 报告分别给出功能通过数、采集完整数和开销验收数。单次 smoke 不能证明观察开销不超过 5%。虚拟机与宿主机共享物理资源。
- v5 历史批次使用原报告规则单独读取。新实验必须提供 v6 清单。独立 `runtime-viewer/` 继续单独维护。

[架构与验收方案](docs/Harness远程实验重构方案.md) · [实现说明](docs/implementation-spec.md) · [数据契约](docs/data-contract.md) · [实验方法](docs/experiment-method.md) · [Harness 接入](docs/harness-integration.md) · [研究范围](docs/requirements.md) · [进度与历史记录](docs/progress.md)

```bash
.venv/bin/art --help
.venv/bin/python -m unittest discover -s tests -v
```
