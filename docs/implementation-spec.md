# 当前实现说明

`art` 与 `agent-runtime-toolkits` 使用同一组子命令。命令定义见 [cli.py](../src/agent_runtime_toolkits/cli.py)。当前实验只走 Edge 路径。

## 实验生命周期

当前实验从 [CLI](../src/agent_runtime_toolkits/cli.py) 进入 v7。旧执行器保留供回归测试和历史代码检查，未提供清单的命令不会回退到旧执行器。

1. [plan.py](../src/agent_runtime_toolkits/remote/plan.py) 校验部署、地址、选择、固定或真实模式和控制认证。[scenes.py](../src/agent_runtime_toolkits/remote/scenes.py) 枚举原生任务并冻结题目 ID、输入文件可用性和能力要求。控制服务按输入顺序编号，输出标签只能在 B 配置的根目录内使用。一个服务实例同一时刻只接受一个活动批次。
2. [server.py](../src/agent_runtime_toolkits/remote/server.py) 为每个角色开启 HTTP 监听器。A 调用 `POST /v1/batches` 和 `POST /v1/batches/{id}/next`。B 内部用独立授权调用 Workload 的 `POST /v1/sessions`、`POST /v1/sessions/{id}/result` 和 `DELETE /v1/sessions/{id}`。仅 B 与内部 [worker.py](../src/agent_runtime_toolkits/edge/worker.py) 使用管道。
3. [client.py](../src/agent_runtime_toolkits/remote/client.py) 创建临时 HOME、启动脚本及同级的 Harness 与观察组。用 exec 将 Python 进程替换为 [meter.c](../src/agent_runtime_toolkits/remote/meter.c) 的编译产物。C 进程将子进程迁入组并验证，启动计量后放行，PicoClaw 的输入驱动留在观察组。测量结束后 exec 回到 Python 读取最终计数、回收分组并上传。
4. Harness 使用独立的短期授权路径向模型 Gateway 发送流式请求，工具通过 MCP 访问被分配的 Workload。ALFWorld 的两条路径均经 A 观察组中的单题本地转发进程，分离 MCP 图片并在模型决策时附加最新一帧。MCP 和 JSON 请求按会话、操作名和可用的稳定 ID 去重。跨节点不比较单调时间。内部 WebSocket 是 PicoClaw 输入通道。
5. [stream.py](../src/agent_runtime_toolkits/remote/stream.py) 将模型请求发往固定 SSE 上游或 HTTPS 模型，重建最少的传输头，逐块转发，复用同一 run 可用的上游连接。模型凭据只注入 B 的上游请求。128 块的非阻塞队列交给旁路解析线程，记录首段文本和工具增量、结束原因、已知用量、缺失字节及受影响的块范围。受控组使用 [comparison.py](../src/agent_runtime_toolkits/remote/comparison.py) 统一生成参数、流式用量和可见工具，并核对决策预算。
6. A 在任务外发送 `PUT /v1/runs/{id}/evidence`。[evidence.py](../src/agent_runtime_toolkits/remote/evidence.py) 检查、解码和关联证据，生成每题 manifest。B 更新索引后才确认，A 收到确认后删除暂存。按 run_id 幂等补传，重复上传返回首次确认结果，最大请求体 64 MiB。活动租约和上传确认表在内存中，服务重启不能恢复在途会话。批量分片及跨主机分散部署尚未完成。

7. 在关闭环境前，B 向 worker 提交最终可见回答和模型回合，冻结原生输入及在线结果。封存后自动发布可用的在线结果。[evaluation.py](../src/agent_runtime_toolkits/remote/evaluation.py) 管理离线调用、原子发布和只读关联，具体接口见[数据契约](data-contract.md)。

## 公共工具

| 命令 | 用途 |
| --- | --- |
| `art edge`、`art evaluate`、`art edge-report` | 串行运行及报告，参数见[运行指南](edge-matrix.md) |
| `art doctor --format json` | 检查宿主能力和可用的 Docker 服务，不代表已获得委派 |
| `art doctor --probe` | 用本地镜像运行 Docker 限额探针 |
| `art check-config PATH`、`art calibrate PATH` | 校验或运行独立 Docker 校准 TOML |
| `art smoke` | 本地归档自检 |
| `art --data-root DIR inspect REF`、`verify REF` | 读取、验证单条归档。v7 使用独立的 edge-report |
| `art --data-root DIR recover --dry-run` | 检查中断记录。显式 `--apply` 才会尝试封存失去所有者的记录 |

直接使用 `.venv/bin/python -m agent_runtime_toolkits.collectors --output /tmp/art-meter --interval-ms 200 -- sleep 1` 可诊断一个本地根进程。独立采集与 Edge v7 的 Harness 组测量有不同边界。

`scripts/calibrate_collectors.py` 使用[随包提供的负载与验证器](../src/agent_runtime_toolkits/calibration)进行 Docker 校准。亦可通过 `art calibrate PATH --benchmark-root DIR` 使用 `DIR/calibration/` 下的同名脚本。`scripts/measure_gateway.py`、`scripts/measure_claws.py` 和 `scripts/claw_report.py` 保留常驻开销对照。各自的参数请用 `--help` 查看。项目也保留 [eBPF 读取器](../ebpf/README.md) 及公共容器采集实现。AssetOpsBench 的临时 CouchDB 容器由 B 管理，不纳入 A 的计量组。
