# 实施进度和验证记录

## 2026-12-20 · Edge v6

虚拟机运行六个原生 Harness，宿主机运行四个 Workload、模型网关和归档服务。部署步骤见[运行指南](edge-matrix.md)，验收条件见[重构方案](Harness远程实验重构方案.md)。

- 固定 SSE 按每个组合三题执行。第 67 项中断后用 `art edge --config configs/remote.toml --output fixed --resume` 补齐。
- 宿主机执行 `art edge-report runs/remote-v6/fixed --require-plan --require-all --require-cgroup --details`。72 项功能通过，72 份归档通过完整性检查，144 次模型请求，72 次工具调用和反馈。详见本机 `runs/remote-v6/fixed-report.json`。
- 真实模型只验证了认证和模型列表，尚未执行推理。采集开销未通过独立对照验收。上述记录不能用来推断真实模型表现或物理设备性能。

## 历史结果的适用范围

v5 归档仍可单独复核。旧版 PicoClaw 的 standard200 短健康检查中，优化后请求批次耗时中位变化为 +4.16%，P95 变化为 +12.50%。该测试没有模型推理，不适用于 v6 的开销验收。更早的命令、测试记录和旧版契约可在 Git 历史中查阅。
