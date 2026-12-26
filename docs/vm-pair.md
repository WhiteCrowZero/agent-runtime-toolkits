# 同一台 Windows 电脑上运行两批独立实验

两台 VM 各连接自己的 Windows 转发和 WSL 服务。两套可独立开始、暂停和结束，每套内部串行派发。真实命令集中在[双机真实采集启动](双机真实采集启动.md)。本文说明部署、隔离和固定响应对照。

## 主机与虚拟机

- 两台 Ubuntu VM 各用 2 vCPU、4096 MiB，保持相同的 CPU 拓扑、内核、Node、SDK、采样配置和电源策略。沿用 VMnet8 NAT。克隆时生成独立 MAC，使用不同主机名、系统身份、SSH 主机密钥和 IP 地址。确认两台能同时联网，用 `hostname`、`ip -br addr`、`nproc`、`free -h` 核对。连 SSH 前确认连接的主机。不要共享可写虚拟盘、项目目录、HOME、SDK 或 spool。A2 不保留 A1 的控制密钥和待上传记录。
- 两台均以普通账户运行 [VM 入口](edge-matrix.md#vm-用户委派缺少-io-时)，分别检查 bubblewrap、cgroup v2 及 io 委派。每台只开一个 edge。VM 内各自的进程组和网络端口独立。VMnet8 仍可互访，转发的 peer 过滤只保护该转发入口。需要禁止 VM 互访时在两台来宾侧限制对方 IP，保留到宿主的转发和 SSH，避免改动 Harness 的可用工具和公网访问策略。
- WSL 里用同一份只读代码、题库和依赖，两个独立 serve 进程，各自持有批次、锁、工作进程和临时 HOME。SimuHome 内部服务动态分配回环端口。Unity 使用软件渲染，给每套视觉服务独立的 xvfb-run 和 Mesa 缓存。运行期间避免更新依赖、构建、解压、生成快照、合并和离线评分。
- 两台 VM 共享物理 CPU、缓存、内存带宽、散热和磁盘。先保持系统调度默认值，不假设逻辑核编号能区分物理核。固定插电和散热条件，关闭无关重负载。用 Windows 任务管理器和资源监视器看可用内存、持续硬错误、CPU 频率和磁盘延迟，配合 VM 内 `vmstat 2` 的 si/so、wa 和 `/proc/pressure/{cpu,memory,io}`。只在试跑时观察，正式采集不增加 A 端常驻观察器。若发生持续换页、降频或采样缺失，先停第二批，保留 A 的原配置。
- B 的 `remote/system.jsonl` 是同一个 WSL 系统的背景数据，不能相加或分摊给两套服务。模型请求、工具调用、任务归档仍按各自实例记录。相同模型账户可能共享并发、速率和费用限额。若使用不同凭据，分别传 `--env-file`，启动环境的同名变量优先。控制密钥只用于 A/B 认证。

本机 A2 是链接克隆，依赖 A1 的基础磁盘与快照。两台各自写入增量盘，保留父机快照。A2 的 Ubuntu 主机名为 `agent-runtime-2`，ens33 静态地址 `192.168.136.121/24`，网关和 DNS 均为 `192.168.136.2`。仅 A2 启用了 [art-vmnet8.service](../configs/vm2/art-vmnet8.service)，在网络就绪后向宿主机发送两次 ping 再退出，方便 Windows 识别静态地址。不再需要时可在 A2 用 `sudo systemctl disable art-vmnet8.service` 关闭。

## 准备两个配置

混合冒烟直接使用 [A1 清单](../configs/smoke-vm1-10.toml) 和 [A2 清单](../configs/smoke-vm2-10.toml)。两套都启用三个工具端口，已经完成偏移。先在 WSL 工具集根目录检查。

```bash
.venv/bin/python scripts/vm_pair.py configs/smoke-vm1-10.toml configs/smoke-vm2-10.toml
```

| 冒烟服务 | A1 / B1 | A2 / B2 |
|---|---|---|
| WSL 控制、模型、固定上游 | 17400、17500、17501 | 19400、19500、19501 |
| WSL SimuHome、τ²、ALFWorld | 17101、17102、17103 | 19101、19102、19103 |
| Windows 转发 | 对应端口加 1000 | 对应端口加 1000 |
| 归档根目录 | `runs/smoke-vm1` | `runs/smoke-vm2` |

### 正式批次部署副本

下列示例仅用于 A1 的 QT4 与 A2 的 ALFWorld 正式批次。配置一原样保留。用 [vm_pair.py](../scripts/vm_pair.py) 生成配置二的部署副本。脚本适用于仓库段落式 vm_host TOML 和默认 +1000 转发。写入前重新解析整份文件核对，目标已有文件时拒绝覆盖。题单、模型、采样或端口要改时从原配置另生成新副本并重新分发。续跑使用原副本。

```bash
mkdir -p .runtime
# 只在首次准备且文件不存在时执行
(umask 077; set -C; .venv/bin/python -c 'import secrets; print(secrets.token_hex(32))' > .runtime/remote-vm2.key)
.venv/bin/python scripts/vm_pair.py configs/batch-simuhome-qt4.toml configs/batch-alfworld-real.toml --write-second .runtime/vm2-alfworld.toml
```

已有副本时只检查。脚本检查 TOML 的地址映射、两组端口、密钥和 B 端目录，缺少密钥会提示。它不检查当前监听、Windows 防火墙、VM 地址或两份题单是否有交集。

```bash
.venv/bin/python scripts/vm_pair.py configs/batch-simuhome-qt4.toml .runtime/vm2-alfworld.toml
```

| 项目 | A1 / B1 | A2 / B2 |
|---|---|---|
| WSL 控制、模型、固定上游、工具 | 17400、17500、17501、17101 | 19400、19500、19501、19103 |
| Windows VMnet8 同序端口 | 18400、18500、18501、18101 | 20400、20500、20501、20103 |
| 控制密钥 | `.runtime/remote-v6.key` | `.runtime/remote-vm2.key` |
| A 暂存 | `runs/spool` | `runs/spool-vm2` |
| B 归档及 scores 所在目录 | `runs/run-all-batch` | `runs/run-all-batch-vm2` |
| Mesa 缓存 | `.runtime/mesa` | `.runtime/mesa-vm2` |

把两端共同使用的代码和 `configs/controlled.toml` 同步好。只给 A2 复制其配置副本和控制密钥，两者放在与 B2 相同的相对位置。密钥权限 600，不复制模型环境文件。下面假设项目在来宾的 `~/agent-runtime-lab/agent-runtime-toolkits`，本机 A2 已设为 .121，其他机器按实际地址替换。

本机 A2 已配置好，以下仅供重建时在项目根目录的 Windows PowerShell 执行。

```powershell
ssh.exe user@192.168.136.121 "mkdir -p agent-runtime-lab/agent-runtime-toolkits/.runtime && chmod 700 agent-runtime-lab/agent-runtime-toolkits/.runtime"
scp.exe .runtime/vm2-alfworld.toml .runtime/remote-vm2.key user@192.168.136.121:agent-runtime-lab/agent-runtime-toolkits/.runtime/
ssh.exe user@192.168.136.121 "chmod 600 agent-runtime-lab/agent-runtime-toolkits/.runtime/remote-vm2.key"
```

## 启动与小规模验证

按[混合冒烟启动步骤](双机真实采集启动.md#一并行冒烟)启动两路 Xvfb 服务和转发。两个 B 都把 `--model real --live` 换为 `--model fixture`。以下命令使用固定 SSE，不请求真实模型。

在两台 VM 上分别预检，预计每台 10 项。

```bash
# A1
sh scripts/vm_edge.sh --config configs/smoke-vm1-10.toml --model fixture --harness pi --plan-only
# A2
sh scripts/vm_edge.sh --config configs/smoke-vm2-10.toml --model fixture --harness pi --plan-only
```

保持两台 VM 和两路 B 开机。先单独跑完 A1，再单独跑完 A2。最后两台同时启动并跑批次，保持每台机器自己的题目、顺序和 Harness 一致。每轮使用新标签。

```bash
# A1
sh scripts/vm_edge.sh --config configs/smoke-vm1-10.toml --model fixture --harness pi --output solo1
# A2
sh scripts/vm_edge.sh --config configs/smoke-vm2-10.toml --model fixture --harness pi --output solo2
# A1、A2 分别执行
sh scripts/vm_edge.sh --config configs/smoke-vm1-10.toml --model fixture --harness pi --output both1
sh scripts/vm_edge.sh --config configs/smoke-vm2-10.toml --model fixture --harness pi --output both2
```

一轮只排查明显故障。要判断稳定性，先预热再交替安排单跑与并跑，分别核对各 Workload 的有效重叠样本数。

在 B 用 [vm_interference.py](../scripts/vm_interference.py) 离线筛查。多轮按同样顺序追加四个路径。只读取归档，允许 `--limit`，两次实际执行的案例必须相同。适用于独立启动、完整采样、固定上游、没有重试的新批次。遇到无效归档、失败、缺样、动作变化或启动环境不符先查 `art edge-report <目录> --details --require-cgroup`。常驻实验需另行比较相同顺序的完整进程段。

```bash
b1=runs/smoke-vm1
b2=runs/smoke-vm2
.venv/bin/python scripts/vm_interference.py "$b1/solo1" "$b2/solo2" "$b1/both1" "$b2/both2"
```

- `pairs` 逐项列出 A 自己的变化百分比，正值为并跑增加。CPU 用 cgroup usage_usec，内存用内核峰值，墙钟用 Harness 放行到退出，另列最大采样间隙。两台 A 不互相作分母。结果不包含评分。
- `peer_window_min_pct` 用同一 WSL 启动内的单调时间，从 B 创建运行到收回证据时的最后一次背景采样，估计 A 的进程时间至少有多少比例落在另一批的活动窗口。最保守地把窗口外时间全算给 A。它包括对侧仿真准备和网络等待，只能说明另一套在运行，不能证明两个 A 同时占用 CPU。假设时钟稳定，试跑不能挂起 VM 或让电脑休眠。低于 50% 的对照保留明细，计入 `low_overlap`，排除在顶层 `change_pct` 汇总之外。
- 建议用每台 A 各 Harness 的 CPU、内存峰值和墙钟配对变化中位数绝对值 5% 作为调查线，同时看 P95、样本量、采样间隙及换页。超过调查线、明显长尾、缺样、基线漂移或有效重叠太少时先保持串行。这个筛查与 [采集器 S0/S2 开销验收](experiment-method.md) 分开，不能据此宣布满足 5% 开销目标。
- 固定响应稳定后，再用小规模真实请求观察同账户并发下的 429、重试、首段延迟、超时和总时长。真实模型的工作量会变化。SimuHome 的仿真时间还会受请求等待影响，单看 CPU 和内存不足以排除此类影响。

## 正式运行、续跑与合并

按[真实采集指南](双机真实采集启动.md)切换清单、服务、转发和输出名。每套按各自原配置和原标签续跑。一套中断无需重启另一套。记录并跑时段及先结束一套后留下的单跑尾段。混合冒烟的同名 Workload 使用不同端口，分开复核。下文合并示例只适用于两个独立的正式批次。

两批直接各自复核、评分即可。需要一份浏览归档时，等两边都停止写入后再用 [art merge](edge-matrix.md#合并已归档的批次)。不同 Workload 的路由按原规则保留。相同 Workload 使用不同端口，或模型、预算、采样等不兼容时维持独立归档。不要改历史路由字段强行合并。合并副本仅用于复核，续跑仍用原目录。

```bash
.venv/bin/art merge runs/run-all-batch/simuhome-qt4-real runs/run-all-batch-vm2/batch-alfworld-real --output runs/combined-real --dry-run
```

检查没有非预期的 skipped 和配置冲突后，去掉 `--dry-run` 再执行。两批是不同的工作负载，合并不会消除主机差异或把两台机器变成同一测量环境。
