# 当前实现说明

`art` 与 `agent-runtime-toolkits` 使用同一组子命令。命令定义见 [cli.py](../src/agent_runtime_toolkits/cli.py)。当前实验只走 Edge 路径。

## 实验生命周期

1. [runner.py](../src/agent_runtime_toolkits/edge/runner.py) 校验选择、预算和续跑条件。[delegation.py](../src/agent_runtime_toolkits/edge/delegation.py) 检查已有委派，或通过随包附带的 `delegate.sh` 请求 systemd 用户服务运行同一条命令。服务先把主控移入 observer 子组，在本服务范围内开启控制器。不会给实验设置新的 CPU 或内存上限。
2. 选择的 Harness、Workload 和题号依次做笛卡尔积。每批持有独占写锁，计划和索引写在批次根目录。只允许固定响应批次用同一计划续跑。
3. 每题新建归档和两个临时 HOME。先启动 Workload 并取得操作，再启动回环网关和选定 Harness。两侧在执行目标程序前进入各自的新组。[scope.py](../src/agent_runtime_toolkits/collectors/scope.py) 核对 PID 成员资格，读取起止计数并回收子组。启动错误会保留失败证据。
4. [gateway.py](../src/agent_runtime_toolkits/edge/gateway.py) 只允许约定工具，按流式调用 ID 核对执行次数、结果和反馈。网关负责重试、费用估算和模型密钥。任务执行与模型调用分开计时。
5. [collection.py](../src/agent_runtime_toolkits/edge/collection.py) 管理采样和工具快照，停止后汇总回执、事件与上下文，封存原始文件。[report.py](../src/agent_runtime_toolkits/edge/report.py) 从磁盘复核计划、归档、资源组、流式请求和工具证据。参见[数据契约](data-contract.md)。

## 公共工具

| 命令 | 用途 |
| --- | --- |
| `art edge`、`art edge-report` | 串行运行及报告，参数见[运行指南](edge-matrix.md) |
| `art doctor --format json` | 检查宿主能力和可用的 Docker 服务，不代表已获得委派 |
| `art doctor --probe` | 用本地镜像运行 Docker 限额探针 |
| `art check-config PATH`、`art calibrate PATH` | 校验或运行独立 Docker 校准 TOML |
| `art smoke` | 本地归档自检 |
| `art --data-root DIR inspect REF`、`verify REF` | 读取、验证单条归档。Edge 使用批次目录和索引中的 reference |
| `art --data-root DIR recover --dry-run` | 检查中断记录。显式 `--apply` 才会尝试封存失去所有者的记录 |

直接使用 `.venv/bin/python -m agent_runtime_toolkits.collectors --output /tmp/art-meter --interval-ms 200 -- sleep 1` 可诊断一个本地根进程。独立采集与 Edge 正式双组测量有不同边界。

`scripts/calibrate_collectors.py` 保留 Docker 校准，`scripts/measure_gateway.py`、`scripts/measure_claws.py` 和 `scripts/claw_report.py` 保留常驻开销对照。各自的参数请用 `--help` 查看。项目也保留 [eBPF 读取器](../ebpf/README.md) 及公共容器采集实现。当前 Edge 主机路径不创建 Docker 任务容器，也不启动该容器探针。
