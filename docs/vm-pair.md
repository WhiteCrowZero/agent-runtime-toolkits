# 同一台 Windows 电脑上运行两批独立实验

A1 → 转发 1 → B1 运行配置一，A2 → 转发 2 → B2 运行配置二。每套保留原来的串行派发、任务顺序、原生工具、sleep、模型预算、采集与续跑逻辑。两批可以独立开始、暂停和结束。先完成现有串行批次，再为并行实验取新标签。以下用 SimuHome QT4 和 ALFWorld Visual 举例，两个题单都完整保留。

## 主机与虚拟机

- 两台 Ubuntu VM 各用 2 vCPU、4096 MiB，保持相同的 CPU 拓扑、内核、Node、SDK、采样配置和电源策略。沿用 VMnet8 NAT。关机后做完整克隆，选复制并生成独立 MAC，使用不同主机名、系统身份、SSH 主机密钥和 DHCP 地址。确认两台能同时联网，用 `hostname`、`ip -br addr`、`nproc`、`free -h` 核对。连 SSH 前确认连接的主机。不要共享可写虚拟盘、项目目录、HOME、SDK 或 spool。A2 不保留 A1 的控制密钥和待上传记录。
- 两台均以普通账户运行 [VM 入口](edge-matrix.md#vm-用户委派缺少-io-时)，分别检查 bubblewrap、cgroup v2 及 io 委派。每台只开一个 edge。VM 内各自的进程组和网络端口独立。VMnet8 仍可互访，转发的 peer 过滤只保护该转发入口。需要禁止 VM 互访时在两台来宾侧限制对方 IP，保留到宿主的转发和 SSH，避免改动 Harness 的可用工具和公网访问策略。
- WSL 里用同一份只读代码、题库和依赖，两个独立 serve 进程，各自持有批次、锁、工作进程和临时 HOME。SimuHome 内部服务动态分配回环端口。Unity 使用软件渲染，给每套视觉服务独立的 xvfb-run 和 Mesa 缓存。运行期间避免更新依赖、构建、解压、生成快照、合并和离线评分。
- 两台 VM 共享物理 CPU、缓存、内存带宽、散热和磁盘。先保持系统调度默认值，不假设逻辑核编号能区分物理核。固定插电和散热条件，关闭无关重负载。用 Windows 任务管理器和资源监视器看可用内存、持续硬错误、CPU 频率和磁盘延迟，配合 VM 内 `vmstat 2` 的 si/so、wa 和 `/proc/pressure/{cpu,memory,io}`。只在试跑时观察，正式采集不增加 A 端常驻观察器。若发生持续换页、降频或采样缺失，先停第二批，保留 A 的原配置。
- B 的 `remote/system.jsonl` 是同一个 WSL 系统的背景数据，不能相加或分摊给两套服务。模型请求、工具调用、任务归档仍按各自实例记录。相同模型账户可能共享并发、速率和费用限额。若使用不同凭据，分别传 `--env-file`，启动环境的同名变量优先。控制密钥只用于 A/B 认证。

## 准备两个配置

从工具集根目录操作。配置一原样保留。用 [vm_pair.py](../scripts/vm_pair.py) 生成配置二的部署副本。脚本适用于仓库段落式 vm_host TOML 和默认 +1000 转发。写入前重新解析整份文件核对，目标已有文件时拒绝覆盖。题单、模型、采样或端口要改时从原配置另生成新副本并重新分发。续跑使用原副本。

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

把两端共同使用的代码和 `configs/controlled.toml` 同步好。只给 A2 复制其配置副本和控制密钥，两者放在与 B2 相同的相对位置。密钥权限 600，不复制模型环境文件。下面假设项目在来宾的 `~/agent-runtime-lab/agent-runtime-toolkits`，示例 A2 地址 .142 必须替换成实际值。

```bash
a2=user@192.168.136.142
repo=agent-runtime-lab/agent-runtime-toolkits
ssh "$a2" "mkdir -p $repo/.runtime && chmod 700 $repo/.runtime"
scp .runtime/vm2-alfworld.toml .runtime/remote-vm2.key "$a2:$repo/.runtime/"
ssh "$a2" "chmod 600 $repo/.runtime/remote-vm2.key"
```

## 启动与小规模验证

以下先用固定响应，不会访问真实模型。每条长驻命令单开终端，切勿在当前串行 B 正运行时重复绑定 B1。

```bash
# WSL B1
.venv/bin/art serve --config configs/batch-simuhome-qt4.toml --model fixture
# WSL B2
xvfb-run -a .venv/bin/art serve --config .runtime/vm2-alfworld.toml --model fixture
```

```powershell
# Windows，两条转发分别限制到对应 VM
python.exe -X utf8 scripts/vm_host_relay.py configs/batch-simuhome-qt4.toml --bind 192.168.136.1 --peer 192.168.136.141
python.exe -X utf8 scripts/vm_host_relay.py .runtime/vm2-alfworld.toml --bind 192.168.136.1 --peer 192.168.136.142
```

```bash
# A1
cfg=configs/batch-simuhome-qt4.toml
# A2 在自己的终端改用下一行
# cfg=.runtime/vm2-alfworld.toml
sh scripts/vm_edge.sh --config "$cfg" --model fixture --plan-only
```

预览预计分别有 900 项和 1644 项。还要在 A1、A2 分别用 `curl -fsS --max-time 3 http://192.168.136.1:18400/healthz` 和 20400 的对应 URL 检查。每台应只能从自己的端口收到控制服务响应。预览只验证控制路径，正式派发还会检查工具和模型服务。以下命令在对应 VM 执行，四次都用不同批次标签。

1. 两台 VM 和两个 B 均开机，另一套空闲。先让 A1 单跑结束，再让 A2 单跑结束。各自的单跑题目和并跑题目完全相同，A1 与 A2 之间无需题目或 Harness 一致。
2. 两台同时运行第二次，确保有实际重叠。视觉环境准备较久，可让 A1 多跑几题覆盖 A2 启动和执行。下例用 Pi，后续按实际使用的 Harness 更换。若要排除开机本身的影响，另测一次第二台关机时的基线。
3. 一轮只排查明显故障。要判断稳定性，先预热，再交替安排“单跑后并跑”和“并跑后单跑”，每轮换标签。尽量每个 Harness 收集至少 10 对有重叠的样本。不要把不同硬件配置、工作负载或进程生命周期混在一起。

```bash
# A1 先单跑
sh scripts/vm_edge.sh --config configs/batch-simuhome-qt4.toml --model fixture --harness pi --limit 8 --output solo1
# A2 等 A1 完成后单跑
sh scripts/vm_edge.sh --config .runtime/vm2-alfworld.toml --model fixture --harness pi --limit 2 --output solo2
# A1 与 A2 分别在各自终端同时启动
sh scripts/vm_edge.sh --config configs/batch-simuhome-qt4.toml --model fixture --harness pi --limit 8 --output both1
sh scripts/vm_edge.sh --config .runtime/vm2-alfworld.toml --model fixture --harness pi --limit 2 --output both2
```

在 B 用 [vm_interference.py](../scripts/vm_interference.py) 离线筛查。多轮按同样顺序追加四个路径。只读取归档，允许 `--limit`，两次实际执行的案例必须相同。适用于独立启动、完整采样、固定上游、没有重试的新批次。遇到无效归档、失败、缺样、动作变化或启动环境不符先查 `art edge-report <目录> --details --require-cgroup`。常驻实验需另行比较相同顺序的完整进程段。

```bash
b1=runs/run-all-batch
b2=runs/run-all-batch-vm2
.venv/bin/python scripts/vm_interference.py "$b1/solo1" "$b2/solo2" "$b1/both1" "$b2/both2"
```

- `pairs` 逐项列出 A 自己的变化百分比，正值为并跑增加。CPU 用 cgroup usage_usec，内存用内核峰值，墙钟用 Harness 放行到退出，另列最大采样间隙。两台 A 不互相作分母。结果不包含评分。
- `peer_window_min_pct` 用同一 WSL 启动内的单调时间，从 B 创建运行到收回证据时的最后一次背景采样，估计 A 的进程时间至少有多少比例落在另一批的活动窗口。最保守地把窗口外时间全算给 A。它包括对侧仿真准备和网络等待，只能说明另一套在运行，不能证明两个 A 同时占用 CPU。假设时钟稳定，试跑不能挂起 VM 或让电脑休眠。低于 50% 的对照保留明细，计入 `low_overlap`，排除在顶层 `change_pct` 汇总之外。
- 建议用每台 A 各 Harness 的 CPU、内存峰值和墙钟配对变化中位数绝对值 5% 作为调查线，同时看 P95、样本量、采样间隙及换页。超过调查线、明显长尾、缺样、基线漂移或有效重叠太少时先保持串行。这个筛查与 [采集器 S0/S2 开销验收](experiment-method.md) 分开，不能据此宣布满足 5% 开销目标。
- 固定响应稳定后，再用小规模真实请求观察同账户并发下的 429、重试、首段延迟、超时和总时长。真实模型的工作量会变化。SimuHome 的仿真时间还会受请求等待影响，单看 CPU 和内存不足以排除此类影响。

## 正式运行、续跑与合并

真实模型会计费。停止固定响应服务，两端把 `--model fixture` 同时换为 `--model real --live`，用新标签。正式全批去掉例子里的 `--harness pi --limit N`。每套按各自原配置和原标签 `--resume`，一套中断无需重启另一套。保留每套 VM 配置、工作负载、并跑时段和异常记录，注意先结束的一套会留下单跑尾段。

两批直接各自复核、评分即可。需要一份浏览归档时，等两边都停止写入后再用 [art merge](edge-matrix.md#合并已归档的批次)。不同 Workload 的路由按原规则保留。相同 Workload 使用不同端口，或模型、预算、采样等不兼容时维持独立归档。不要改历史路由字段强行合并。合并副本仅用于复核，续跑仍用原目录。

```bash
.venv/bin/art merge runs/run-all-batch/qt4-real runs/run-all-batch-vm2/visual-real --output runs/combined-real --dry-run
```

检查没有非预期的 skipped 和配置冲突后，去掉 `--dry-run` 再执行。两批是不同的工作负载，合并不会消除主机差异或把两台机器变成同一测量环境。
