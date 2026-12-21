# Edge v6 两端部署与运行

[A 端](../src/agent_runtime_toolkits/remote/client.py)运行原生 Harness、必要驱动和独立采集器。[B 端](../src/agent_runtime_toolkits/remote/server.py)管理计划、模型 Gateway、固定 SSE 服务和四个 Workload 服务。当前版本的 B 端由同一进程启动不同的 HTTP 监听器，环境在各自的解释器中运行。控制、工具、模型走不同路由。尚未验证将各服务拆到多台物理服务器。

## 清单与安装

两端在各自项目根目录运行 `uv sync --locked`。路径相对于命令的工作目录。配置参考 [remote.toml](../configs/remote.toml)。在 B 单独生成控制密钥，用已认证的通道将这一个文件放到 A 的同一相对位置，限制文件权限。勿复制模型密钥。已有控制密钥时沿用原文件。

```bash
mkdir -p .runtime
(umask 077; set -C; .venv/bin/python -c 'import secrets; print(secrets.token_hex(32))' > .runtime/remote-v6.key)
```

- A 的 `deployment.edge.harness_root` 下准备六个外部项目。检查 `node -v`，本次使用 Node 24。另需 C 编译器、Linux procfs、cgroup v2。具体入口见[接入指南](harness-integration.md)。
- B 的 `deployment.server.workload_root` 下准备四个外部项目及各自的 .venv。选择 ALFWorld 时需要已有 Unity 文件、数据和 X11。使用 `xvfb-run -a` 可提供虚拟显示。可复用 Mesa 着色器缓存，每题仍创建独立 HOME 和仿真环境。
- 实验清单中的 Harness、Workload 可设为 `"all"` 或唯一标识列表。每个 Workload 的 tasks 为 `"all"` 或非空子集，如 `[1, 3]`。CLI 只能选清单允许的项。服务启动时会检查清单中所有选定的 Workload。只部署部分环境时，修改两端的清单。
- `vm_host` 表示 VM 与宿主机。A 拒绝本机、回环和通配地址。`local_http` 供同机独立端口调试。仅受控网络显式开启 `allow_http`。HTTPS 需在 B 前配置 TLS 终止和客户端信任，禁用流缓冲及路径日志。授权路由仅在对应任务有效。
- 默认 A 请求 systemd 用户委派。也可指定 `ART_CGROUP_PARENT` 为可写的现有委派父组，预先开启 cpu、memory、pids，完整 I/O 需要 io。缺 io 时记录降级。若用户树没有 io，可在管理员授权下使用下文的临时系统服务。WSL 无委派时仅允许 `local_http` 固定模式显式传 `--diagnostic-root-pid` 做功能诊断，v6 此时没有组采样，复核不能通过 `--require-cgroup`。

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

## 固定响应

先在 B 启动服务。服务就绪后到 A 预览。预览只请求展开的计划，不创建会话。

```bash
# B
xvfb-run -a .venv/bin/art serve --config configs/remote.toml
# A
.venv/bin/art edge --config configs/remote.toml --plan-only
.venv/bin/art edge --config configs/remote.toml --harness pi picoclaw --workload simuhome tau2-bench --task 1 2 --output part
.venv/bin/art edge --config configs/remote.toml --task 1 --output grid
.venv/bin/art edge --config configs/remote.toml --output fixed
# B
.venv/bin/art edge-report runs/remote-v6/fixed --require-plan --require-all --require-cgroup --details
```

新批次可省略 `--output`，此时使用 Edge 本地时间 `YYYYMMDD-HHMMSS`。例如 `art edge --config configs/smoke.toml` 打印 `Output label: 20261221-153020`，若服务端配置 `output_root = "runs/server-smoke"`，则归档到 `runs/server-smoke/20261221-153020/`。显式指定的批次名优先。同秒重名不会覆盖已有目录，请换一个名称。`--resume` 必须用 `--output` 指定原批次名。

默认清单下，以上三批分别是 8、24、72 项。每个标签只用一次。固定模式允许 `--resume` 复核同标签、同配置和相同顺序的计划并补跑失败或缺证据项。之前的索引和 run 目录保留。运行中断后先确认服务没有活动租约，必要时重启同配置的固定服务。不要将 v5 数据混入 v6。

## 费用和失败处理

在 B 参照 [.env.example](../.env.example) 配置 `MODEL_PROTOCOL`、`MODEL_BASE_URL`、`MODEL_NAME`、`MODEL_API_KEY_ENV` 和它指向的变量。环境变量优先于显式指定的文件。仅 B 的 Gateway 读取供应商密钥。URL 使用 HTTPS API 基础地址，禁止附带凭据、查询参数或完整请求路径。不同模型段可分别指定环境变量名。

固定响应复核完毕后，停止 B 上的旧服务。以下命令**会请求付费服务**。单题可多轮，72 项不等于 72 次 API 请求。没有默认任务预算和步数上限。按需传 `--timeout 秒数` 保护 A 的执行窗口。B 默认会话租约为 1800 秒，单次上游网络读取超时 120 秒，控制连接超时 180 秒。这些均非 benchmark 的任务限制。

```bash
# B
xvfb-run -a .venv/bin/art serve --config configs/remote.toml --model real --live --env-file .env
# A
.venv/bin/art edge --config configs/remote.toml --model real --live --output live
# B
.venv/bin/art edge-report runs/remote-v6/live --require-plan --require-all --require-cgroup --details
```

真实模式没有固定响应兜底，也不支持整批续跑。401、403、404 或首个成功前的 400 会暂停后续派发，保留已开始的题目。SDK 的重试由客户端负责，网关不再追加重试。账单以供应商为准。缺用量时只给出已知部分。上传中断可在同一服务存活期间使用相同的配置、模型开关和 `--upload-only runs/spool/对应目录` 补传暂存包，不会重新请求模型。

报告按计划计算，缺项、异常、采集缺失、功能通过和性能资格分别统计。`--require-all` 要求 72 个唯一三元组，`--require-grid` 要求清单内所有组合。即使 smoke 成功，也要单独查看 collection_complete 和 overhead_verified。
