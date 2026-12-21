# Edge v7 两端部署与运行

[A 端](../src/agent_runtime_toolkits/remote/client.py)运行原生 Harness、必要驱动和独立采集器。[B 端](../src/agent_runtime_toolkits/remote/server.py)管理计划、模型 Gateway、固定 SSE 服务和四个 Workload 服务。当前版本的 B 端由同一进程启动不同的 HTTP 监听器，环境在各自的解释器中运行。控制、工具、模型走不同路由。尚未验证将各服务拆到多台物理服务器。

## 清单与安装

两端在各自项目根目录运行 `uv sync --locked`。路径相对于命令的工作目录。配置参考 [remote.toml](../configs/remote.toml)。在 B 单独生成控制密钥，用已认证的通道将这一个文件放到 A 的同一相对位置，限制文件权限。勿复制模型密钥。已有控制密钥时沿用原文件。

```bash
mkdir -p .runtime
(umask 077; set -C; .venv/bin/python -c 'import secrets; print(secrets.token_hex(32))' > .runtime/remote-v6.key)
```

- A 的 `deployment.edge.harness_root` 下准备六个外部项目。检查 `node -v`，本次使用 Node 24。另需 C 编译器、Linux procfs、cgroup v2。具体入口见[接入指南](harness-integration.md)。
- B 的 `deployment.server.workload_root` 下准备四个外部项目及各自的 .venv。选择 ALFWorld 时需要已有 Unity 文件、数据和 X11。使用 `xvfb-run -a` 可提供虚拟显示。可复用 Mesa 着色器缓存，每题仍创建独立 HOME 和仿真环境。
- 每个环境显式声明 `task_set`、`evaluation = "native"` 和 `tasks`。任务选择使用 `"all"` 或原生字符串列表，如 `["retail/5", "retail/9"]`。命令行只能进一步缩小范围。A 不读取题库。B 按请求枚举所选 Workload。
- `vm_host` 表示 VM 与宿主机。A 拒绝本机、回环和通配地址。`local_http` 供同机独立端口调试。仅受控网络显式开启 `allow_http`。HTTPS 需在 B 前配置 TLS 终止和客户端信任，禁用流缓冲及路径日志。授权路由仅在对应任务有效。
- 默认 A 请求 systemd 用户委派。也可指定 `ART_CGROUP_PARENT` 为可写的现有委派父组，预先开启 cpu、memory、pids，完整 I/O 需要 io。缺 io 时记录降级。若用户树没有 io，可在管理员授权下使用下文的临时系统服务。WSL 无委派时仅允许 `local_http` 固定模式显式传 `--diagnostic-root-pid` 做功能诊断，v7 此时没有组采样，复核不能通过 `--require-cgroup`。

### Windows + WSL

示例在 WSL 监听 127.0.0.1 的 17400、17500、17501、17101～17104，Windows 在 VMnet8 接口以端口加 1000 的方式转发，仅接受指定的 VM。将两端清单里的地址换成实际值。在 Windows 使用 Python 3.11 以上运行以下命令，完成后 Ctrl+C 停止转发。无需更改系统防火墙或 SSH 配置。

```powershell
python.exe scripts/vm_host_relay.py configs/remote.toml --bind 192.168.136.1 --peer 192.168.136.141
```

独立 Linux 服务器直接绑定实验网络接口，将清单中的外部地址和监听端口配成一致即可。使用代理时保持原路径和 SSE 字节流。B 请求外部 HTTPS 模型时支持无认证 HTTP CONNECT 代理，遵守 HTTPS_PROXY 和 NO_PROXY。

### VM 用户委派缺少 io 时

在 VM 的工具集目录启动临时服务。命令以当前用户身份运行。以下 shell 在服务退出时一并回收。进入后设好 Node 24 的 PATH，再运行 A 的命令。

```bash
sudo systemd-run --wait --pty --same-dir --uid="$(id -un)" -p Delegate=yes -p IOAccounting=yes /bin/bash
export ART_CGROUP_PARENT=/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)
mkdir "$ART_CGROUP_PARENT/observer"
echo 0 > "$ART_CGROUP_PARENT/observer/cgroup.procs"
echo "+memory +cpu +pids +io" > "$ART_CGROUP_PARENT/cgroup.subtree_control"
```

## 计划与运行

两端配置都使用 `experiment.mode = "benchmark"`。默认 `trials = 1`，各轮复用指定的 `seed`，只有 trial 编号递增。SimuHome 初态使用原生 episode 内的 seed。每个任务的具体限制由原生协议及显式运行参数决定。

