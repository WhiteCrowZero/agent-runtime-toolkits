# Edge v7 两端部署与运行

## 选择运行模式

B 端仍按原命令启动。以下命令在 Linux 或 WSL 的 A 端运行，共用同一份固定 SSE 配置。示例中每个命令只派发一个 Harness 的两道视觉题。

```bash
.venv/bin/art edge --config configs/remote.toml --workload alfworld-visual --harness pi --limit 2 --lifecycle resident --output visual-resident
.venv/bin/art edge --config configs/remote.toml --workload alfworld-visual --harness pi --limit 2 --lifecycle isolated --output visual-isolated
```

- 可选 `--lifecycle resident` 按 Workload、Harness 分组，每题切换会话，进程和目录可跨题保留。异常重建另计。
- 默认 `isolated`。全部组合按种子打乱，每题新建 Harness、目录、资源组及 Workload 进程，包括视觉仿真器。
- `--limit` 按整个批次计数。批次暂停或本次调用结束会回收进程，续跑创建新进程。切换模式、修改顺序或使用改造前计划时另开批次。
- 在 B 端查看 `art edge-report <批次目录> --details --json`。常驻模式下同组连续成功的两题应有相同的 `process_id`、递增的 `sequence`、不同的 `run_id`。视觉任务的 `workload/native/input.json` 中检查 `simulator.reused`、`worker_pid` 和 `prepare_ns`。固定 SSE 仅验证链路。
- 三组独立 A/B 可使用不同的控制、网关和工具端口。一组负责一个 Workload，合并时按 Workload 保留路由，仍校验实验模式、生命周期、模型、采集参数等共同设置。


[A 端](../src/agent_runtime_toolkits/remote/client.py)运行原生 Harness、必要驱动和独立采集器。[B 端](../src/agent_runtime_toolkits/remote/server.py)管理计划、模型 Gateway、固定 SSE 服务和所选 Workload 服务。当前版本的 B 端由同一进程启动不同的 HTTP 监听器，环境在各自的解释器中运行。控制、工具、模型走不同路由。尚未验证将各服务拆到多台物理服务器。

## 清单与安装

A 端允许框架提供的文件读写、Shell 等[原生工具](harness-integration.md)，部分框架也会暴露网络工具。A 端使用 bubblewrap 隔离文件系统。Ubuntu 可用 `sudo apt install bubblewrap` 安装。用实际运行账户在工具集根目录执行 `.venv/bin/python -c "from agent_runtime_toolkits.edge.sandbox import preflight; preflight()"`。实际执行会在领取批次前预检，工具缺失或系统禁止相应命名空间时停止。仅做计划预览不会验证隔离。

外部 `../workloads` 和评分材料只需放在 B。保留工具集自身的 `src/agent_runtime_toolkits/workloads` 模块。A 的 SDK 目录与 spool 分开，SDK 使用真实目录，内部避免放置密钥、私有数据和无关挂载。常驻模式同一进程跨题共用工作目录，网络仍连通。建议在专用 VM 上运行，避免将无关凭据放在该账户可读的位置。切换工具策略时同步两端代码，重启 B 端服务并使用新批次名。

两端在各自项目根目录运行 `uv sync --locked`。路径相对于命令的工作目录。配置参考 [remote.toml](../configs/remote.toml)。在 B 单独生成控制密钥，用已认证的通道将这一个文件放到 A 的同一相对位置，限制文件权限。勿复制模型密钥。已有控制密钥时沿用原文件。

```bash
mkdir -p .runtime
(umask 077; set -C; .venv/bin/python -c 'import secrets; print(secrets.token_hex(32))' > .runtime/remote-v6.key)
```

