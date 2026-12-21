# Edge v6 · remote.toml 配置手册

适用文件 [configs/remote.toml](../configs/remote.toml) · [两端启动指南](edge-matrix.md) · [采集数据字段](data-contract.md)

**只换本次实验的对象或题号，直接用命令行。** 长期改变实验范围、采样频率或网络拓扑时，再改 TOML。更换供应商、模型 ID 或密钥时，通常只改宿主机的 `.env`。

| 想做什么 | 修改位置 | 生效方式 |
|---|---|---|
| 临时选 Pi、第一题 | 虚拟机 `--harness pi --task 1` | 仅本批，未指定的维度仍选全部 |
| 固定研究对象和题目 | `[experiment]`、各 `[workloads.*]` | 两端同步，重启 serve |
| 调整采集频率 | `[collection]` | 两端同步，重启 serve，使用新批次 |
| 换模型 | 宿主机 `.env` | 重启 serve，两端选择相同的模型配置 |
| 更换保存位置 | 宿主机 `output_root` | 重启 serve，旧数据不会自动迁移 |
| 修改网段或端口 | 各 URL、服务监听配置、Windows 转发参数 | 核对第 5 节，重启转发与服务 |

本文的命令在 WSL 或 Linux 虚拟机的项目根目录运行。相对路径从**启动命令时的工作目录**解析。表中列的是当前文件值，删除字段不一定有默认值。修改示例时替换原有键，避免重复声明同一节或同一个键。

## 1. 实验范围 [experiment]

| 字段 | 当前值 | 作用与可选值 |
|---|---|---|
| `deployment` | `"vm_host"` | 虚拟机与宿主机。另有 `"local_http"` 同机 HTTP、`"physical_remote"` 独立物理机。切换部署类型时还需配置实际服务地址。 |
| `control_url` | `"http://192.168.136.1:18400"` | 虚拟机获取计划、提交结果的控制服务根地址。用可达的 HTTP(S) URL，不追加 API 路径。 |
| `allow_http` | `true` | `true` 允许内部服务使用 HTTP，`false` 仅允许 HTTPS。改为 false 前先部署 HTTPS 并更新所有相关 URL。 |
| `control_key_file` | `".runtime/remote-v6.key"` | 本地密钥文件路径。两端内容一致，独立随机生成，去除首尾空白后为 32～128 位英文字母、数字、下划线或短横线。与模型密钥分开。 |
| `harnesses` | 下列六项 | `"all"` 或非空、不重复的名称数组。可选 `zeroclaw`、`picoclaw`、`pi`、`openhands`、`dsh`、`oh-my-pi`。 |
| `workloads` | 下列四项 | `"all"` 或非空、不重复的名称数组。可选 `simuhome`、`tau2-bench`、`alfworld-visual`、`assetopsbench`。 |
| `model` | `"fixture"` | 引用已定义的模型配置名。当前可选 `"fixture"`、`"real"`，可被 `--model` 覆盖。建议默认模拟。 |
| `order` | `"serial"` | 仅支持串行。依次遍历 Harness → Workload → 题号，按选定列表的顺序执行。 |

命令行只能在 TOML 指定的范围内筛选。名称即使只有一个也写成数组，如 `harnesses = ["pi"]`。全选可写 `"all"` 或 `["all"]`。如果保留四个 Workload，单独指定 `--harness pi --task 1` 会跑 **4 项**。

## 2. 题目与环境 [workloads.<名称>]

四个小节分别设置以下两个字段。各服务的地址与端口对照见第 5 节。

| 字段 | 当前值 | 作用与可选值 |
|---|---|---|
| `base_url` | `http://192.168.136.1:18101` 至 `18104` | 各任务环境对虚拟机提供的 HTTP(S) 根地址，不加模型路径 `/v1`。 |
| `tasks` | `"all"` | 每个环境独立选题。可写 `"all"` 或由整数 1、2、3 组成的非空、不重复数组，如 `[1, 3]`。不要写成字符串数组。 |

### 示例：两个 Harness 共跑 8 项

在原文件相应小节替换下列键，保留其他字段。未选中的环境配置可以留在文件中。

```toml
[experiment]
harnesses = ["pi", "openhands"]
workloads = ["simuhome", "tau2-bench"]

[workloads.simuhome]
tasks = [1, 2, 3]

[workloads.tau2-bench]
tasks = [1]
```

