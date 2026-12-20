# Edge 实验数据契约 v6

`plan.json` 冻结部署方式、三元组顺序、题目与数据摘要、模型、路径、采集档、控制组和超时。每个 case 用独立 run_id。批次分母来自计划。活动索引为 `batch.jsonl`，固定响应续跑保留原索引和旧目录。v6 单独复核一批，不混算固定与真实模式。

| 相对单题目录的路径 | 用途 |
| --- | --- |
| `manifest.json`、`result.json` | v6 版本、run 标识、文件摘要、功能与采集状态。清单校验可发现损坏，未提供独立签名 |
| `environment.json`、`config.resolved.json` | A/B 的主机名、boot_id、内核和时钟对、配置摘要、场景、路由模式。完整配置见批次计划 |
| `instances/<h>/resources/light.jsonl` | A 单调纳秒、序号、实际读取时长、cpu_us、user_us、system_us、memory_bytes |
| `instances/<h>/resources/processes.jsonl` | 组及观察组原始内核计数，PID 与启动 tick、线程、上下文切换、RSS/PSS/USS、进程 I/O、缺失项及 smaps 读取耗时 |
| `instances/<h>/resources/seconds.jsonl` | 以首个 A 快速点为起点的秒窗，记录点数、覆盖时长、时间加权内存、采样最大值和按时长分摊的 CPU 估值。超过两倍周期的空档不补点 |
| `instances/<h>/trace/events.jsonl`、`links.jsonl` | 本地事件、时间来源、附近样本及偏差，模型请求 ID → tool_call_id → invocation_id → receipt → 下一次请求 |
| `observer/meter.json`、`observer/control.jsonl` | A 分组及起止计数、原生事件、退出状态、版本、采样器和控制请求。运行时二进制摘要不代表所有 SDK 依赖 |
| `system.jsonl`、`remote/system.jsonl` | A 整机原始内核源和 B 可选整机背景。两端时钟、设备、归属独立 |
| `requests.jsonl` | B 应用层请求字节、模型输入、可见输出、工具参数、状态、首末增量、用量来源、估价、连接复用及错误。时间表示网关读写。缺用量不等于免费 |
| `tools.jsonl`、`remote/network.jsonl` | B 的调用、动作、结果、回执，工具 HTTP 及证据上传的应用层字节。整机网卡流量不能当作 Harness 字节 |

`functional_pass` 需要进程完成、模型结束、指定操作成功及工具结果进入后续上下文。固定响应还检查两次成功的模型请求和一次执行。真实模型允许多轮。无工具或关联不明会保留证据。故意关闭网关或内容捕获的对照只报告 control 状态，不能伪装完整轨迹。

`collection_complete` 是当前最小证据检查，包含可核验组、快采、进程内存、I/O、系统和模型回执等。详细字段仍可能缺失。检查 `missing`、`skipped`、`collection_issues` 和原生事件实际覆盖。报告按磁盘证据重算，分别统计缺项、归档损坏和功能失败。运行通过不自动通过开销验收。当前 smoke 一律 `overhead_verified=false`、`measurement_eligible=false`、`benchmark_scored=false`。