- A 的 `deployment.edge.harness_root` 下准备六个外部项目。检查 `node -v`，本次使用 Node 24。另需 C 编译器、Linux procfs、cgroup v2。具体入口见[接入指南](harness-integration.md)。
- B 的 `deployment.server.workload_root` 下准备所选的外部项目及各自的 .venv。选择 ALFWorld 时需要已有 Unity 文件、数据和 X11。使用 `xvfb-run -a` 可提供虚拟显示。仅常驻模式下，B 端首次领取视觉任务时启动 Worker 和 Unity，之后保留进程与渲染缓存。每题重新构建 Thor 包装层、专家、控制器及评分状态，按原生轨迹重置场景。初始化或工具发生致命异常、未完成结算时丢弃 Worker。归档的 simulator 记录复用状态、Worker PID 和准备时间。
- 每个环境显式声明 `task_set`、`evaluation = "native"` 和 `tasks`。任务选择使用 `"all"` 或原生字符串列表，如 `["qt3_feasible_seed_1"]`。命令行只能进一步缩小范围。SimuHome 的 `all` 排除 QT4，另用[独立清单](remote-config.md#选择清单)显式选择。A 不读取题库。B 按请求枚举所选 Workload。
- `vm_host` 表示 VM 与宿主机。A 拒绝本机、回环和通配地址。`local_http` 供同机独立端口调试。仅受控网络显式开启 `allow_http`。HTTPS 需在 B 前配置 TLS 终止和客户端信任，禁用流缓冲及路径日志。授权路由仅在对应任务有效。
- 默认 A 请求 systemd 用户委派。也可指定 `ART_CGROUP_PARENT` 为可写的现有委派父组，预先开启 cpu、memory、pids，完整 I/O 需要 io。缺 io 时记录降级。若用户树没有 io，可在管理员授权下使用下文的临时系统服务。WSL 无委派时仅允许 `local_http` 固定模式显式传 `--diagnostic-root-pid` 做功能诊断，v7 此时没有组采样，复核不能通过 `--require-cgroup`。

### Windows + WSL

[双机混合冒烟与正式启动命令](双机真实采集启动.md)。同一台电脑同时运行两份独立配置时，见[双 VM 与两个独立 B 的部署和干扰检查](vm-pair.md)。

示例在 WSL 监听 127.0.0.1 的 17400、17500、17501、17101～17103，Windows 在 VMnet8 接口以端口加 1000 的方式转发，仅接受指定的 VM。将两端清单里的地址换成实际值。在 Windows 使用 Python 3.11 以上运行以下命令，完成后 Ctrl+C 停止转发。无需更改系统防火墙或 SSH 配置。

```powershell
python.exe scripts/vm_host_relay.py configs/remote.toml --bind 192.168.136.1 --peer 192.168.136.141
```

转发脚本持续持有活动连接任务。正常半关闭仍转发反向响应，连接重置会取消另一方向的转发，Ctrl+C 停止监听并清理活动连接。更新脚本后需重启转发进程，建议在批次间进行。

独立 Linux 服务器直接绑定实验网络接口，将清单中的外部地址和监听端口配成一致即可。使用代理时保持原路径和 SSE 字节流。模型网关直接连接上游，详见[服务端派发超时](#服务端派发超时)。

### VM 用户委派缺少 io 时

在 VM 仓库根目录以普通用户执行下列命令。入口优先使用已获 AppArmor 授权的专用 bubblewrap（可用 ART_BWRAP_DIR 指定目录）。实际执行用 sudo 创建临时系统服务，服务内仍以调用者身份运行，必须成功委派 io。无需修改全局用户命名空间开关。预览不创建服务。

~~~bash
sh scripts/vm_edge.sh --config configs/smoke.toml --plan-only
sh scripts/vm_edge.sh --config configs/smoke.toml --output isolated-smoke
~~~

也可以手动执行下面的步骤。

在 VM 的工具集目录启动临时服务。命令以当前用户身份运行。以下 shell 在服务退出时一并回收。进入后设好 Node 24 的 PATH，再运行 A 的命令。

```bash
sudo systemd-run --wait --pty --same-dir --uid="$(id -un)" -p Delegate=yes -p IOAccounting=yes /bin/bash
export ART_CGROUP_PARENT=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)
mkdir "$ART_CGROUP_PARENT/observer"
echo 0 > "$ART_CGROUP_PARENT/observer/cgroup.procs"
echo "+memory +cpu +pids +io" > "$ART_CGROUP_PARENT/cgroup.subtree_control"
```

## 受控对比组

仓库内的实验清单通过 `experiment.comparison_file` 共同读取 [controlled.toml](../configs/controlled.toml)。两端从项目根目录启动，保持清单与公共文件一致。修改后重启 B 的 serve 并使用新 `--output`。旧计划和新计划不能混跑。

- 统一窗口 131072 token，其中预留输出 16384。温度 0、top_p 1、推理强度 high。Gateway 统一 Agent 请求参数。各 Harness 的原生系统提示、推理历史和文本压缩策略保留。
- 每题最多 999 轮 Agent 决策，ALFWorld 另设 64 轮兜底，原生环境仍在成功或 50 个动作后结束。一次决策可有多个工具调用。重试和 OpenHands 摘要不占决策轮次。
- ALFWorld 固定使用当前一张图和文本历史。A 的观察组运行单帧转发进程，B 在转发前核对当前回执及图像。采集结果中的 Harness 资源不含该进程，端到端时间包含转发开销。详见[实验方法](experiment-method.md)。
- `--plan-only` 与正式派发前检查公共参数、所选 Harness 入口文件、运行时和两端设置。A 优先选用 PATH 中的兼容 Node，否则检查 NVM 下的 24.x。B 继续检查视觉声明、数据、Unity 和 DISPLAY。预检不请求模型，无法证明端点会接受或执行每个采样参数。
- `models.real.context_capacity` 和 `output_capacity` 可填写已确认的端点容量。声明不足会在启动前报错。未声明时只检查实验预算本身。模型返回用量后，输入超过 114688 或输出超过 16384 的任务标记失败，不再转发新请求。没有用量时无法复核实际 token 数。

## 计划与运行

两端配置都使用 `experiment.mode = "benchmark"`。默认 `trials = 1`，各轮复用指定的 `seed`，只有 trial 编号递增。SimuHome 初态使用原生 episode 内的 seed。每个任务的具体限制由原生协议及显式运行参数决定。

| Workload | task_set | 运行要求 |
|---|---|---|
| SimuHome | `snapshot` | 加载 `data/benchmark/*.json`。每题独立启动本地模拟器，使用上游工具。向量检索 `get_cluster_doc` 需在真实模式下[显式启用](remote-config.md) |
| τ² Telecom Solo | `telecom_solo_base` | B 端使用 `tau2-bench/data/tau2/domains/telecom` 的英文工单、策略和数据库。114 题均由 Agent 独立操作，离线规则评分 |
| ALFWorld Visual | `visual_eval` | valid_seen、valid_unseen 视觉筛选。六个 Harness 均已接入视觉输入，需要支持图片的模型、X11 及本地 Unity。当前清单声明 `models.real.vision = true`，换模型时需核对实际能力 |

```bash
# B，清单含视觉任务
xvfb-run -a .venv/bin/art serve --config configs/remote.toml
# A，完整计划预览会列出缺失和不支持项
.venv/bin/art edge --config configs/remote.toml --plan-only
.venv/bin/art edge --config configs/remote.toml --harness pi --workload simuhome --task qt3_feasible_seed_1 --output one
# B
.venv/bin/art evaluate runs/run-all/one --plan-only
.venv/bin/art evaluate runs/run-all/one --missing-only --aggregate
.venv/bin/art edge-report runs/run-all/one --require-plan --details
```

`art edge --plan-only` 显示总数、各 Workload 的可执行数和阻塞数，另列去重后的 LLM 判分题数，每组最多列出五种原因及代表任务。指定任务 ID 时仅构建所选场景，共享索引仍按需读取。只有选择完整题集时才统计全部候选题，按 ID 选题不满足 `--require-all`。

### 单独运行 τ² Telecom Solo

`tau2-bench` 只接受 `telecom_solo_base`。同一清单在两端更新，重启 B 端服务，并使用新批次名。旧对话批次保留原归档，不与 Solo 混跑或用 Solo 重评。以下命令默认走固定 SSE，单题执行阶段默认限时 900 秒。首次试跑一项后可续跑剩余项。

```bash
# B
.venv/bin/art serve --config configs/remote.toml
# A
.venv/bin/art edge --config configs/remote.toml --workload tau2-bench --plan-only
.venv/bin/art edge --config configs/remote.toml --workload tau2-bench --output telecom-solo --limit 1
.venv/bin/art edge --config configs/remote.toml --workload tau2-bench --output telecom-solo --resume
# B
.venv/bin/art evaluate runs/run-all/telecom-solo --missing-only --aggregate
.venv/bin/art edge-report runs/run-all/telecom-solo --details
```

### 分批采集与断点续跑

两端进度日志均显示序号、Harness、Workload、原生任务 ID 和 trial，例如 `000001-pi-simuhome-qt2_feasible_seed_1-1 ok`。目录名和断点仍使用原 case。若执行完成但采集不完整，日志会在 `ok` 后列出 `[collection: ...]`。先检查缺失项，避免直接重跑产生费用。

B 端在任务测量结束后同步归档文件和目录，再原子发布 `manifest.json`，最后同步批次索引。真实模式续跑时跳过单项损坏的归档并报告失败，避免自动重复调用付费模型。

A、B 两端更新到同一版本。真实和固定模式都默认续跑，未指定 `--output` 时使用配置文件名去掉最后一个扩展名作为批次名。例如 `configs/smoke-vm1-10.toml` 对应 `smoke-vm1-10`。旧版的时间戳目录和自定义目录需显式指定原名。首次运行自动创建批次。加 `--resume` 会要求原批次存在，可防止输错名字时新建实验。独立重复实验请使用新名字。

```bash
# A 端，B 端按原配置启动 serve。第一次最多派发 100 项
.venv/bin/art edge --config configs/remote.toml --model real --live --output experiment-01 --limit 100
# 下次最多再派发 200 项，重启后也可用
.venv/bin/art edge --config configs/remote.toml --model real --live --output experiment-01 --resume --limit 200
# 继续剩余项
.venv/bin/art edge --config configs/remote.toml --model real --live --output experiment-01 --resume
```

- `--limit N` 限制本次派发数。一个 Harness、Workload、原生任务及 trial 的组合算一项，初始化失败也占一项。未指定时跑完剩余队列。单项可能多次调用模型，派发上限不能限制费用。
- 保留 B 端整个批次目录。重启后启动原服务，在 A 端重复命令即可。选题、模型、采集配置等冻结计划必须相同。启动时显示总量、完成、失败、待派发和本次计划数。方括号表示原计划序号。
- 归档复核通过且执行完成就跳过，包括评分为零、尚未评分或采集指标不完整的项。真实模式保留普通执行失败，使用 `--retry-failed` 才将失败项和损坏项与未执行项一起按原顺序派发。真实模式默认隔离复核失败的单项，列出前 10 个案例编号并计为失败，继续执行其余待派发项。不会把损坏记录改成成功。冻结计划不匹配、身份冲突或索引中间损坏仍会停止派发。固定模式沿用自动重试。重试保留历史尝试，可能再次计费。
- 采集中按一次 Ctrl+C，等待当前中断记录上传完成。中断项下次从该项开头执行。若突然断电，B 端尚未完成归档的请求可能再次计费。只有 A 端断线且 B 端仍有活动任务时，先尝试补传，或等租约到期再续跑。不要同时启动多个客户端操作同一批次。
- A、B 需同时更新并重启服务。批次运行中，派发或上传连续三次通信失败后，A 用原派发 ID 或运行 ID 请求 B 确认。已归档的返回原回执。已派发但 A 未领到的记为 `dispatch_failed`，上传未到达的记为 `upload_failed`，随后继续下一题。A 会保留降级上传的暂存目录以便检查，已封存的失败记录不会通过补传覆盖。B 暂时不可达时 A 会打印重连进度，重试间隔最多 30 秒。B 重启导致会话失效时，核对原批次后用 `--resume` 继续。
- A 意外退出或长时间断线时，B 在最后一次进展后约 660 秒回收租约，记录 `lease_expired`。原客户端重连后可领下一题。另行续跑会重新派发过期项，可能再次计费。正常上传的 `idle_timeout` 是单题执行失败，真实模式不会自动重跑。
- Gateway 采集线程退出或超时会标记轨迹不完整，服务端系统采样异常标记 `server_sampling`。独立模式采集器无法写报告或恢复 cgroup 时会回到客户端，记录当题异常。请检查汇总中的采集完整数。
- 单题执行失败不终止队列。客户端输出最后的完成、失败与待执行数。有失败项时最终退出码为 1，检查进度后再决定是否重试。采集是否完整请另用 `edge-report --require-grid --require-cgroup --details` 检查，评分状态单独核对。

单独补评不需要启动 A。小清单 [smoke.toml](../configs/smoke.toml) 默认选 SimuHome、τ² Telecom Solo 和 ALFWorld Visual 各一道题，六个 Harness 单轮共 18 项。详见[配置手册](remote-config.md)。

### 合并已归档的批次

在存放归档的机器上，等采集和评分写入结束后执行。输入是各自含 `plan.json`、`batch.jsonl` 的 v7 批次目录。合并不启动服务、不调用模型、不补评。

```bash
.venv/bin/art merge runs/part1 runs/part2 --output runs/combined --dry-run
.venv/bin/art merge runs/part1 runs/part2 --output runs/combined
.venv/bin/art edge-report runs/combined --details
```

- 按参数顺序和各自计划顺序复制每个案例最后一条索引指向的运行。保留执行失败的归档。缺少索引或活动目录的项列入 `skipped`，历史尝试留在来源批次。重复 run_id、损坏的归档或不兼容的模型、模式、采集配置会中止合并。
- 新批次从 000001 编号，使用新 batch_id 和原 run_id。默认从各来源同级的 `scores` 复制单题评分到目标同级的 `scores/<新批次ID>/`。原批次汇总只适用于原成员，不复制。查看评分时同时打开新批次和评分目录。
- 推荐使用新目录。若目标仅含作为输入的直接子批次及对应的 scores，工具会在验证副本后将旧目标改名为同级的 `目录名.backup-随机编号`，并输出备份路径。其他非空目标会被拒绝。需要继续组合时，把上次合并结果也作为输入并指定新目标。继续采集仍用原始批次。

## 费用和失败处理

- Agent 模型在 B 参照 [.env.example](../.env.example) 配置。使用真实模型时 B 在 `serve` 后追加 `--model real --live`，A 在 `edge` 后追加 `--model real --live`。401、403、404 会暂停派发。首次成功前收到 400 时，若诊断明确指向单题的上下文超长、工具调用格式、推理内容或图片数据问题，只影响当题。其他首次成功前的 400 仍暂停派发。修复配置后重启服务再续跑。上传中断可在同一服务存活时用原配置及 `--upload-only runs/spool/对应目录` 补传。
- Agent 和需要模型的 Judge 共用模型设置。固定 SSE 批次的 Judge 在本地返回固定结果。真实批次按实际请求计费。
- B 端 `evaluate` 从批次计划读取模式。真实批次需要模型评分时，与 `serve` 一样默认读取项目根目录的 `.env`，系统环境变量优先。可用 `--env-file 路径` 指定其他文件。新批次会核对模型名、协议和上游地址。旧批次缺少路由信息时只能核对模型名。请保留同一份凭据，归档不保存密钥。
- SimuHome 保留三票机制，同一模型调用三次。τ² Telecom Solo 无需 Judge。模拟 Judge 标为 `fixture`，仅验证流程。

## 单独查看 LLM 判分题

B 端可在评分前后查看清单。下例从一个已有批次中抽查 10 条真实判定。将批次目录换成实际路径。

```bash
.venv/bin/art edge-report runs/run-all/one --judge-only
.venv/bin/art edge-report runs/run-all/one --judge-only --sample 10 --seed 42
```

- `--judge-only` 列出评分规则涉及 LLM 的全部计划项，含未执行、未评分、模拟和提前结束的项。每个 Harness、题目和 trial 各一行。加 `--json --details` 可查看题面、最终回答和已有评分。批次校验与退出码仍按整个批次计算。
- `--sample N` 仅抽取已完成、归档有效且能从已选评分中确认真实 Judge 判定的运行，不放回，数量不足时全部返回。默认随机，指定 `--seed` 可在同一批次、同一评分选择下复现。抽样时加 `--json` 可查看完整详情，`episode_file` 可查看完整动作和反馈，`score_file` 可查看评分结果，`input_file` 指向本地受限的原生评分输入。多组评分先用 `--evaluation-group` 选择。
- 不重新评分，不修改归档，不调用模型。τ² Telecom Solo 不计入 Judge 清单。

## 评分和复核

使用 --details 可查看每题启动与执行耗时、CPU 时间和采样内存峰值。--require-cgroup 要求归档可复核、资源组已验证且采集完整。

默认评分目录为批次目录的同级 `scores/<batch_id>/`。若移到其他位置，给 `evaluate` 和 `edge-report` 同时传 `--scores-root DIR`。离线评分只在可信的上游目录运行，默认 `--workload-root ../workloads`。运行和评分原件含受限任务信息，不应直接公开。

- `evaluate` 默认只处理每个计划位置最后一次尝试，与报告和汇总一致。若要查看或补评历史尝试，显式传入 `--run-id ID`。未上传的运行不在索引内。
- `--plan-only` 只列预期动作及 Judge 需求。默认执行策略与 `--missing-only` 相同，沿用已完成报告。缺凭据或模式不支持的任务标记 blocked，补齐条件后可再次补缺。
- `--retry-failed` 处理失败或受阻项。若 Judge 是否扣费不明，先核对供应商账单。确认需要再次请求才用 `--run-id ID --reevaluate`。每次重评创建新 ID。在线专用题只能重新发布已保存结果。
- `--aggregate` 按计划成员生成独立原生汇总，缺题、缺 trial 或配置不一致时不给汇总。若有多组有效结果，用 `--evaluation-group GROUP` 指定 `--json --details` 列出的 group。
- `edge-report` 只读。默认读取计划，每个计划位置取最后一次运行，保留原始尝试数。`--require-plan` 是兼容参数。默认仅显示批次汇总。明细中 `Score` 显示原生分数（SimuHome 的 `score`、τ² 的 `reward`、ALFWorld 的 `average_points`），未完成评分时显示评分状态。`Termination` 显示终止原因，缺失值用 `-` 表示。`--details` 每页显示 10 项，异常优先，`--page 2` 查看第二页。Judge 列表和抽样也分页，抽样翻页请固定 `--seed`。长字段会截断。`--json` 恢复原 JSON 输出，搭配 `--details` 获取全部记录，不分页。`--require-grid` 要求清单内所有组合，`--require-all` 还要求完整题集，`--require-cgroup` 要求控制组可验证。命令退出成功不代表题目成功或达到测量开销门槛。

### 服务端派发超时

Gateway 和离线 Judge 默认直连，不读取主机代理环境变量。系统级全局路由仍生效。传输失败时，Agent 和 Judge 每个模型请求均最多尝试 3 次（含首次）。每次 Workload 初始化最多等待 145 秒。超时后服务端终止对应子进程，初始化失败时跳过评分输入收集并清理会话，A 端可继续领取下一题。该限制独立于 Harness 的 `--timeout`。

真实模型 Gateway 在上次响应结束至下一次请求到达间隔达到 60 秒时，先关闭旧上游连接，新请求从首次尝试开始。这个间隔只控制连接复用，不会中断正在流式传输的响应，也不限制工具等待。更新后重启 B。跨版本继续已有批次时记录切换位置，比较连接复用、重试和请求延迟时分段检查。

B 端创建会话的 HTTP 超时为 165 秒，A 端领取任务等待 180 秒。普通并发控制请求等锁超过 1 秒会收到 HTTP 409。同一 run_id 正在结算时，重复 PUT 等待首次归档的确认。领取和上传遇到传输异常或控制锁繁忙的 409 时，前三次复用相同请求，随后按原 ID 通过恢复接口确认，详见[分批采集与断点续跑](#分批采集与断点续跑)。单独运行 `--upload-only` 仍最多尝试三次。B 重启后用同名批次续跑，不能用旧租约补传。请保留正在运行的客户端，避免重复启动同一实验。

A 的单次请求上限为 64 MiB。超限先保留完整的 `pending.json`，再去掉详细进程样本上传并标记采集不完整。仍超限时只提交失败记录。若某项的数据格式导致无法封存，B 用相同运行 ID 记录失败和采集缺失，A 保留原始暂存供检查。已确认的降级记录不能通过重复 PUT 覆盖。归档写入或落盘失败时不会发出成功确认，应先检查磁盘并重启 B。

### 空转保护与 ALFWorld 单题配置

各 Workload 的在线结算单独限 600 秒，包括 SimuHome QT4。内部取结果多留 30 秒，清理限 30 秒，另留 60 秒归档。A 等待一次上传确认最多 720 秒。保留原生时钟工具，任务结束后丢弃该模拟器。

六个 Harness 的 `--timeout` 仅覆盖 task_submit 至 task_done，默认且最多 900 秒。Harness 启动另限 180 秒，退出另限 30 秒。600 秒无进展保护仍独立生效。发生执行超时后保留已采样数据，跳过在线结算，归档确认后继续。启动、执行、退出和在线结算超时分别标记 startup、task、shutdown、finalize。

视觉任务使用上游 `configs/eval_config.yaml` 中的 THOR Oracle 评测条件。每题由 Oracle 建立容器地图，保留原生视角和可见性规则。旧清单中的 `use_gt_relations` 和 `carrying_horizon` 须移除。两端更新代码和清单后重启 B，用新批次名运行，避免与历史观测条件混用。

先执行 `art edge --plan-only` 预检所选题集。缺少必需文件或评测配置不匹配会阻止派发。可选文档检索关闭、Solo 工单未注明流量、配对文本游戏缺失及 PDDL 物体关系缺失只提示风险，保留原题和原生评分。详见[实验方法](experiment-method.md)。