预期为 2 × (3 + 1) = 8 项。此时不要加 `--task 2`，因为它会同时应用到两个环境，而 tau2-bench 只允许第 1 题。若只想跑第 2 题，需同时指定 `--workload simuhome`。

## 3. 模型 [models.fixture] 与 [models.real]

| 所属节 | 字段 | 当前值与修改规则 |
|---|---|---|
| 两者 | `mode` | fixture 用 `"fixed_sse"`，返回预设流式响应。real 用 `"live"`，发起真实推理。模式必须与两端的 `--live` 一致。 |
| 两者 | `gateway_url` | `"http://192.168.136.1:18500/v1"`。Harness 访问的网关地址，必须以 `/v1` 结尾。改网段时两节都改。 |
| fixture | `fixture_url` | `"http://192.168.136.1:18501/v1"`。固定响应服务地址，直连校准时使用。保留 `/v1`。 |
| real | `protocol_env` | `"MODEL_PROTOCOL"`。指向协议变量，值可选 `openai`、`deepseek`、`bigmodel`。 |
| real | `name_env` | `"MODEL_NAME"`。指向模型 ID 变量，值由服务商提供，不能为空、含空白或以短横线开头。 |
| real | `base_url_env` | `"MODEL_BASE_URL"`。指向上游 HTTPS API 根地址变量。留空使用协议内置地址。不要附加 `/chat/completions`、凭据、查询参数或片段。 |
| real | `key_selector_env` | `"MODEL_API_KEY_ENV"`。指向密钥选择变量，其值是保存密钥的环境变量名。 |

四个 `*_env` 字段都填**变量名**。除非希望更换变量命名，否则保留原值。宿主机进程已有的同名环境变量优先于 `.env`。

### 示例：宿主机使用 DeepSeek

```dotenv
MODEL_PROTOCOL=deepseek
MODEL_NAME=替换为账户可用的模型ID
MODEL_BASE_URL=https://api.deepseek.com/v1
MODEL_API_KEY_ENV=DEEPSEEK_API_KEY
# DEEPSEEK_API_KEY 沿用宿主机已有的密钥变量
```

确认选择的变量存在且非空。密钥只保留在宿主机，不复制到 TOML、虚拟机或报告中。网关地址仍指向宿主机。真实运行时，宿主机 serve 增加 `--model real --live --env-file .env`，虚拟机 edge 增加 `--model real --live`。真实推理会产生费用，单题可多轮请求，`--timeout 300` 限制单题执行窗口为 300 秒，不限制费用。真实批次不支持 `--resume`，请换新输出名。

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
| `native_events` | `"milestones"` | `"milestones"` 记录关键节点，`"default"` 使用默认行为，`"detailed"` 追踪更多事件。具体覆盖取决于 Harness。 |
| `overhead_limit_pct` | 5 | 当前只接受 5。表示额外开销的验收目标，不会限制 CPU 使用率，也不代表已经通过验收。 |

例如观察启动峰值，在原 `[collection]` 中改为 `harness_interval_ms = 100`，详细采样仍保持 2000。若研究短命子进程，可单独尝试 `detail_interval_ms = 500`。比较不同 Harness 时保持同一套间隔，并记录变更。

### [model_trace]

| 字段 | 当前值 | 作用与可选值 |
|---|---|---|
| `route` | `"gateway"` | `"gateway"` 经网关，`"direct_fixture"` 直连模拟服务用于对照。 |
| `gateway_capture` | true | `true` 开启网关追踪，`false` 关闭捕获。路由由 route 单独控制。 |
| `retry_owner` | `"sdk"` | 只接受 `"sdk"`。客户端负责重试，网关不再追加重试。 |
| `max_extra_attempts` | 3 | 只接受 3，表示约定的额外尝试次数上限。实际重试行为取决于 SDK。 |

**普通实验和真实模型保持 full、milestones、gateway、true 这四项组合。** 任意一项偏离，直接加载 TOML 时都要求模拟模式且 `[calibration]` 下显式设置 `fixture_only = true`。做对照时更方便的办法是保留原配置，在模拟 edge 命令加 `--control S0`、`S1` 或 `S2`。S0 关闭采样，S1 仅轻量，两者用默认事件。S2 完整采样并记录关键事件，因此 S1 与 S2 的差异还包含事件设置变化。其他对照组见 [calibration.py](../src/agent_runtime_toolkits/remote/calibration.py)。

