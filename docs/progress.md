# 实施进度和验证记录

## 2026-12-21 · Edge v7 原生评分接入，待验收

已改动原生清单、会话、归档、独立评分和报告接口。四个适配器的具体入口见[数据契约](data-contract.md)，使用方式及授权见[运行指南](edge-matrix.md)。六个 Harness 均已接入首帧和 MCP 工具返回图像。Pi 使用项目适配，其余使用原生 MCP 客户端。第一阶段模型采集统一走 Gateway。τ² 范围为英文文本。AssetOpsBench 以公开场景所需的工具为接入范围，完整场景包及其他工具未验收。无旧版兼容路径。

此次收尾仅静态核对代码，未追加测试或实验。A01–A04、N01–N05 均未验证，未生成评分样例或差异报告。Runtime Viewer 未改动，V01–V08 未执行。采集完整性与开销均待验证。

## 2026-12-20 · Edge v6

虚拟机运行六个原生 Harness，宿主机运行四个 Workload、模型网关和归档服务。部署步骤见[运行指南](edge-matrix.md)，验收条件见[重构方案](Harness远程实验重构方案.md)。

- 固定 SSE 按每个组合三题执行。第 67 项中断后用 `art edge --config configs/remote.toml --output fixed --resume` 补齐。
- 宿主机执行 `art edge-report runs/remote-v6/fixed --require-plan --require-all --require-cgroup --details`。72 项功能通过，72 份归档通过完整性检查，144 次模型请求，72 次工具调用和反馈。详见本机 `runs/remote-v6/fixed-report.json`。
- 真实模型只验证了认证和模型列表，尚未执行推理。采集开销未通过独立对照验收。上述记录不能用来推断真实模型表现或物理设备性能。

## 历史结果的适用范围

v5、v6 归档需使用对应版本的代码复核。旧版 PicoClaw 的 standard200 短健康检查中，优化后请求批次耗时中位变化为 +4.16%，P95 变化为 +12.50%。该测试没有模型推理，不适用于 v6 的开销验收。更早的命令、测试记录和旧版契约可在 Git 历史中查阅。
