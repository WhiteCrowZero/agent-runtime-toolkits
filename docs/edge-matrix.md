# Edge 单任务和矩阵采集

从工具集根目录在 WSL 或 Linux 执行。默认运行真实 Harness、真实 Workload 和标准采集器，模型由回环服务以固定 SSE 响应驱动。每题只要求执行指定操作并把结果带回下一轮模型上下文。用于检查链路和采集完整性，不给原始 benchmark 打分，固定响应的 token 数、模型耗时和任务成功率不能用来评价线上模型。

## 默认分组

`art edge` 默认对两侧使用独立 cgroup v2，固定响应和 `--live` 均采用此设置。主机需要 Linux cgroup v2 和以下任意一种委派条件。

- systemd 用户管理器可用，允许 `systemd-run --user` 创建临时委派服务。工具集自动转交命令、当前工作目录、PATH 以及存在的 DISPLAY 和 XAUTHORITY。
- 从已有实验服务启动，在环境变量 `ART_CGROUP_PARENT` 中指定可写的委派父目录。该目录必须在 `/sys/fs/cgroup` 下，子树已开启 cpu 与 memory 控制器，允许创建叶组和迁入目标进程。工具集不会修改已有父组的限额和控制器。

无法委派会报错。无用户总线的 WSL 上可显式运行以下本地诊断。该模式不能加 `--live`，也无法通过 `--require-cgroup` 复核。

```bash
.venv/bin/art edge --diagnostic-root-pid --harness pi --workload simuhome --output runs/diagnostic
.venv/bin/art edge-report runs/diagnostic --details
```

## 运行

同级目录应有 `harnesses/` 和 `workloads/`。可用 `--lab` 指向包含这两个目录的父目录。使用已安装依赖的各自 checkout，本文命令不安装或更新外部项目。检查 `node -v`，两台测试机使用 Node 24.24.0。使用 nvm 的非交互 SSH 会话先加载 `nvm.sh` 并执行 `nvm use 24`，尤其要避免系统 Node 18。Oh My Pi 优先用其 checkout 中的 `bin/bun`。

只有 ALFWorld 视觉环境需要有效的 X11 显示，其他单任务可无显示运行。每批选一个新目录，省略 `--output` 会自动生成并打印路径。

```bash
.venv/bin/art edge --harness zeroclaw --workload simuhome --task 1 --output runs/one
.venv/bin/art edge-report runs/one --require-cgroup --details
```

选择多项时按输入顺序做笛卡尔积，逐个运行。一次运行中的两个组件各有独立的进程和临时 HOME。失败项会保留，后续组合继续执行。每个轴单独使用 `all` 或列出具体值，任务序号只能显式选 1、2、3，默认 1。

```bash
.venv/bin/art edge --harness pi picoclaw --workload simuhome tau2-bench --task 1 2 --output runs/part
.venv/bin/art edge-report runs/part --require-grid --require-cgroup
```

运行 6 × 4 的全部组合。省略 `--task` 只跑第一题，共 24 项。以下选三个题号，共 72 项。有现成显示服务时可以直接使用已设置的 DISPLAY，省略 `xvfb-run -a`。

```bash
xvfb-run -a .venv/bin/art edge --harness all --workload all --task 1 2 3 --output runs/full
.venv/bin/art edge-report runs/full --require-all --require-cgroup --details > runs/full-report.json
```

### 中断和复核

- 对新建的固定 SSE 批次，用原启动命令追加 `--resume`，明确给出原 `--output`。选项、顺序、时间限制、实验目录、资源范围和采集档位须匹配。先复核所有已登记归档，跳过合格项，重新执行失败、损坏或缺失项。已有原始归档不覆盖，旧索引留在 `batch-*.jsonl`。同一目录只允许一个写入者。首次运行省略了输出目录时，续跑使用首次打印的目录。
- `edge-report` 可以同时接收多个目录。默认逐批核对计划、条目和归档。`--require-grid` 额外检查各维度的组合是否重复或缺失，适合选择子集。`--require-all` 还要求每个已选任务序号覆盖注册的所有 Harness 和 Workload。正式批次加 `--require-cgroup` 可拒绝根 PID 数据。完整性检查返回非零时先看 `errors`。运行中未完成的计划也会列为缺项。
- `--details` 每项列出目录、归档引用、两侧样本数与采样峰值、内核峰值、采集线程 CPU、周期文件字节、首个有效增量延迟及工具关联数。内核峰值按角色分别列出。不同范围的峰值不可直接比较。