## 5. 目录与网络部署

### 目录字段

路径字段填写本机可访问的目录字符串。输入目录需要可读，暂存、缓存和归档目录需要可写。

| 小节 | 字段 | 当前值 | 如何配置 |
|---|---|---|---|
| `[deployment.edge]` | `harness_root` | `"../harnesses"` | 虚拟机各 Harness 的共同根目录，指向项目上一级的 harnesses。 |
| `[deployment.edge]` | `spool` | `"runs/spool"` | 虚拟机上传暂存目录。上传失败时保留对应批次以便补传。 |
| `[deployment.server]` | `workload_root` | `"../workloads"` | 宿主机 Workload 源码及任务环境根目录。 |
| `[deployment.server]` | `shader_cache` | `".runtime/mesa"` | Mesa 图形着色器缓存路径。省略此键则不指定该缓存目录。 |
| `[deployment.server]` | `output_root` | `"runs/remote-v6"` | 宿主机归档根目录。新批次默认以 Edge 本地时间 `YYYYMMDD-HHMMSS` 命名。搭配 `--output pi-01` 得到 `runs/remote-v6/pi-01`。 |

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
| `deployment.server.ports` | `assetopsbench` | 17104 | 18104 | `workloads.assetopsbench.base_url` |

- **换端口**：若 `control_port = 17410`，默认偏移下就写 `control_url = "http://192.168.136.1:18410"`，并重启转发和 serve。
- **换网段**：更新表中所有外部 URL 的主机地址。转发命令的 `--bind` 填 Windows 面向虚拟机的地址，`--peer` 填虚拟机地址。只有虚拟机 IP 变化时，通常只需调整 peer。
- **地址限制**：远程部署的外部 URL 不可指向回环、通配地址或虚拟机自身。服务 URL 不带用户信息、查询参数和片段。若取消转发，按实际直连端口填写 URL，不再额外加 1000。

## 6. 改完如何验证

1. 两端从各自项目根目录操作。可先分别执行 `cp -n configs/remote.toml configs/trial.toml`，在副本修改相同的公共配置。以下示例使用副本。若修改了端口，转发命令也要读取该副本。
2. 在宿主机 WSL 启动模拟服务，确保 Windows 转发已启动。同端口已有旧服务时先停止旧服务。

```bash
xvfb-run -a .venv/bin/art serve --config configs/trial.toml
```

3. 在虚拟机预览。预览会联系控制服务，需要控制密钥和网络可用，不执行任务或模型推理。

```bash
.venv/bin/art edge --config configs/trial.toml --plan-only
```

检查 `count` 与 `cases`。原配置应为 72 项，第 2 节示例应为 8 项。下列命令在这两种配置下都只选 1 项。

```bash
.venv/bin/art edge --config configs/trial.toml \
  --harness pi --workload simuhome --task 1 --plan-only
```

4. 预览正确后，按[运行指南](edge-matrix.md)准备虚拟机 cgroup，将最后的 `--plan-only` 换为 `--output trial-pi-01`。完成后回宿主机检查实际归档。若改过 output_root，替换下面的目录。

```bash
.venv/bin/art edge-report runs/remote-v6/trial-pi-01 \
  --require-plan --require-cgroup --details
```

仅完整 72 项验收才加 `--require-all`。预览成功仅说明控制服务能生成计划，真实模型兼容性和采集开销仍需独立验证。

### 常见问题

| 现象 | 优先检查 |
|---|---|
| 选择项无效 | 名称拼写、重复项、题号是否为整数、每个选中环境是否都允许指定题号。 |
| 预览连接失败 | 转发器是否就绪、peer 是否为当前虚拟机、控制端口偏移是否正确、服务是否已启动。 |
| 两端计划不一致 | 对照两端配置、命令行模型参数，确认宿主机已重启并加载新文件。 |
| 真实模型拒绝启动 | 两端都选 real 并带 --live，检查采集组合、宿主机密钥变量名与上游 HTTPS 地址。 |
| 修改采样后报错 | 间隔用整数毫秒，检查固定值 5 和 3，以及校准模式限制。 |

字段校验以 [remote/plan.py](../src/agent_runtime_toolkits/remote/plan.py) 为准。另见 [模型参数解析](../src/agent_runtime_toolkits/edge/model.py) 和 [虚拟机执行逻辑](../src/agent_runtime_toolkits/remote/client.py)。
