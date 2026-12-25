# Edge v7 · remote.toml 与 smoke.toml 配置手册

[全量配置](../configs/remote.toml) · [Smoke 配置](../configs/smoke.toml) · [两端启动指南](edge-matrix.md) · [采集数据字段](data-contract.md)

默认每题独立启动，显式 `--lifecycle resident` 才复用进程。执行上限 `--timeout` 取 (0, 900] 秒，默认 900，仅从提交算到执行结束。启动、退出、在线结算分别限 180、30、600 秒。新版使用新输出名，旧归档可复核。

### τ² Telecom Solo 正式批次

[batch-tau2-real.toml](../configs/batch-tau2-real.toml) 只启用 `tau2-bench`，采用 [固定题单](../configs/batch-simuhome-qt2qt3.toml) 中的 114 道英文 Base 工单。六个 Harness 各跑一轮，共 684 项。沿用 `controlled.toml`、seed 42 和完整采集。Agent 使用 B 端 `.env` 中的真实模型，离线规则评分无需用户模拟器或模型裁判。

两端同步清单和代码后，各自在仓库根目录执行。B 端在 WSL 启动，断点续跑时如服务已关闭，仍用同一条命令启动。

```bash
.venv/bin/art serve --config configs/batch-tau2-real.toml --model real --live
```

Windows PowerShell 负责转发，已有对应转发时可复用。

```powershell
python.exe -X utf8 scripts/vm_host_relay.py configs/batch-tau2-real.toml --bind 192.168.136.1 --peer 192.168.136.141
```

A 端在 VM 预检，应看到 684 项可执行、0 项阻塞。

```bash
sh scripts/vm_edge.sh --config configs/batch-tau2-real.toml --model real --live --plan-only
```

首次正式启动，会发生模型费用。

```bash
sh scripts/vm_edge.sh --config configs/batch-tau2-real.toml --model real --live --lifecycle isolated --timeout 900 --output batch-tau2-real
```