## 执行边界

| Harness 标识 | 工具入口 | 压缩机制 |
| --- | --- | --- |
| pi | SDK 自定义工具 | compaction.enabled |
| openhands | SDK ToolExecutor | LLMSummarizingCondenser 使用流式 LLM |
| oh-my-pi | SDK 自定义工具 | compaction.enabled |
| dsh | sdk-minimal 与 MCP，禁用 shell 和文件工具 | compaction-basic |
| zeroclaw | REPL 与 MCP | context_compression.enabled |
| picoclaw | WebSocket Gateway 与 MCP | 原生历史摘要和压缩阈值 |

短任务通常达不到压缩阈值。`compaction_enabled` 表示接入配置，不能据此统计实际摘要次数。

| Workload 标识 | 任务序号 1 / 2 / 3 对应操作 |
| --- | --- |
| simuhome | 三个初始家庭场景的房间列表 |
| tau2-bench | 按 ID 排序的前三个零售商品详情 |
| assetopsbench | 使用原始 CSV 导入、转换逻辑读取前三张工单，不连接 CouchDB |
| alfworld-visual | 对应场景启动本地 Unity，执行 look 并校验非空画面，只记录尺寸，模型不接收帧像素 |

### 流式、重试与费用

- 仅在明确加 `--live` 时从项目 `.env` 读取模型配置并向上游转发。密钥留在网关。外部提供商需支持 Chat Completions、工具调用与 SSE。固定响应和真实转发均拒绝非流式请求。
- 每轮最多重试 3 次，等待 1、2、4 秒。可恢复的 HTTP 错误、连接异常、首个有效增量之前的流中断会重试。已向 SDK 交付内容或工具增量后断流直接判失败，避免拼接两条响应或重复执行。非流式响应、鉴权等永久错误直接失败。
- 没有工具集自行添加的轮次或工具次数上限。保留各框架固有默认值。可显式指定每题 `--timeout` 秒。只有 `--live` 可指定每题 `--budget` 美元。使用返回的 token 用量和配置单价估价，已在发送中的请求可能超出预算，无法保证账单硬封顶。缺少有效用量时预算保护会阻断后续操作。`--live` 不支持自动续跑。

## 采集证据

`plan.json` 记录矩阵，`batch.jsonl` 的 `reference` 指向单题归档。先检查 `result.json` 和 `collector.jsonl`，再按以下路径复核。

- `requests.jsonl` 每次尝试一行。用轮次和尝试号关联 `instances/<harness>/trace/model-requests.jsonl`。原始文件为单调时间戳，trace 中首尾内容延迟为相对请求起点的纳秒数。
- `tools.jsonl` 记录 Workload 进程给出的执行区间与回执。用 `id` 关联 `trace/tool-calls.jsonl` 的 `invocation_id` 和下一次请求的 `feedback`。同时核对关联的上下文输入及工具前后双侧快照。
- `instances/<harness>/resources/light.jsonl` 和 `workload.jsonl` 每 200 ms 分别读取两侧 CPU 和内存。默认 standard 还按 2 秒周期读取两侧进程树的 RSS、PSS、USS 和整机指标。明细分别保存在 `host-samples.jsonl` 和 `workload-host-samples.jsonl`。工具调用前后另取 `tool-snapshots.jsonl`。可显式选 `--profile light` 省略慢速明细。
- 复核时从快速采样文件重算时间窗口、覆盖率、间隔与峰值，核对回执。覆盖率沿用项目定义，100% 不保证捕获短于采样周期的峰值。双侧独立 cgroup 可以覆盖各自的后代进程，不含外部 X 显示服务。

在已准备好外部 checkout 的 Linux 上可运行以下本地回归。HTTP 测试对每个 Harness 注入三次 503，第四次返回 SSE，校验只执行一次工具且收到后续回执，不使用外部密钥。无委派时 HTTP 测试使用临时控制文件，不能代替内核验收。

```bash
ART_EDGE_INTEGRATION=1 ART_EDGE_HTTP_TEST=1 .venv/bin/python -m unittest discover -s tests -p 'test_edge*.py' -v
```

在能委派的 Linux 上用下面的命令验证实际双侧成员、归档和清理。该测试使用 DSH 与 SimuHome。需要已有委派时，在已设置 `ART_CGROUP_PARENT` 的环境中省去包装器。

```bash
scripts/with_cgroup.sh env ART_EDGE_INTEGRATION=1 .venv/bin/python -m unittest discover -s tests -p 'test_edge.py' -v
```