| Workload | task_set | 运行要求 |
|---|---|---|
| SimuHome | `snapshot` | 加载 `data/benchmark/*.json`。每题独立启动本地模拟器，使用上游工具。未配置付费向量检索，工具列表不含 get_cluster_doc |
| τ²-Bench | `three_domain_test`、`text_nontrain` | 英文半双工。后者含三域 test、telecom 非训练扩展、banking_knowledge 和 intake scaffolded。B 需另开用户模型 |
| ALFWorld Visual | `visual_eval` | valid_seen、valid_unseen 视觉筛选。六个 Harness 均已接入视觉输入，需要支持图片的模型、X11 及本地 Unity。真实模型确认支持图片后，两端均设 `models.real.vision = true` |
| AssetOpsBench | `suite_all`、`suite_open` | B 需 Docker 和本机已有的 `couchdb:3.5`。每题临时创建独立数据库，使用上游加载器、只读工单、IoT 和部分 TSFM 工具。完整包另行提供，公开三题只用于接入验证 |

```bash
# B，使用视觉任务时加 xvfb-run -a
.venv/bin/art serve --config configs/remote.toml
# A，完整计划预览会列出缺失和不支持项
.venv/bin/art edge --config configs/remote.toml --plan-only
.venv/bin/art edge --config configs/remote.toml --harness pi --workload simuhome --task qt3_feasible_seed_1 --output one
# B
.venv/bin/art evaluate runs/run-all/one --plan-only
.venv/bin/art evaluate runs/run-all/one --missing-only --aggregate
.venv/bin/art edge-report runs/run-all/one --require-plan --details
```

`art edge --plan-only` 仅显示总数、各 Workload 的可执行数和阻塞数，每组最多列出五种原因及代表任务。指定任务 ID 时仅构建所选场景，共享索引仍按需读取。只有选择完整题集时才统计全部候选题，按 ID 选题不满足 `--require-all`。

未指定 `--output` 时使用 A 当地时间，格式为 `YYYYMMDD-HHMMSS`。同名批次不会覆盖。固定模式可用同一选题和 `--output one --resume` 复核冻结计划并重跑缺项、执行失败或归档损坏项。单独补评不需要启动 A。小清单 [smoke.toml](../configs/smoke.toml) 默认选 SimuHome 和 ALFWorld Visual 各一道题，六个 Harness 单轮共 12 项。详见[配置手册](remote-config.md)。

## 费用和失败处理

- Agent 模型在 B 参照 [.env.example](../.env.example) 配置。使用真实模型时 B 在 `serve` 后追加 `--model real --live --env-file .env`，A 在 `edge` 后追加 `--model real --live`。使用新输出标签。401、403、404 或首次成功前的 400 会暂停派发。真实模式不自动续跑。上传中断可在同一服务存活时用原配置及 `--upload-only runs/spool/对应目录` 补传。
- 固定 SSE 下 τ² 用户由本地固定回复模拟，无需密钥。此时依赖模型的 Judge 评分标记为 blocked。τ² 用户模拟器跟随 Agent 模式，真实批次从 B 端环境或同一份环境文件读取 `ART_USER_API_KEY` 和可选的 `ART_USER_MODEL`、`ART_USER_BASE_URL`，缺省模型由上游按域选择。真实用户模型可能计费。
- B 端 `evaluate` 继承已保存的批次模式，仅真实批次可调用付费 Judge。如需从文件加载凭据，追加 `--env-file .env`。读取 `ART_JUDGE_API_KEY` 和可选的 `ART_JUDGE_BASE_URL`。SimuHome 另需 `ART_JUDGE_MODELS` 提供三个逗号分隔的模型名。AssetOpsBench 若原生选择 llm_judge 则提供一个且遵守上游自评限制。τ² 沿用原生语义和断言 Judge 配置。分别用不同文件或 `--run-id` 选中相应运行。用量缺失时费用未知。
- A 可设 `--timeout` 限制单题执行时间。B 默认租约 1800 秒，上游读取超时 120 秒，控制连接超时 180 秒。服务重启后在途会话无法继续。不要将这些限制解释为上游任务规则。

## 评分和复核

默认评分目录为批次目录的同级 `scores/<batch_id>/`。若移到其他位置，给 `evaluate` 和 `edge-report` 同时传 `--scores-root DIR`。离线评分只在可信的上游目录运行，默认 `--workload-root ../workloads`。运行和评分原件含受限任务信息，不应直接公开。

- `--plan-only` 只列预期动作及 Judge 需求。默认执行策略与 `--missing-only` 相同，沿用已完成报告。缺凭据或模式不支持的任务标记 blocked，补齐条件后可再次补缺。
- `--retry-failed` 处理失败或受阻项。若 Judge 是否扣费不明，先核对供应商账单。确认需要再次请求才用 `--run-id ID --reevaluate`。每次重评创建新 ID。在线专用题只能重新发布已保存结果。
- `--aggregate` 按计划成员生成独立原生汇总，缺题、缺 trial 或配置不一致时不给汇总。若有多组有效结果，用 `--evaluation-group HASH` 指定 `--details` 列出的 group。
- `edge-report` 只读。默认每个计划位置取最后一次运行，保留原始尝试数。`--require-grid` 要求清单内所有组合，`--require-all` 还要求完整题集，`--require-cgroup` 要求控制组可验证。命令退出成功不代表题目成功或达到测量开销门槛。
