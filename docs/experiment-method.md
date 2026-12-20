# Edge 实验方法

## 测量对象

A 只测量 Harness cgroup 及原生后代，另外记录观察组和整机背景。模型 Gateway、固定上游、仿真、任务校验在 B 运行。A 与 B 分别使用本地单调时钟，仅用任务、调用和回执标识关联跨端因果。虚拟机和宿主机共享硬件，不能把两端计数直接相加。B 网关的模型等待含传输、服务排队和推理，无法分离模型服务内部资源。

## 运行与对照

1. 按[运行指南](edge-matrix.md)冻结同一任务集、设备、服务、模型、采集档和版本。每题启动新的原生进程和环境。每个 Workload 验证该操作的结果。单项失败和未启动项均保留，不做 benchmark 全流程评分。
2. 固定 SSE 先行，单独建批次请求真实 API。真实批次可多轮。只有检测到可见正文或工具增量才记录首个有效内容，心跳与角色不计入。缺时间点的原生步骤不推测。通过 VM 网络的时延包含 Windows 转发时需注明。
3. 用 `--require-plan --require-cgroup` 复核。分开看功能、证据和开销。5% 门槛针对同工作量下关闭采集的 Harness，空转与任务分别检查，不能以全机容量为分母。多个开销分项均低于阈值也要看总增量。通过 smoke 不能直接用于性能排名。

## 开销筛查

在同一固定服务上运行以下 A 端对照，示例使用 ZeroClaw 和 PicoClaw 的第一题。每批标签必须唯一。S0 只保留起止和必要的公共计量，S1 启用核心采样，S2 启用完整采样和轻量里程碑。G0 至 G4 分别选择直连默认、直连详细、网关记录、网关仅转发和网关记录加里程碑。全部 G 组关闭周期资源采样。G1 的详细日志依赖版本，ZeroClaw 可启用请求日志，其他接入只使用已接通的事件，不能假定有完整原生载荷。

```bash
for group in S0 S1 S2 G0 G1 G2 G3 G4; do
  .venv/bin/art edge --config configs/remote.toml --control "$group" --harness zeroclaw picoclaw --workload simuhome --task 1 --output "task-$group"
done
for group in S0 S2; do
  .venv/bin/art edge --config configs/remote.toml --control "$group" --idle-seconds 60 --harness zeroclaw picoclaw --workload simuhome --task 1 --output "idle-$group"
done
# B
.venv/bin/art edge-overhead runs/remote-v6/task-S0 runs/remote-v6/task-S2
.venv/bin/art edge-overhead runs/remote-v6/idle-S0 runs/remote-v6/idle-S2
```

空转只支持 ZeroClaw REPL 与 PicoClaw Gateway。在输入前由独立进程等待 FIFO 或就绪标志，每秒读取两个组的累计 CPU 和内存。输入驱动不在空转窗口发送健康检查。空转结束再发送正常题目。就绪不可证实、未取得样本或零分母时标未验证。筛查不自动授予性能资格。正式验收仍需独立计量误差、工作量等价、足够的交替重复、P95 和网络、I/O 的对照，见[方案第 6 节](Harness远程实验重构方案.md)。

## 指标解释

| 指标 | 解释 |
| --- | --- |
| `cpu.stat.usage_usec` | 组累计 CPU 时间。比较同一组起止差值，除以同一窗口墙钟时间可得到平均占用的核数 |
| `memory.current` | 整组内存记账，可能包含文件缓存和内核内存。采样最大值依赖采样间隔 |
| `memory.peak` | 本组存在期间的内核高水位。内核未提供时保留缺失，不能用采样峰值冒充 |
| RSS | 每个进程的驻留内存。相加时共享页可能被重复计算 |
| PSS、USS | 从 smaps_rollup 读取的比例分摊内存及私有内存，适合分析多进程内存构成 |
| 观察开销 | A 独立观察组的 CPU、内存与 I/O，包括 PicoClaw WebSocket 输入驱动。准备、上传、B 的系统监控以及进程内埋点需另看 |
| 应用层字节 | 模型、工具请求体及响应体的计数。未含传输头、TLS 及重传，不等同实际网卡流量 |

默认每 200 ms 读核心计数，2 秒读取 A 的进程明细和整机。B 默认每 2 秒并在起止补采，允许关闭。短操作可能没有周期点。进程消失、无权读取、接口不可用等缺失要与零值区分。组内存均值用相邻采样间的前值估算。分窗 CPU 按有效覆盖时长分摊。进程未全部覆盖时不计算完整进程树 PSS 或 USS 合计。
