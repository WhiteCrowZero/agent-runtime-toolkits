# Agent Runtime Toolkits

Linux 边缘端 A 运行 Harness，服务端 B 运行 Workload、模型网关和原生评测器。Edge v7 按原生任务 ID 串行执行，运行归档与评分归档分开保存。固定 SSE 只用于检查链路，不能代表真实模型表现。

默认 `--lifecycle isolated`，每题独立启动 Harness 和 Workload，使用新目录和会话。执行阶段默认及上限均为 900 秒。仅显式 `--lifecycle resident` 复用 Harness 及 ALFWorld Unity。升级后两端更新并重启服务，使用新批次名。

## 运行入口

- [双机真实采集启动](docs/双机真实采集启动.md)包含两路服务、转发、VM 预检和正式续跑命令。冒烟时每台用 Pi 跑 4 道 SimuHome、3 道 τ² 和 3 道 ALFWorld，两个 B 都要启动 Xvfb。
- [配置手册](docs/remote-config.md#选择清单)列出单机固定响应、混合冒烟和四份正式清单。正式题单共 638 题、3,828 项。
- [双机部署与干扰检查](docs/vm-pair.md)说明端口、独立目录和固定响应对照。

## 从单题开始

两端都使用 Python 3.12 和 `uv sync --locked`。按[部署与运行指南](docs/edge-matrix.md)准备相同的[清单](configs/remote.toml)、独立控制密钥和可达地址。A 需要 Harness、C 编译器、可用的 bubblewrap 和可委派的 cgroup v2。升级后两端同步代码，重启 B 并使用新批次名。B 需要对应的上游仓库、数据及独立虚拟环境。

```bash
# B
.venv/bin/art serve --config configs/remote.toml
# A
.venv/bin/art edge --config configs/remote.toml --harness pi --workload simuhome --task qt3_feasible_seed_1 --plan-only
.venv/bin/art edge --config configs/remote.toml --harness pi --workload simuhome --task qt3_feasible_seed_1 --output one
# B
.venv/bin/art evaluate runs/run-all/one --plan-only
.venv/bin/art evaluate runs/run-all/one --missing-only --aggregate
.venv/bin/art edge-report runs/run-all/one --details
```

`tasks = "all"` 展开所选原生清单，SimuHome 跳过 QT4，后续用[QT4 独立清单](docs/remote-config.md#选择清单)运行。默认启用 SimuHome、τ² Telecom Solo 和 ALFWorld Visual。用 `--workload tau2-bench` 选择 114 道英文 Base 工单，六个 Harness 单轮 684 项，不需用户模拟器或 LLM Judge。SimuHome 全量含模型判分题，研究子集见[实验方法](docs/experiment-method.md)。用 `--plan-only` 检查材料和能力。两端同时用 `--model real --live` 启用真实模型，Agent 和需要模型的离线 Judge 可能计费。见[费用和失败处理](docs/edge-matrix.md#费用和失败处理)。

同名批次默认断点续跑，批次名默认取配置文件名去掉扩展名。用 `--limit N` 分批采集，用 `--resume` 要求批次已存在。续跑旧批次请指定原 `--output`。详见[分批采集与断点续跑](docs/edge-matrix.md#分批采集与断点续跑)。

已有多个独立批次时，用 `.venv/bin/art merge runs/part1 runs/part2 --output runs/combined` 复制为一份计划和索引。支持 `--dry-run` 预览，见[合并已归档的批次](docs/edge-matrix.md#合并已归档的批次)。

在线原生结果在环境关闭前获取。离线评分、补评和汇总由 B 的 `art evaluate` 完成。报告按来源核对，区分执行、采集、归档、评分状态和性能测量资格。v5/v6 历史归档不再由当前命令读取。[独立 Runtime Viewer](runtime-viewer/README.md) 支持进程时间线、单题内存增量与 A/B 端联动时间线。

[实现说明](docs/implementation-spec.md) · [数据契约](docs/data-contract.md) · [实验方法](docs/experiment-method.md) · [Harness 接入](docs/harness-integration.md) · [研究范围](docs/experiment-method.md#研究问题) · [进度与历史记录](docs/progress.md)