中断后在 A 端续跑，保持 B 端原批次目录 `runs/run-all/batch-tau2-real`。普通失败默认保留，中断或租约过期的题可能从头执行并再次计费。详见[断点续跑](edge-matrix.md#分批采集与断点续跑)。

```bash
sh scripts/vm_edge.sh --config configs/batch-tau2-real.toml --model real --live --lifecycle isolated --timeout 900 --output batch-tau2-real --resume
```

### 真实模型 Smoke（54 项）

[smoke-live-54.toml](../configs/smoke-live-54.toml) 默认选用 real，沿用 controlled.toml、seed 42、每题一次、独立启动和完整采集。六个 Harness 各跑九题，包含 SimuHome QT2、QT3、QT4-1，τ² 移动数据、彩信、服务故障，以及 ALFWorld 看物体、放置、加热。QT4 在这里显式选入，用于验证执行超时保护。该批次单独归档，不计入正式实验。

从对应的仓库根目录分别启动。B 端按 .env 配置，先启动服务并保持运行。

```bash
xvfb-run -a .venv/bin/art serve --config configs/smoke-live-54.toml --model real --live
```

Windows PowerShell 启动转发，已有相同转发时复用。

```powershell
python.exe scripts/vm_host_relay.py configs/smoke-live-54.toml --bind 192.168.136.1 --peer 192.168.136.141
```

VM 上预检只读计划。第二条命令才派发付费任务，同名续跑保持原参数。

```bash
sh scripts/vm_edge.sh --config configs/smoke-live-54.toml --model real --live --plan-only
sh scripts/vm_edge.sh --config configs/smoke-live-54.toml --model real --live --lifecycle isolated --timeout 900
```

B 端检查执行和采集结果。按需执行 evaluate，模型判分可能计费。

```bash
.venv/bin/art edge-report runs/server-smoke-live/smoke-live-54 --require-grid --require-cgroup --details
.venv/bin/art evaluate runs/server-smoke-live/smoke-live-54 --missing-only --aggregate
```

### SimuHome 分批运行

默认 `tasks = "all"` 跳过 SimuHome 的 QT4。QT4 使用独立清单显式列出任务 ID。两端切换清单后重启 B 端服务，每份清单使用独立输出名。真实模式两端都加 `--model real --live`。

| 批次 | 配置 | 题数 | 六个 Harness 单轮 | 建议输出名 |
|---|---|---:|---:|---|
| 正式题单主批次，含另两个 Workload | [batch-preselect.toml](../configs/batch-simuhome-qt2qt3.toml) | 488 | 2,928 | `batch-preselect-main` |
| 正式题单 QT4 | [batch-preselect-qt4.toml](../configs/batch-simuhome-qt4.toml) | 150 | 900 | `batch-preselect-qt4` |

早期的 phase1 清单已移除。续跑历史批次要恢复原清单和原输出名。新批次不会自动跳过其他批次已完成的题，合并时注意去重。

两端使用同一份实验配置。下表以 `remote.toml` 为主。当前 `smoke.toml` 选择六个 Harness，分别跑一道 SimuHome、τ² Telecom Solo 和 ALFWorld Visual 题，默认共 18 项。直接运行见第 6 节。

**只换本次实验的对象或题号，直接用命令行。** 长期改变实验范围、采样频率或网络拓扑时，再改 TOML。更换供应商、模型 ID 或密钥时，通常只改宿主机的 `.env`。

| 想做什么 | 修改位置 | 生效方式 |
|---|---|---|
| 临时选 Pi 的一道文本题 | 虚拟机 `--harness pi --workload simuhome --task qt3_feasible_seed_1` | 只筛选本批任务 |
| 固定研究对象和题目 | `[experiment]`、各 `[workloads.*]` | 两端同步，重启 serve |
| 调整采集频率 | `[collection]` | 两端同步，重启 serve，使用新批次 |
| 换模型 | 宿主机 `.env` | 重启 serve，两端选择相同的模型配置 |
| 更换保存位置 | 宿主机 `output_root` | 重启 serve，旧数据不会自动迁移 |
| 修改网段或端口 | 各 URL、服务监听配置、Windows 转发参数 | 核对第 5 节，重启转发与服务 |

本文的命令在 WSL 或 Linux 虚拟机的项目根目录运行。相对路径从**启动命令时的工作目录**解析。表中列的是当前文件值，删除字段不一定有默认值。修改示例时替换原有键，避免重复声明同一节或同一个键。

## 1. 实验范围 [experiment]

| 字段 | 当前值 | 作用与可选值 |
|---|---|---|
| `mode` | `"benchmark"` | 当前唯一支持的实验模式。模拟和真实批次都用此值。 |
| `comparison_file` | [configs/controlled.toml](../configs/controlled.toml) | 六个 Harness 共用的预算和生成参数，见[受控对比组](edge-matrix.md#受控对比组)。 |
| `trials` | `1` | 每个 Harness 对每道题重复执行的次数，取正整数。 |
| `seed` | `42` | 整数。每轮复用相同的种子，只有轮次编号递增。 |
| `deployment` | `"vm_host"` | 虚拟机与宿主机。另有 `"local_http"` 同机 HTTP、`"physical_remote"` 独立物理机。切换部署类型时还需配置实际服务地址。 |
| `control_url` | `"http://192.168.136.1:18400"` | 虚拟机获取计划、提交结果的控制服务根地址。用可达的 HTTP(S) URL，不追加 API 路径。 |
| `allow_http` | `true` | `true` 允许内部服务使用 HTTP，`false` 仅允许 HTTPS。改为 false 前先部署 HTTPS 并更新所有相关 URL。 |
| `control_key_file` | `".runtime/remote-v6.key"` | 本地密钥文件路径。两端内容一致，独立随机生成，去除首尾空白后为 32～128 位英文字母、数字、下划线或短横线。与模型密钥分开。 |
| `harnesses` | 下列六项 | `"all"` 或非空、不重复的名称数组。可选 `zeroclaw`、`picoclaw`、`pi`、`openhands`、`dsh`、`oh-my-pi`。 |
| `workloads` | 全部三项 | `"all"` 或非空、不重复的名称数组。可选 `simuhome`、`tau2-bench`、`alfworld-visual`。 |
| `model` | `"fixture"` | 引用已定义的模型配置名。当前可选 `"fixture"`、`"real"`，可被 `--model` 覆盖。建议默认模拟。 |
| `order` | `"serial"` | 仅支持串行。依次遍历 Harness → Workload → 题号，按选定列表的顺序执行。 |

例如 `trials = 3`、`seed = 42` 时，三轮计划中的种子分别为 `42、42、42`。同一题在不同 Harness 上也使用相同的计划种子。ALFWorld 使用它初始化 Python 和 NumPy 的随机数生成器，τ² 将它传给原生模拟配置。SimuHome 初态沿用题目自带的种子。固定种子不会锁定真实模型的回复。

## 2. 题目与环境 [workloads.<名称>]

每个环境的 `base_url` 是虚拟机访问的服务根地址，端口见第 5 节。`evaluation = "native"` 使用原生评测。先用 `task_set` 选择题集，再用 `tasks` 指定 `"all"` 或不重复的原生任务 ID 字符串数组。数字形式的 ID 也要加引号，如 `["1"]`。

| Workload | remote 题集 | smoke 题集 | smoke 预设任务 ID |
|---|---|---|---|
| SimuHome | `snapshot` | `snapshot` | `qt3_feasible_seed_1` |
| τ² Telecom Solo | `telecom_solo_base` | `telecom_solo_base` | `telecom/[mobile_data_issue]airplane_mode_on\|user_abroad_roaming_enabled_off[PERSONA:None]` |
| ALFWorld Visual | `visual_eval` | `visual_eval` | `valid_seen/look_at_obj_in_light-AlarmClock-None-DeskLamp-323/trial_T20190909_044715_250790` |

`remote.toml` 默认启用全部三个环境，各环境均选 `tasks = "all"`，总数由实际清单决定。`smoke.toml` 为每个环境预设一道题，只有列入 `[experiment].workloads` 的环境才会执行。

若要使用 SimuHome 论文中的 Matter 文档检索，两端在 `[workloads.simuhome]` 下设 `cluster_doc = true`，在 B 启动服务前将 `SIMUHOME_EMBEDDINGS_API_KEY` 注入服务进程环境。B 端还需上游 `data/vector_db/matter_index/` 下的 `index.faiss` 和 `index.pkl`。真实模式预检缺少任一项都会阻止派发，预检不发起远程查询。调用该工具会向上游 Embeddings 服务发送查询并可能额外计费，费用不在 Agent 网关统计内。默认清单和固定回复模式均不开启。切换工具集后请用新批次名。

```toml
# 在 smoke.toml 的 [experiment] 中修改以下字段
harnesses = "all"
workloads = ["simuhome", "alfworld-visual"]
trials = 1
seed = 42
```

在该配置中将 `workloads` 改为 `"all"` 可选中三个环境，单轮共 18 项。两端同步后重启服务。命令行只能缩小配置范围。`--task` 会同时应用到所选环境，按 ID 选单题时请一并指定 `--workload`。

## 3. 模型 [models.fixture] 与 [models.real]

| 所属节 | 字段 | 当前值与修改规则 |
|---|---|---|
| 两者 | `vision` | 两份配置的 fixture 和 real 均为 `true`。视觉任务要求此项为 `true`，真实模型还需实际支持图片输入。 |
| 两者 | `mode` | fixture 用 `"fixed_sse"`，返回预设流式响应。real 用 `"live"`，发起真实推理。模式必须与两端的 `--live` 一致。 |
| 两者 | `gateway_url` | `"http://192.168.136.1:18500/v1"`。Harness 访问的网关地址，必须以 `/v1` 结尾。改网段时两节都改。 |
| fixture | `fixture_url` | `"http://192.168.136.1:18501/v1"`。固定响应服务地址，直连校准时使用。保留 `/v1`。 |
| real | `protocol_env` | `"MODEL_PROTOCOL"`。指向协议变量，值可选 `openai`、`deepseek`、`bigmodel`。 |
| real | `name_env` | `"MODEL_NAME"`。指向模型 ID 变量，值由服务商提供，不能为空、含空白或以短横线开头。 |
| real | `base_url_env` | `"MODEL_BASE_URL"`。指向上游 HTTPS API 根地址变量。留空使用协议内置地址。不要附加 `/chat/completions`、凭据、查询参数或片段。 |
| real | `key_selector_env` | `"MODEL_API_KEY_ENV"`。指向密钥选择变量，其值是保存密钥的环境变量名。 |

四个 `*_env` 字段都填**变量名**。除非希望更换变量命名，否则保留原值。宿主机进程已有的同名环境变量优先于 `.env`。

### 统一切换模型模式

| 两端启动参数 | Agent | τ² Telecom Solo | 需要模型的 Judge |
|---|---|---|---|
| 默认配置，无额外参数 | 固定 SSE | 查网络状态后结束 | 本地固定判定，仅用于检查流程 |
| `--model real --live` | 真实推理 | Agent 独立操作，无用户模型 | 运行 `evaluate` 时复用同一配置 |

`serve` 和 `edge` 同时切换。独立评分从归档计划继承模式，无需再次传模型开关。真实批次的 Agent 和模型判分均可能产生费用，缺少必要凭据的任务或评分会被阻止。固定响应只验证交互链路，无法证明模型能看懂图片或完成任务。

真实模式下，宿主机的 `serve` 和 `evaluate` 默认读取源码项目根目录的 `.env`。可用 `--env-file 路径` 替换默认文件。系统环境变量优先，也可以只用环境变量。Agent 和 Judge 共用一份配置。运行 `evaluate` 时使用同一份环境文件，不需要单独设置 Judge。SimuHome 的三票使用同一模型。详见[费用和失败处理](edge-matrix.md#费用和失败处理)。

### 宿主机的 DeepSeek 配置示例

```dotenv
MODEL_PROTOCOL=deepseek
MODEL_NAME=替换为账户可用的模型ID
MODEL_BASE_URL=https://api.deepseek.com/v1
MODEL_API_KEY_ENV=DEEPSEEK_API_KEY
# DEEPSEEK_API_KEY 沿用宿主机已有的密钥变量
```

确认选择的变量存在且非空。密钥只保留在宿主机，不复制到 TOML、虚拟机或报告中。网关地址仍指向宿主机。真实运行时，宿主机 serve 增加 `--model real --live`，虚拟机 edge 增加 `--model real --live`。真实推理会产生费用，单题可多轮请求，`--timeout 300` 限制单题执行窗口为 300 秒，不限制费用。真实批次默认按同名计划续跑。`--limit N` 限制本次派发数，详见[分批采集与断点续跑](edge-matrix.md#分批采集与断点续跑)。

## 4. 资源采集与模型追踪

### [collection]

三个间隔均为 **1～60000 的整数，单位毫秒**。缩短间隔可观察更短的变化，也可能增加采集开销和文件体积。

| 字段 | 当前值 | 作用与可选值 |
|---|---|---|
| `harness_interval_ms` | 200 | 轻量 CPU、内存等采样，约每秒 5 次，写入 `resources/light.jsonl`。 |
| `detail_interval_ms` | 2000 | 详细进程、线程、内存、I/O 采样，约每 2 秒一次，见 `resources/processes.jsonl`。 |
| `server_metrics` | true | `true` 采集宿主机服务指标，`false` 关闭这部分采集，不影响虚拟机采样级别。 |
| `server_interval_ms` | 2000 | 宿主机采样间隔。即使关闭服务端采集，也保留合法整数。 |
| `edge_profile` | `"full"` | `"full"` 轻量和详细采样，`"core"` 仅轻量，`"off"` 关闭这两类采样。 |
| `overhead_limit_pct` | 5 | 当前只接受 5。表示额外开销的验收目标，不会限制 CPU 使用率，也不代表已经通过验收。 |

例如观察启动峰值，在原 `[collection]` 中改为 `harness_interval_ms = 100`，详细采样仍保持 2000。若研究短命子进程，可单独尝试 `detail_interval_ms = 500`。比较不同 Harness 时保持同一套间隔，并记录变更。

### [model_trace]

| 字段 | 当前值 | 作用与可选值 |
|---|---|---|
| `route` | `"gateway"` | `"gateway"` 经网关，`"direct_fixture"` 直连模拟服务用于对照。 |
| `gateway_capture` | true | `true` 开启网关追踪，`false` 关闭捕获。路由由 route 单独控制。 |
| `retry_owner` | `"gateway"` | 六个 Harness 统一由网关执行上游重试。旧值 `"sdk"` 加载后归一为 `"gateway"`。 |
| `max_extra_attempts` | 2 | 固定 2，旧版配置的 3 自动调整为 2。真实模型在下发响应前遇到连接异常、空响应、408、409、425、429 或 5xx 时，按 0.5、1 秒退避，含首次最多共尝试三次。已下发的流不自动重放。 |

普通实验和真实模型使用 `edge_profile = "full"`、`route = "gateway"` 和 `gateway_capture = true`。旧配置需在两端删除 `collection.native_events`。修改这三项仅用于固定响应校准，直接修改 TOML 时需设置 `calibration.fixture_only = true`。固定响应模式也可用 `--control S0`、`S1` 或 `S2` 选择关闭、核心或完整采样。其他对照组见 [calibration.py](../src/agent_runtime_toolkits/remote/calibration.py)。

## 5. 目录与网络部署

### 目录字段

路径字段填写本机可访问的目录字符串。输入目录需要可读，暂存、缓存和归档目录需要可写。

| 小节 | 字段 | 当前值 | 如何配置 |
|---|---|---|---|
| `[deployment.edge]` | `harness_root` | `"../harnesses"` | 虚拟机各 Harness 的共同根目录，指向项目上一级的 harnesses。 |
| `[deployment.edge]` | `spool` | `"runs/spool"` | 虚拟机上传暂存目录。连续通信失败后按原 ID 确认并保留降级上传的原始数据，见[断线处理](edge-matrix.md#分批采集与断点续跑)。 |
| `[deployment.server]` | `workload_root` | `"../workloads"` | 宿主机 Workload 源码及任务环境根目录。 |
| `[deployment.server]` | `shader_cache` | `".runtime/mesa"` | Mesa 图形着色器缓存路径。省略此键则不指定该缓存目录。 |
| `[deployment.server]` | `output_root` | `"runs/run-all"` | 宿主机归档根目录。smoke 使用 `runs/server-smoke`。批次名默认为配置文件名去掉扩展名。搭配 `--output pi-01` 得到 `runs/run-all/pi-01`。 |

### 监听地址与端口

`[deployment.server]` 的 `bind_address = "127.0.0.1"` 指定 WSL 监听地址。当前 Windows 转发器连接回环地址，建议保留。直连物理机时按实际网络选择服务端可绑定的网卡地址，并限制访问来源。

下面每个端口字段都填写可用且不冲突的整数端口（1～65535）。当前 [转发脚本](../scripts/vm_host_relay.py) 的 `--offset` 默认 1000，外部端口也必须在有效范围内。

| TOML 小节 | 端口字段 | WSL 监听 | 虚拟机访问 | 对应 URL 字段 |
|---|---|---:|---:|---|
| `deployment.server` | `control_port` | 17400 | 18400 | `experiment.control_url` |
| `deployment.server` | `model_port` | 17500 | 18500 | 两个模型的 `gateway_url` |
| `deployment.server` | `fixture_port` | 17501 | 18501 | `models.fixture.fixture_url` |
| `deployment.server.ports` | `simuhome` | 17101 | 18101 | `workloads.simuhome.base_url` |
| `deployment.server.ports` | `tau2-bench` | 17102 | 18102 | `workloads.tau2-bench.base_url` |
| `deployment.server.ports` | `alfworld-visual` | 17103 | 18103 | `workloads.alfworld-visual.base_url` |

- **换端口**：若 `control_port = 17410`，默认偏移下就写 `control_url = "http://192.168.136.1:18410"`，并重启转发和 serve。
- **换网段**：更新表中所有外部 URL 的主机地址。转发命令的 `--bind` 填 Windows 面向虚拟机的地址，`--peer` 填虚拟机地址。只有虚拟机 IP 变化时，通常只需调整 peer。
- **地址限制**：远程部署的外部 URL 不可指向回环、通配地址或虚拟机自身。服务 URL 不带用户信息、查询参数和片段。若取消转发，按实际直连端口填写 URL，不再额外加 1000。

## 6. 运行 Smoke 并核对结果

在项目根目录执行。先按[两端启动指南](edge-matrix.md)准备网络转发、控制密钥、虚拟机 cgroup 和 ALFWorld 视觉环境。下例使用固定响应。

宿主机 WSL 启动服务。已有可用的 X11 显示时可去掉 `xvfb-run -a`。

```bash
xvfb-run -a .venv/bin/art serve --config configs/smoke.toml
```

虚拟机先预览计划。默认应看到 `Total: 18`，确认 `Blocked: 0` 再执行。每次使用新的输出名。

```bash
.venv/bin/art edge --config configs/smoke.toml --plan-only
.venv/bin/art edge --config configs/smoke.toml --output smoke-01
```

宿主机查看归档。

```bash
.venv/bin/art edge-report runs/server-smoke/smoke-01 --require-grid --require-cgroup --details
```

对照 `expected` 检查 `execution_completed`、`verified_archives` 和 `collection_complete`。视觉任务另看 `collection_issues` 中是否有 `visual_feedback`，它表示工具反馈中应有的图片未在对应模型请求中检出。评分状态见 `evaluation_statuses`。

`--require-grid` 要求覆盖配置中的全部 Harness 与 Workload 组合。只跑部分组合时去掉它。`--require-all` 还要求覆盖完整候选题集，抽题 smoke 不加此参数。

### 常见问题

| 现象 | 优先检查 |
|---|---|
| 选择项无效 | 名称拼写、重复项、任务 ID 是否为字符串、每个选中环境是否都包含该 ID。 |
| 预览连接失败 | 转发器是否就绪、peer 是否为当前虚拟机、控制端口偏移是否正确、服务是否已启动。 |
| 两端计划不一致 | 对照两端配置、命令行模型参数，确认宿主机已重启并加载新文件。 |
| 真实模型拒绝启动 | 两端都选 real 并带 --live，检查采集组合、宿主机密钥变量名与上游 HTTPS 地址。 |
| 修改采样后报错 | 间隔用整数毫秒，检查固定值 5 和 3，以及校准模式限制。 |

字段校验以 [remote/plan.py](../src/agent_runtime_toolkits/remote/plan.py) 为准。另见 [模型参数解析](../src/agent_runtime_toolkits/edge/model.py) 和 [虚拟机执行逻辑](../src/agent_runtime_toolkits/remote/client.py)。
