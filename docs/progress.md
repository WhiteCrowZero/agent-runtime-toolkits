# 实施进度

## 当前范围

项目不再沿用旧版 T01–T16 任务卡、A01–A14 验收路线或固定里程碑。当前实施范围由用户当次任务确定。

下方“历史运行记录”保留当时的命令和结果，旧 CLI 和当时的计划状态只适用于对应记录。当前实现见 [README](../README.md) 和 [实现说明](implementation-spec.md)。

## 2026-12-20 · Edge v5

当前使用 [6 × 4 运行矩阵](edge-matrix.md)。d61140a 收缩注册表并将 DSH 换成 sdk-minimal。4ca1f60 移除旧执行器、评分及其专用回放。314581e 默认请求双侧 cgroup v2 委派，8d5d2cb 增加独立的 Workload 进程明细，abba835 修正 light 档的网关证据校验。使用新目录运行，不迁移历史归档。

WSL 功能验证使用临时输出目录，未请求外部模型。

```bash
xvfb-run -a .venv/bin/art edge --harness all --workload all --task 1 --diagnostic-root-pid --output /tmp/art-v5-grid
.venv/bin/art edge-report /tmp/art-v5-grid --require-all --details
.venv/bin/art edge-report /tmp/art-v5-grid --require-all --require-cgroup
.venv/bin/art edge --diagnostic-root-pid --profile light --harness dsh --workload simuhome --output /tmp/art-v5-light-retest
.venv/bin/art edge-report /tmp/art-v5-light-retest --require-grid
ART_EDGE_INTEGRATION=1 ART_EDGE_HTTP_TEST=1 .venv/bin/python -m unittest discover -s tests -v
uv build --offline --wheel --out-dir /tmp/art-v5-final
```

每个组合第一题共 24 项，固定 SSE 诊断复核 24/24，48 次模型请求、24 次工具调用、24 对快照、24 个上下文关联。6 份视觉环境归档均观察到 Python 和 Unity 进程。加 `--require-cgroup` 按预期拒绝全部根 PID 记录。DSH 的 light 复测和离线 wheel 构建通过。

最终回归 107 项中 105 项通过，跳过内核限额与清理、双侧真实分组两项。六个 Harness 各自收到三次 HTTP 503 后均成功恢复，只执行一次工具并关联一次回执。解包 wheel 后再次复核矩阵 24/24。

本机 WSL 未运行 systemd 用户总线，也无已委派子树。默认入口在创建批次前拒绝运行。HTTP 故障注入使用临时控制文件，不能证明内核隔离与组记账准确性。真实内核委派复核命令见[运行指南](edge-matrix.md)。以下各日期记录仅描述当时版本。

## 2026-12-19 · ZeroClaw 和 PicoClaw 的真实 Gateway 对照

Ubuntu 24.04、2 vCPU、约 3.8 GiB RAM。ZeroClaw 0.9.1（656326907），PicoClaw nightly-50（bbf6893c）。使用 cgroup v2 临时委派和本地回环接口。旧标准档以 c2bdb6b 测量，新主机采样以 24593ef 测量，fd156d4 复核原始文件并测试容器。两次实验串行，未使用外部模型。虚拟机上的原始记录在 `/home/user/art-claws.dgjjpI/before` 和 `after`。运行方式见[实验方法](experiment-method.md#9-轻量-gateway-的-http-对照)。

```bash
scripts/with_cgroup.sh .venv/bin/python scripts/measure_claws.py --output "$E/before" --pairs 5 --variants off standard200 --idle-seconds 1.5
scripts/with_cgroup.sh .venv/bin/python scripts/measure_claws.py --output "$E/after" --pairs 5 --idle-seconds 1.5
.venv/bin/python scripts/claw_report.py "$E/after"
```

每次初始化后，三段 1.5 秒空闲间穿插两批各 300 个 GET /health。优化前 20 次、优化后 50 次，合计 42,000 个计时请求。每行五次试跑，CPU 和样本字节取中位数，耗时变化分别相对该版同轮 off 计算后取中位数。以两批请求总耗时为主，排除固定空闲。标准档仅加载主机侧采集模块，原生档直接由 C 读取器采样。

| Gateway | 档位 | 周期采集 CPU ms | 样本字节 | 请求批次耗时变化 | 请求 P95 变化 |
| --- | --- | ---: | ---: | ---: | ---: |
| ZeroClaw | 旧 standard200 | 1389.75 | 99959 | +2.67% | +27.84% |
| ZeroClaw | 新 standard200 | 153.37 | 13653 | +1.43% | +2.97% |
| ZeroClaw | light1000 | 1.55 | 860 | +2.60% | +8.60% |
| ZeroClaw | light200 | 6.06 | 3695 | −0.81% | −0.32% |
| ZeroClaw | light100 | 12.39 | 7514 | +5.37% | +13.58% |
| PicoClaw | 旧 standard200 | 1543.53 | 110347 | +13.14% | +41.93% |
| PicoClaw | 新 standard200 | 206.53 | 17290 | +4.16% | +12.50% |
| PicoClaw | light1000 | 1.65 | 862 | +2.18% | +9.75% |
| PicoClaw | light200 | 6.98 | 4076 | +2.44% | +4.84% |
| PicoClaw | light100 | 13.57 | 8156 | +1.65% | +3.00% |

所有周期源按自身周期计算的覆盖率均为 100%。light200 的最大间隔分别为 203.0 和 202.8 ms，两者各 10 批均有完整点。light1000 在 PicoClaw 有 2 批空窗。light100 的采样 CPU 和写入量约为 light200 的两倍。建议常驻测量优先选 200 ms，短窗口再加密。仅五组配对，分开两轮实验的主机状态可能变化，负值不能解释为加速。单批有采样点也无法观察每个毫秒级请求的峰值。

标准档主机采集线程 CPU 中位数分别降低约 89% 和 87%。包含解释器启动和汇总的独立 Python 观察进程 CPU 中位数从 2005.16、2145.69 ms 降到 740.66、769.05 ms。峰值 RSS 仍约 24.95 MiB。light200 原生读取器的全进程 CPU 中位数为 42.68、46.29 ms，约占单核 0.72%、0.71%，峰值 RSS 均约 1.90 MiB。它的采样循环 CPU 已包含在内。两种档位的观察成本都不含 HTTP 驱动。light200 下目标组的 memory.peak 中位数为 7.54、7.95 MiB，组记账与进程 RSS 口径不同。

### 容器工具链路复核

fd156d4 下用 `scripts/with_cgroup.sh .venv/bin/python "$E/sdk.py" "$D"` 调用 measure_overhead.trial 和 observer_report.report。D 为上一轮 SDK 录制根目录，E 为本次 Gateway 根目录。按 standard200、light200、off 顺序复用同一 Harness 先前的 touch 录制，Pi 另用 reverse.py 反序复核 off、standard200。临时脚本保留在虚拟机。新建录制的标准入口为 `scripts/with_cgroup.sh .venv/bin/python scripts/measure_overhead.py --harness pi --variants off light200 standard200 --pairs 1`。表中每格一次，不能直接用不同批次的时间差估计稳定扰动。

| Harness | 档位 | 墙钟秒 | 周期采集 CPU ms | 周期来源字节 |
| --- | --- | ---: | ---: | ---: |
| Pi | standard200 | 41.690 | 2407.91 | 140530 |
| Pi | light200 | 33.312 | 134.79 | 20107 |
| Pi | off | 33.535 | 0 | 0 |
| OpenHands | standard200 | 32.447 | 2023.95 | 123191 |
| OpenHands | light200 | 28.866 | 121.44 | 17310 |
| OpenHands | off | 28.120 | 0 | 0 |

首轮标准档各有一次工具执行、一对独立快照和两条上下文。Pi、OpenHands 的容器采样分别为 20 个核心点加 3 个完整点、35 个核心点加 4 个完整点。各来源和容器明细覆盖率均为 100%。容器读取器进程 CPU 分别为 1110.83、1136.04 ms，快照等待合计约 63、62 ms。run_wall_ns 从 Docker 信息查询前开始，到监督结束为止，不含末尾容器核验、清理与封存。放行到监督结束按 standard200、light200、off 顺序分别为 Pi 3.815、3.070、3.072 秒，OpenHands 7.030、6.198、6.423 秒。首轮标准档相对 off 墙钟分别增加 24.3% 和 15.4%，不能据此认定已达到 10% 的扰动目标。

Pi 反序的 off 为 34.166 秒，standard200 为 33.804 秒，墙钟相对差 −1.1%。放行后分别为 3.126 和 3.301 秒。标准档周期 CPU 2094.84 ms，周期输出 122239 B。两轮墙钟差变化较大，无法隔离顺序和启动波动的影响。8 次 SDK 回放的任务验收、请求匹配和归档复核均通过。未做五对完整 SDK 扰动验收或留出任务评估。

WSL 执行 `.venv/bin/python -m unittest discover -s tests` 共 152 项，133 项通过，19 项按条件跳过。虚拟机执行 `scripts/with_cgroup.sh .venv/bin/python -m unittest discover -s tests -p 'test_collec*.py'`，45 项全过。最终入口另用 `--variants off light200 standard200 --pairs 1 --rounds 1 --burst 20 --idle-seconds 0.6` 检查两个 Gateway 的自动汇总，六次均通过，未混入上表。

## 2026-12-19 · Linux 真实委派与常驻采集复测

Ubuntu 24.04，内核 6.8，systemd 255，2 vCPU，约 3.8 GiB RAM。以普通用户启动临时委派服务，分别核对观察进程、被测组与 Docker 任务容器。未修改系统级控制器配置。代码版本 de8bec4 用于初测，c81e7ab 修复启动竞态，444cbf1 更新常驻校准。复现实验的入口见 [README](../README.md#linux-上的临时委派和常驻对照)。

### Pi 与 OpenHands 的离线对照

两套实际 SDK 各用本机固定响应录制一次 touch，随后关闭上游。用 `scripts/with_cgroup.sh .venv/bin/python scripts/measure_overhead.py --harness pi --variants off light1000 standard200 --pairs 1` 和对应的 openhands 命令做初测。复测沿用各自的录制，通过同一脚本的 trial 函数依次执行 standard200、light1000、off，使用 observer_report.py 复算。一次 Pi 复测与 ToolSandbox 重叠，下表仅采用另外一次单独复测。每个单元格只有一次正式观测，不能用于统计推断。

| Harness | 档位 | 墙钟秒 | 周期采集 CPU 毫秒 | 周期来源输出 B | Harness 组内核峰值 MiB | 任务容器内核峰值 MiB |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Pi | off | 18.722 | 0 | 0 | 220.16 | 21.24 |
| Pi | light1000 | 20.841 | 14.05 | 2517 | 214.54 | 21.25 |
| Pi | standard200 | 23.241 | 5893.58 | 549923 | 214.96 | 21.25 |
| OpenHands | off | 19.976 | 0 | 0 | 277.13 | 21.09 |
| OpenHands | light1000 | 19.210 | 11.32 | 2383 | 277.87 | 21.08 |
| OpenHands | standard200 | 21.713 | 4635.31 | 475483 | 301.34 | 21.07 |

六次均通过任务验收、请求匹配和归档核验。标准档各有一次工具执行和两条上下文。周期 CPU 是回执中的采集 CPU 合计，不包含全部运行器成本，不能再与运行器进程 CPU 相加。off 仍有启动、起止核验、录制回放和归档。相对 off，light 的单次墙钟变化分别约为 +11.3% 和 −3.8%。尚未达到方法文档要求的五个有效配对，不能断言轻量档无干扰。

初测时，启动器入组前的第一次进程树采样可能绑定旧组。Pi 和 OpenHands 正式标准档分别有 103 和 84 次 group_changed 后的全机扫描。提前确认入组后，复测分别有 112 和 104 次进程树采样，全机回退均为 0。对应的主机进程树采集 CPU 从 8.62 和 6.31 秒变为 3.27 和 2.08 秒。标准档仍有较高成本。

### 独立进程和工作负载

使用 `scripts/with_cgroup.sh .venv/bin/python -m unittest discover -s tests -p 'test_collec*.py'` 验证 41 项，包括 64 MiB 限额、禁用组内交换、半核 CPU、16 个任务的 PID 上限、超限触发一次 OOM kill、成员归属、后代分配和清理。WSL 的 `.venv/bin/python -m unittest discover -s tests` 共 148 项，129 通过、19 跳过。

原生 C 读取器使用 `cc -Wall -Wextra -Werror -O2 scripts/light_sampler.c -o .build/art-light` 编译。分别以 1000 ms 观察两个工作负载。SimuHome 在随机回环端口载入三个 qt1_feasible 场景的 initial_home_config，种子 1、2、3，重置、房间和状态查询均返回 200。发出 SIGTERM 后服务正常关闭，读取器保留退出码 143。ToolSandbox 的 wifi_off 采用脚本化模型回复，实际执行工具，similarity 为 1.0，未记录异常。两者分别有 17 和 30 个样本，读取错误均为 0。这是独立负载采集检查，未接入跨 Harness 和 Workload 的适配器。

### 常驻 Pi RPC

运行 `scripts/with_cgroup.sh .venv/bin/python scripts/measure_gateway.py --reader .build/art-light --output <新目录>`。每档有一次初始化查询、四段 30 秒空闲和三轮各 100 次 get_state。使用真实的 Pi RPC 常驻进程，未运行独立网络 Gateway，也未调用外部模型。

| 档位 | 墙钟秒 | RPC 成功数 | 请求延迟中位数 ms | 读取器进程 CPU ms | 读取器峰值 RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| 只读边界 | 128.424 | 300 | 0.597 | 12.49 | 1.84 |
| 1 秒周期 | 127.746 | 300 | 0.520 | 69.49 | 1.90 |

周期档 128 个样本，覆盖率 100%，最大间隔 1.0012 秒，样本文件 15978 B。读取器 CPU 约占单核 0.054%，其中采样循环读写使用 14.25 ms。运行器、驱动与离线分析不计入原生进程开销。目标组内核峰值为 137.18 MiB，采样峰值为 136.43 MiB。四段空闲各 30 点，末段基线分别为 93.95、94.71、95.41 和 95.71 MiB。三轮请求窗口内均无完整样本，不能给出单轮峰值或恢复比例。首尾变化不能作为泄漏证据。

## 2026-12-18 · 外部 Harness 的可选 eBPF 采集

默认仍为 standard、200 ms。[原生读取器](../ebpf/README.md)和 [Runtime Viewer](../runtime-viewer/README.md)增加进程生命周期、OOM 受害者、直接与内存组回收和调度等待。读取器可用性独立记录，不改变既有周期采集判据。

在 2 vCPU、约 3.8 GiB、Ubuntu 24.04、内核 6.8 的虚拟机临时目录中以本机固定响应执行 `scripts/measure_overhead.py --harness pi --variants standard200 --pairs 0`。最终一次录制和预热回放分别写出 54、56 条记录，回放命中、上游请求为 0。回放读取器 CPU 为 142032 µs，峰值 RSS 为 15597568 B，11 个探针未报告丢失。另用断网、64 MiB 内存和同额 memory-swap 的临时容器执行 72 MiB 分配，子进程退出码 137，捕获 1 个 OOM 受害者和 41 次内存组回收。以上仅验证采集链路，未做开销配对或正式模型测试。

## 2026-12-17 · Pi、OpenHands 和 TB2.1 运行修复

[实验设计与接入原则](实验设计与接入原则.md)适用于当前和未来的实验组合。[实验运行修复计划](实验运行修复计划.md)记录这些原则在本轮实验中的应用。[五题复跑矩阵](../configs/matrices/tb21-retest.toml)共 10 次，无预热。任务使用原题时限和联网策略，取消两套 Harness 的默认步数与费用截停。模型强制流式，临时故障最多额外重试三次。采集在请求过程中保存首个和最近的有效增量时间。中断记录单独标出本地观测终点。

本机 Pi 0.84.1、OpenHands SDK 1.68.0 和 Docker 29.5.2 配合回环模拟模型验证。两套 SDK 在一次工具执行后连续遇到三个 503，第四次尝试恢复，工具未重复执行。强制中断保留推理进展和截停证据。使用 `build-cython-ext` 与 `headless-terminal` 原题镜像分别测试 31 次工具调用加最终响应，工具快照成对，均保存工作区和全局包归档。`build-cython-ext` 临时容器另行核验了原题要求的公开仓库拉取。验证命令见[接入指南](harness-integration.md#openhands-sdk)。这些检查未使用真实模型，不产生正确率结论。

## 2026-12-15 · 移除封存时的自动压缩

外部 Harness 和纯工具回放直接保留四类采样与快照的 `.jsonl` 文件，`result.json` 不再写入 `packing`。归档校验和扰动报告只读取未压缩的 JSONL。下方的压缩率和耗时来自改动前的运行。

## 2026-12-15 · 逐字段采集质量和纯工具回放

这次只变更新运行。保留 Mini-SWE-agent、Pi、OpenHands × Terminal-Bench 2.1、SWE-bench Lite 和任务容器限额。归档布局 v4、窗口口径与回放条件见[数据契约](data-contract.md)。[审查记录](collection-review.md)保留改动前的六格数据和三个参考项目的对照依据。以下更早的试验使用当时的布局。

### 验证范围

- 执行 `.venv/bin/art run configs/matrices/<名称>.toml --plan`。single-task、batch-task、three-by-two 分别展开 2、50、18 次，未出现加载错误和跳过。三套框架和两个数据集的默认矩阵仍是 6 个组合，每个组合一轮预热、两轮测量。
- 执行 `.venv/bin/python -m unittest discover -s tests -q`，95 项通过，10 项需 Docker。以下命令启用完整验证。测试矩阵每格执行一次，使用真实 SDK、任务镜像和数据，模型响应来自本机固定夹具，不使用项目密钥。未运行付费模型、完整 50 题或指定 4 GB 设备实验。

```bash
ART_TEST_MINI_DOCKER=1 ART_TEST_PI_DOCKER=1 ART_TEST_OPENHANDS_DOCKER=1 \
ART_TEST_TB21_DOCKER=1 ART_TEST_3X2_DOCKER=1 ART_TEST_3X2_OUTPUT=runs \
ART_TEST_3X2_SCORE=1 .venv/bin/python -m unittest discover -s tests -q
```

开发中一轮测试使用了变更前的采集进程，新校验器因缺少 `window_start_ns` 拒绝该批回执。该批未计入验收。重启全套测试后以 `runs/collection-3x2/batches/20261215t030505z-ce08ee8ed070490293cca9d8da7432d6/` 为准。

### 六组新归档的抽查与复算

以批次 `attempts.jsonl` 的引用逐份执行 `RunArchive.verify()`，再用 Python 解压全部四类高频流，核对原始长度与回执，按事件 ID 关联模型、工具、上下文和 Docker 事件。

| 检查 | 实测 |
| --- | --- |
| 整机、主机树、容器 | 6 组的 18 个周期来源覆盖率均为 100%。窗口内分别有 194、194、62 个点。启动 ID 摘要全部一致 |
| 内存与 CPU | 333 条主机进程记录中 332 条内存字段齐全。180 个 Runner 和插件区间均有两端的进程 RSS 和非负进程计数增量。10 个工具后续窗口中 8 个没有完整树采样，不能用 RSS 替代 PSS 峰值 |
| 缺测 | 83 条容器进程记录均无法读取 PID 命名空间。194 个整机点均无温度、频率和 zram 读数。整机回收计数及运行器进程读数均为 194/194。Docker 事件进程按其活动期观察到 71 个点 |
| 模型与工具 | 12 次请求对应 12 个上下文。12 个提议中有 10 次实际工具执行，均有前后快照。11 次 Docker exec 全部匹配。OpenHands 的 finish 不触发容器命令。Pi 的 edit 分成读和写两次 exec |
| 内容大小 | Pi 的 read 输出 350 B，框架回执 393 B，下次输入 350 B。edit 分别为 2、94、67 B。Mini 的提交回执占位码与真实退出码各自记录 |
| 存储 | 6 份源运行的文件逻辑大小共 613,564 B，不含评分和批次。高频流从 1,060,284 B 无损压缩至 95,440 B，减少 91.0%，打包合计约 14.0 ms。日志题三份 CSV 共 1,050 B。仅适用于本批短任务 |

另用 `tests/test_three_by_two.py` 中的夹具和 `run_task(..., chat=ChatSession(...))` 复验 Pi × Lite 编辑场景。录制后关闭上游、清空测试密钥并把端点指向不可用地址。严格响应回放命中 2/2，上游请求为 0，提交摘要相同。两次归档在 `runs/pi-edit-fixed/`。此项保留 SDK，区别于下列工具直跑。

### 工具回放与评分

上面的 Docker 测试共 105 项通过，耗时 212.5 秒。集成测试先关闭夹具，再对各 `reference` 调用 `.venv/bin/python -m agent_runtime_toolkits --data-root runs replay-tools <reference>`。6 份回放归档均通过 `verify`。模型请求数和上游请求数均为零，10 次执行、11 个子步骤逐一匹配，6 组提交摘要一致。对原批次和每份回放分别执行 `.venv/bin/python scoring/score.py <目录>`，独立评分均为 6/6 passed。

| 顺序 | Harness | 任务 | `runs/tool-replay/` 下的运行 ID |
| --- | --- | --- | --- |
| 1 | Mini-SWE-agent | TB 日志 | `20261215t030555z-06e01e45f93848908e217728a5939c40` |
| 2 | Mini-SWE-agent | Lite Django | `20261215t030600z-49af01697d6e4b488e8d5b30ccee9ad3` |
| 3 | Pi | TB 日志 | `20261215t030612z-5d3a481d807947e38472b1c8b8f84889` |
| 4 | Pi | Lite Django | `20261215t030616z-6eaac31ea5ca46abb3fb7723456bb1f9` |
| 5 | OpenHands | TB 日志 | `20261215t030628z-bb283451c01d42ae94970205ff3da688` |
| 6 | OpenHands | Lite Django | `20261215t030632z-cd781ec1ee044d4c87be48bfc4868cb4` |

这组结果验证了固定命令和文件动作的执行、归档与评分路径。工具回放只能接受可重建初态和有完整证据的串行 Docker 步骤，不能保证依赖网络、随机数、时间或外部状态的任意任务得到相同输出。

### 校准与开销

- `.venv/bin/python scripts/calibrate_collectors.py --interval-ms 50` 的 9 组检查全部通过。证据在 `runs/collector-checks/studies/b3f13c75a19c4c3ca11d2c96096af242/report.jsonl`。固定工作在 1 核和 0.5 核下的 CPU 相对误差分别为 0.108% 和 0.221%。64 MiB 触页在持有与释放比较中的误差约 0.006%，短命子进程 CPU 误差 1.483%。另核对进程数、线程数、限流、读写及预期超时和 OOM。这些校准验证容器计数路径，不能据此判定所有 SDK 插桩的误差。
- 执行 `.venv/bin/python scripts/measure_overhead.py --harness pi --variants off standard200 --pairs 5` 和 `.venv/bin/python scripts/observer_report.py runs/observer-trials/studies/a1deff4c77954a5f903e94e8d99cb61d`。两次预热、十次正式尝试均通过。5 对正式样本墙钟相对变化中位数 −2.24%，四分位距 1.03 个百分点。符合本机筛选条件，负值不能说明采集加速。标准档总墙钟中位数 5.90 s，周期采集器及事件读取线程 CPU 合计中位数 716 ms。按来源单算中位数，主机进程树 395 ms，容器读取器 238 ms，整机 61 ms，Docker 订阅读取线程 0.40 ms。各项中位数不能直接相加。上下文计量和快照等待墙钟中位数为 0.31 ms 和 7.44 ms。只验证了 Pi 的固定短负载，采集开销不能忽略。
- 另执行 `.venv/bin/art replay-tools observer-trials/20261215t030755z-80f58e4cc2a9417e8a87fff1efcc151c` 验证空工作区文件验收，得到 `tool-replay/20261215t030949z-a97c3f71e94f41d4998c21ba2fdc1e2e`，核验、采集、文件验收与工具回放均通过。按运行标签检查 Docker，未发现残留任务容器。

## 2026-12-15 · 关联采集、严格回放与本地校准

保留 Mini-SWE-agent、Pi、OpenHands × Terminal-Bench 2.1、SWE-bench Lite。三套 Harness 配置显式选用 `standard`、200 ms。虚拟机作为共同的设备边界，只为任务容器设置并核验限额。系统、主机进程树、任务容器和采集开销分别统计。新增记录的关联键、时钟、缺失原因和兼容规则见[数据契约](data-contract.md)。

### 回归和归档

- 执行 `.venv/bin/art run configs/matrices/<名称>.toml --plan`。single-task、batch-task、three-by-two 分别展开 2、50、18 次，最后一组含 6 次预热。没有运行在线矩阵。
- 执行 `.venv/bin/python -m unittest discover -s tests -q`，96 项中 86 项通过，10 项依赖 Docker。下列设置启用本地 SDK、Docker、两道题的提交流程和独立评分。

```bash
ART_TEST_MINI_DOCKER=1 ART_TEST_PI_DOCKER=1 ART_TEST_OPENHANDS_DOCKER=1 \
ART_TEST_TB21_DOCKER=1 ART_TEST_3X2_DOCKER=1 ART_TEST_3X2_OUTPUT=runs \
ART_TEST_3X2_SCORE=1 .venv/bin/python -m unittest discover -s tests -q
```

完整套件 96 项全部通过，最终批次 `20261215t011655z-48e8a57ec0aa470688b926214a8d4295` 的六格均完成采集并通过独立评分，各周期源覆盖率为 100%。逐份执行 `RunArchive.verify()`，现有 138 份封存归档通过完整性检查，其中包含保留的失败案例。`docker ps -a --filter label=agent-runtime-toolkits.run` 未发现遗留容器。

[工具关联示例](experiment-method.md#6-从一次工具执行追查采集证据)采用前一轮本地批次 `runs/p2-loopback/batches/20261215t011320z-06081343eff741d5b85b1575adfda393`。该批次六次运行均完成采集并通过独立评分。使用固定响应、真实 SDK 和 Docker。共 12 次模型请求、10 次工具执行、10 对前后快照和 11 次已关联的 Docker exec。整机、主机进程树和容器分别记录 204、204、79 个周期点，各自窗口覆盖率均为 100%。用 Finding the Right Fit 的 `release_tools/convert_pi.py::parse_session_file` 读取两份 Pi 原生会话，分别核对了请求和工具计数。用 `convert_openhands.py::events_to_messages` 核对两份 OpenHands 原生事件，每题 2 次请求，提出 shell、finish 两个动作，实际执行 1 次 shell。finish 属于 SDK 结束动作。WSL2 中不可用的温度与频率读数留空并记录原因。

### 容器校准

执行 `.venv/bin/python scripts/calibrate_collectors.py --interval-ms 50`。证据在 `runs/collector-checks/studies/fac73082bfdc41c0ba98eb6f0e958e77/report.jsonl`，九项均通过。正常 CPU 和半核组相对误差分别为 −0.023% 和 +0.223%，半核组记录 43 次限流。64 MiB 触页相对基线和释放后的误差为 +1.14% 和 +0.006%。并发组观测到 4 个进程、7 个线程、7 个 PID 控制器任务。短命子进程组累计 CPU 误差 +1.28%。应用读写各 16 MiB，这次块写入也为 16 MiB。超时与容器 OOM 都保留独立终态和完整采集。

保留两组排错证据。目录 `3636994cd9f048d0a0ec9e0621dc73a8` 中的容器没有写入控制目录的权限，已改用目录所有者的 UID/GID。目录 `ddfc3be040cb4725ac4cb39f85d8463d` 中两组 CPU 对照偏高约 8%，原参照遗漏解释器启动和退出。复测用完整子进程 CPU 对照 cgroup 增量，保留循环单独计时和原 5% 阈值。

### 严格回放与扰动

按[实验方法](experiment-method.md)运行 `scripts/measure_overhead.py` 和 `scripts/observer_report.py`。本地合成上游只在录制时运行。Mini 和 OpenHands 各做一次预热回放，命中 2/2，上游请求为零。OpenHands 原先因 SDK 每次随机生成 prompt_cache_key 而失配，失败保留在 `runs/observer-trials/studies/e8f42f6f2dd648b495e5dbf0491c7d12`。修正后按录制引用生成会话 UUID，仍比较完整 JSON 摘要。

Pi 的主任务和留出任务分别位于 `runs/observer-trials/studies/de0508d95517439e8d338e5feb43e7ab` 和 `runs/observer-trials/studies/65a69aa8cdf3474b9c803696e5d13c6c`。每组的 `journal.jsonl` 保存运行引用，`report.json` 保存逐次读数和配对汇总。8 次预热和 40 次正式回放全部命中，上游请求均为零。各档正式测量均为 5/5 有效。下表为主任务相对 off 的配对墙钟变化，以及各档周期采集开销的中位数。

| 档位 | 墙钟变化中位数 | 四分位距（百分点） | 采集 CPU（ms） | 采集写入（字节） |
|---|---:|---:|---:|---:|
| basic 200 ms | +0.53% | 2.04 | 175 | 83,723 |
| standard 200 ms，关闭插件 | −0.36% | 2.45 | 378 | 126,706 |
| standard 200 ms | −0.46% | 2.35 | 461 | 133,191 |
| standard 500 ms | +2.12% | 2.03 | 322 | 59,854 |
| diagnostic 50 ms | −0.55% | 0.41 | 1,154 | 634,430 |

200 ms 档开启插件相对关闭插件的墙钟变化为 +0.14%，上下文计量和快照等待中位数分别为 0.31 ms 和 7.25 ms。留出任务上 standard 200 ms 相对 off 为 +1.43%，四分位距 3.96 个百分点。主任务和留出任务均满足预设上限，按优先顺序选用 200 ms。小幅负值可由运行波动产生。诊断档的采集 CPU 和写入量更高，仅供诊断。

以上结论限于本机 WSL2、固定响应和短任务。仅 Pi 做了正式扰动配对。其他 SDK、真实模型、指定 4 GB 的虚拟机和目标真机均需各自复测。原始证据保存在本地 `runs/`，未纳入 Git。

## 2026-12-14 · 统一执行与采集，验收三个 Harness 和两个数据集

Mini-SWE-agent、Pi、OpenHands 与 Terminal-Bench 2.1、SWE-bench Lite 共用单次执行器。主机进程、任务容器和模型请求分别观测，资源上限仍作用于任务容器。后续[实验计划](重构执行计划.md)以虚拟机或物理设备为资源边界。

- 修复核验失败后仍放行的问题。区分进程启动、放行、监督结束、导出和封存。补采、超时、取消、损坏记录、清理和导出失败均有回归测试。
- 拆分公开任务、运行环境与 Harness。增加 v2 矩阵、输入指纹、采样边界核验、提交摘要和独立评分。六格测试使用独立临时配置，模拟模型返回固定命令，真实运行 SDK、Docker、文件导出及评分。结果只验证这两道题上的执行和采集能力。
- `uv sync --locked --inexact` 安装短命令。`.venv/bin/python -m agent_runtime_toolkits batch configs/matrices/single-task.toml --plan` 和同目录 `batch-task.toml` 分别展开 2 和 50 次，输出摘要与基线相同。`.venv/bin/art run configs/matrices/three-by-two.toml --plan` 重复预览相同，共 18 次，含 6 次预热，0 加载错误，0 跳过。同题在三个 Harness 下的输入和镜像摘要一致。错误的 `--expect-plan` 返回 2，未执行在线矩阵。
- 在 WSL2 本地用 `.venv/bin/python -` 调用 `RunArchive.verify()` 只读核验已有 17 份封存归档，全部通过。其中布局 v3 有 14 份，v2 有 1 份，未注明布局版本的有 2 份。未迁移旧档。
- `.venv/bin/python -m unittest discover -s tests -q` 运行 80 项，70 通过，10 项依赖可选环境的测试跳过。启用以下选项后 80 项全部通过。六格测试每个组合执行一次，无预热，通过 `scoring/score.py` 对批次单独评分。

```bash
ART_TEST_MINI_DOCKER=1 ART_TEST_PI_DOCKER=1 ART_TEST_OPENHANDS_DOCKER=1 \
ART_TEST_TB21_DOCKER=1 ART_TEST_3X2_DOCKER=1 ART_TEST_3X2_OUTPUT=runs \
ART_TEST_3X2_SCORE=1 .venv/bin/python -m unittest discover -s tests -q
```

### 六格回环验收

本地批次为 `runs/p2-loopback/batches/20261214t124014z-c69f7424a6d7488f9288a535e46df62a`。按 `attempts.jsonl` 的 `seq` 取 `reference`，到 `runs/<reference>/` 查看归档，独立报告在 `runs/scores/<reference>/<score_id>/report.json`。TB 和 Lite 分别使用 `log-summary-date-ranges` 与 `django__django-11049`。六格均已放行并保存提交，采集为 `complete`，评分前后归档校验均通过，独立评分均为 `passed`（1）。固定模型响应无法用来估计模型解题成功率。

| seq | Harness | 题目 | 容器测量点 | 主机完整内存记录 / 进程记录 | 工具快照对 / 匹配 exec | score_id |
|---:|---|---|---:|---:|---:|---|
| 1 | mini-swe-agent | TB | 16 | 111 / 112 | 2 / 2 | `fd45602bb9ce46fcad0d4d9a3389e1fa` |
| 2 | mini-swe-agent | Lite | 19 | 122 / 122 | 2 / 2 | `af88858e474344af8db740502de8f8e4` |
| 3 | pi | TB | 10 | 92 / 93 | 2 / 2 | `16d86b98ead644fab58f8fbcdbbaaa63` |
| 4 | pi | Lite | 13 | 100 / 100 | 2 / 3 | `d776f4fa8aa342e8a81eb6197d40ebde` |
| 5 | openhands | TB | 16 | 86 / 86 | 1 / 1 | `fb86cbb558bd493b821cea8220a175b0` |
| 6 | openhands | Lite | 18 | 93 / 94 | 1 / 1 | `af167b1b9cfa4f10b020eecb414ef60b` |

用 `.venv/bin/python -` 从原始记录逐项复核。12 个模型请求对应 12 个上下文快照，10 次工具调用均有前后快照，11 次 Docker exec 全部关联。Pi 在 Lite 的一次编辑触发两次 exec。逐对读取 `memory.current` 和 `cpu.stat`，核对 CPU 累计计数不倒退，并从 UTC 重新计算周期样本行号。六组共有 92 个测量窗口内的容器周期点，覆盖率均为 1.0。另核对采样回执中的记录数、测量窗口、任务输入及评分来源摘要。最后用 `docker ps -a --filter label=agent-runtime-toolkits.run` 复查，未发现带运行标签的残留容器。

主机内存完整记录要求 PSS、USS、匿名 RSS、文件 RSS 和 swap 均非空。表中分母为已写出的进程观测次数，同一 PID 可以出现多次。本次 607 条中 604 条完整，另 3 条记录为 `status=partial`、`smaps_rollup=missing`。采样器另报跳过 2 次。分析时按字段检查 `memory_availability`，缺值不可补零。短工具可能在两个周期点之间完成，前后快照仍可用于计算窗口内的 CPU 增量。

## 历史运行记录

| 时间 | 任务 | 状态 | 实际操作与环境 | 证据 | 验证结果与遗留项 |
| --- | --- | --- | --- | --- | --- |
| 2026-12-05 | 规划 | passed | Windows 项目目录，完成实施规格 | README 与 docs | T01 为下一项实施任务 |
| 2026-12-05 | 项目骨架 | passed | Windows、Python 3.12.6。锁定安装、版本、环境探测、配置检查、归档自检、校验及 wheel 构建 | `scaffold/20261205t145805z-aaa3c693878a4d1a8cd44585411de530` | 6 个单元测试通过。封存、任务校验与 7 个文件摘要核验通过。正式测量资格为 false。 |
| 2026-12-05 | T01 环境能力盘点 | blocked | WSL 2.1.5、Ubuntu 24.04.4 LTS、Linux 5.15.146.1-microsoft-standard-WSL2、x86-64 | 下方 T01 预检 | WSL Docker 集成不可用，Windows Docker Desktop Linux Engine pipe 不存在。CPU、内存和进程控制器挂在 v1，根目录不是统一 cgroup v2。待环境恢复后复验。 |

| 2026-12-05 | T01 环境能力盘点 | passed | WSL Ubuntu 与 Docker Desktop 29.5.2 均切换为统一 cgroup v2 | `preflight/20261205t151619z-cae478889d164dc1a053e4072cbdb08e` | 从 Ubuntu 执行 `doctor --probe`。守护端读容器和采集器不同资源组，并核对 CPU 0.5 核、内存 128 MiB、swap 0、pids 64 四项实际值。 |

| 2026-12-05 | T02 校准样本与验证器 | passed | Ubuntu 中运行 7 种负载入口，固定工作区重建，校验三种小任务的正确和错误结果 | `fixture-validation/20261205t152020z-1888ac380d994b18bdcdc8e5b5763167` | 15 项通过，归档哈希验证 26 个文件。公开任务资格测试列入 T10。 |
| 2026-12-05 | T03 状态、流式记录和归档恢复 | passed | WSL2 执行生命周期、单写入流、干运行和恢复故障回归 | WSL unittest 8/8 | 死亡写入者的部分日志可校验，活跃写入者不受影响。正式运行最小配置继续由后续适配器扩展。 |
| 2026-12-05 | T04 容器执行 | passed | 正常、退出失败、启动失败、超时、OOM、取消 | 见下方 T04 结果 | 容器实际预算已核对，起止快照与独立验证可读。周期采样及细分指标列入 T05。 |

| 2026-12-05 | T05 资源采集与校准 | passed | Ubuntu、Docker cgroup v2。实例外常驻采集并封存原始和标准样本 | 见下方 T05 结果 | 10 个回归用例通过。已验证软硬限额、时序、档案迁移、采集失效与恢复。WSL 缺失 PSI 和峰值计数器，需真机补测。 |
| 2026-12-05 | T06 历史记录，Codex 接入已后移 | superseded | Ubuntu 内 `codex --version` 为 0.174.0，`codex login status` 返回未登录 | `codex_login_status_exit=1` | 仅检查是否存在 `CODEX_API_KEY` 或 `OPENAI_API_KEY`，Windows 与 WSL 当前进程均无配置。待用户完成 WSL 登录后执行正式的真实云端用例。 |

| 2026-12-05 | GLM 短请求 | passed | `glm-5.3-flash` 返回 `OK`，保留无凭据的摘要 | `provider-smoke/20261205t155621z-e3244c748afa4b30af17625de263f0bb` | HTTP 200，输入 16、输出 44，共 60 token。此项仅为模型接口检查。 |
| 2026-12-05 | T06 Terminus-2 小任务 | blocked | `uvx --from harbor==0.28.0 harbor --version` | WSL 下 PyPI `/simple/litellm/` 一次重试后仍超时 | 依赖尚未装好。优先修复 PyPI 可达性，随后只运行一个限长小任务。 |
| 2026-12-05 | Ollama 可用性 | pending | Windows `ollama list` | 守护端响应，模型列表为空 | 待 `qwen3:0.6b` 到位后再测本地短请求。 |

| 2026-12-06 | T06 Harbor 安装 | passed | Ubuntu 上用户完成 Harbor 0.28.0 安装，离线命令可执行 | `uvx --offline --from harbor==0.28.0 harbor --version` | PyPI 阻塞已解除。 |
| 2026-12-06 | T06 Terminus-2 × GLM 小任务 | in_progress | 一次真实小任务，GLM 代理限制最多两次上游请求，每次最多 256 输出 token | `harbor-smoke/20261205t160746z-35a8043fea1943cf91f907b2e695f32d` | 实际两次云端请求共 1928 token。写文件动作与独立验收通过，得分 1.0。agent 到期超时，ATIF 记录一条工具调用和一次有效响应的 952 token。 |
| 2026-12-06 | T07 本地确定性夹具 | in_progress | 真正的 Terminus-2 与 Docker，小任务，合成模型通过本地端点提供两个预期响应 | `harbor-fixture/20261205t161255z-faee1a43824245258f1bc4b4b55551ea` | 两次匹配、零云端模型请求，文件验收 1.0 且正常退出。约 200 ms 间隔，抓到 23 个容器样本。已核验 11 个档案文件。后续接真实云端请求录制与重放。 |
| 2026-12-06 | T09 离线报告和导出 | in_progress | `compare`、`export` 只读取封存记录，实测计量分别显示平台请求与 ATIF 用量 | `runs/reports/harbor-smoke` 和 `runs/reports/harbor-fixture` | 真实运行显示任务通过 1/1、正常结束 0/1，跟踪平台 1928 与 ATIF 952 token。按采样窗口和假设分组。WSL 回归测试 16/16。 |
| 2026-12-06 | Ollama 本地对照 | passed | Windows Ollama 0.40.21，Ubuntu WSL2 通过回环访问 `qwen3:0.6b` | `/api/version` 与 `/v1/chat/completions` | 固定 seed、关闭思考、输出上限 24。回复 `OK`，输入 19、输出 2，共 21 token。 |
| 2026-12-06 | T06 Terminus-2 × Ollama 小任务 | in_progress | Docker cgroup v2，容器资源采样间隔 200 ms，固定 seed 与温度，最多两轮 | `harbor-ollama/20261205t181636z-636fd929488641878b5f7a90dce90fd8` | 正常退出。模型只执行 `echo OK`，未创建目标文件，独立验收得分 0。ATIF 输入 1696、输出 267 token，容器 51 个采样点，采样内存最大约 13.6 MiB。 |
| 2026-12-06 | T06 本地提示词试验 | passed | 先测试带 `printf` 示例的提示，随后固定为单行重定向指令和明确的终端回车要求 | `harbor-ollama-guided/20261205t181956z-50412f67cc644c818c35c1b4612d5e13` | `printf` 变体因模型把换行写入引号内而失败，保留原始轨迹。提示词已作为不同实验输入留档。 |
| 2026-12-06 | T07 本地录制 | in_progress | `harbor-record`，固定任务快照、Harbor 0.28.0、AgentSysPerf 上游提交、Ollama 0.40.21 与模型摘要 | `harbor-ollama-record/20261205t182508z-178e6101871742e1a59a0df41fac266b` | 正常退出，验证得分 1.0。两次真实请求合计 2070 token，与 ATIF 一致。容器采到 51 点。20 个档案文件通过核验。 |
| 2026-12-06 | T07 本地录制回放 | in_progress | `harbor-replay` 三次复跑，只启用 `lo`，Windows Ollama 接口在隔离命名空间不可达 | 见下方本地录制回放 | 3/3 正常退出、各消耗两条记录并通过文件验收。改目标文件名后标记 `replay_failed`。命中与失配的上游请求均为 0。 |
| 2026-12-06 | T10 校准矩阵 | in_progress | `batch --plan` 复核两次，再运行 1 核与 0.5 核合成 CPU 校准 | `calibration/batches/20261205t183038z-024dc0ad07a34d27954762d37fe74e54` | 两次计划一致，两项真实执行均通过，保存配置快照、顺序与运行引用。公开基准与三 Harness 矩阵仍待完成。 |
| 2026-12-06 | T08 兼容性预检 | in_progress | Harbor 0.28.0 的 OpenCode/Pi schema、WSL Node.js 22.22.3、本机 Ollama 访问 | Docker 临时容器经 `host.docker.internal` 读取 Ollama 0.40.21 | 两个 Harbor 适配器入口可用。本机 WSL 无独立 OpenCode/Pi CLI，Harbor 内部模型工具流仍待小任务实测。 |
| 2026-12-06 | T10 公开任务预检 | blocked | 检查两项 Terminal-Bench 2 的锁定源码、校验脚本和 Docker 清单 | [公开任务候选](../benchmarks/public-candidates.md) | 本机缺两份预构建镜像。验证器包含 apt 与 PyPI 准备步骤，离线验证前需要冻结依赖。 |
| 2026-12-06 | T10 原始参考解与验证器 | in_progress | 两份镜像已缓存，`RepoDigests` 与锁定清单一致。Harbor 0.28.0 在 Docker cgroup v2 顺序跑两个 Oracle 任务 | `runs/public-qualification/20261206T024438Z-upstream` | 两项各得 1.0，无 trial 异常。原始断言分别 2/2 与 3/3；本运行没有模型调用，原始验证仍需联网安装依赖。 |
| 2026-12-06 | T10 独立断网评分 | in_progress | 使用哈希锁与本地 wheel 断网构建验证镜像。Harbor 用单独的仅回环容器执行原始断言并传入任务产物 | `runs/public-qualification/20261206T024934Z-isolated` | 两项参考解各得 1.0，空输出对照各得 0。保留 3 份产物。原始与断网档案分别核验 29 和 78 个文件。参考解所在容器仍使用原任务网络配置。 |
| 2026-12-06 | Harbor CLI 启动复核 | in_progress | `uvx --offline` 重新解析时缺 Pydantic Core 的解析缓存；改用已安装的 0.28.0 可执行文件复验 | 独立断网评分目录内的 `*.console.log` 和 `*.direct-console.log` | 两项实际验收已完成，项目默认 `uvx --offline` 启动入口仍待恢复。 |
| 2026-12-06 | Harbor 离线入口恢复 | passed | 用户刷新依赖后，从 WSL 的 Linux 原生工作目录复跑 `uvx --offline --from harbor==0.28.0 harbor --version` | 输出 `0.28.0` | 两份 Terminal-Bench 镜像和评分镜像仍可见。T08 待准备 OpenCode 1.19.6、Pi 0.85.1 与 Debian Node.js 22.22.3 容器基础镜像。 |
| 2026-12-06 | T08 容器准备 | in_progress | 用用户提供的 npm 锁定安装和 Node.js 22.22.3 镜像断网构建，试跑三条版本命令 | `runs/installed-images/04ac77fa026645c1b7e98aaa80961b5f` | 容器执行 OpenCode 1.19.6、Pi 0.85.1 和 Node.js 22.22.3。构建日志、基础镜像摘要和 npm 锁文件已保存。 |
| 2026-12-06 | T08 Pi 本地工具任务 | in_progress | `harbor-installed-smoke pi`，Windows Ollama，Docker cgroup v2 | `t08-pi-ollama/20261206t030807z-7a3040cda75a4e4f947ac1c2217841fe` | 正常退出，验收 1.0。一次 Bash 工具动作，两轮用量，67 个容器样本。保留 ATIF、Pi 原生事件和会话。 |
| 2026-12-06 | T08 OpenCode 本地调试 | in_progress | 以 OpenAI Chat Completions 自定义 provider 接入 Ollama，保留原生流与输出 | `t08-opencode-ollama/20261206t030904z-b8f67ba7dbcc4407a39dabd3c1b85382` | 首次因内置 OpenAI provider 协议冲突退出。独立 provider 修复启动。显式关闭思考后记录工具调用，但模型写入缺末尾换行的内容，验收正确给 0。 |
| 2026-12-06 | T10 AgentSysPerf 流式兼容性 | in_progress | 固定提交的真实回放路由，已知 tool-call 索引和 token 用量的合成响应 | `runs/t08-preflight/20261206T030910Z-stream-compatibility.json` | 发出工具块和流终止块，变化输入返回 400。流式用量和工具调用索引缺失，非流式总量 22 完整保留，后续需实测能保留完整流的回放路径。 |
| 2026-12-06 | T08 同一文件任务复验 | in_progress | 使用同一 Bash 命令和同一逐字节验证器顺序跑 OpenCode 1.19.6 与 Pi 0.85.1 | `t08-opencode-ollama/20261206t031015z-0c849a5d644e48dfb1bbebceab15a7d6`、`t08-pi-ollama/20261206t031045z-f2d874b835cc4ddb81a33929182653a7` | 两项各得 1.0、各一次工具动作和两轮 ATIF 用量。容器样本分别 105、101，主机样本分别 141、135。原生文件和快照分别校验 22、23 个档案文件。 |
| 2026-12-06 | T09 两套 Harness 数据迁移 | in_progress | 复制 8 份成功与失败归档到新数据根。只启用回环并移除外部命令搜索路径后运行 `compare`、`export` | `runs/reports/t08-portability/20261206T031131Z` | 原目录与迁移目录的报告逐字节相同。18 项回归测试通过。 |
| 2026-12-06 | T10 流式引擎准备 | passed | 校验已缓存的 WireMock 3.13.2，用只启用回环的容器加载固定 SSE 样本 | `runs/t10-wiremock/20261206T031721Z-protocol` | 响应字节一致，保留两段调用的工具索引、最后一帧的 22 token 用量和结束标记。修改用户语义返回 404。 |
| 2026-12-06 | T10 流式录制接口 | passed | 用 WireMock 录制内部网络中合成上游的响应，重启到只启用回环的容器，加载生成的匹配规则 | `runs/t10-wiremock/20261206T032356Z-record-playback` | 一条严格 JSON 匹配规则。流式正文的录制与回放摘要一致。改动语义返回 404，回放容器没有代理规则。 |
| 2026-12-06 | T10 OpenCode 流式回放小任务 | passed | `harbor-stream-record opencode` 后连跑三次 `harbor-stream-replay`，再用 `--change-input` 验证失配 | 录制 `t10-opencode-record/20261206t033330z-b4a2c3a92a5d47cd850283c5bfff026e`，比较报告 `runs/reports/t10-stream-20261206T033931Z/t10-opencode-replay` | 三次各匹配 3 次请求，SSE 正文摘要匹配，独立验证得 1.0。改输入后 2 次失配，验证得 0，CLI 退出 1。证据为 WSL2 功能试验。 |
| 2026-12-06 | T10 Pi 流式回放小任务 | passed | `harbor-stream-record pi` 后连跑三次 `harbor-stream-replay`，再用 `--change-input` 验证失配 | 录制 `t10-pi-record/20261206t033700z-a1b974ab2f5342429326764f6d17e11f`，比较报告 `runs/reports/t10-stream-20261206T033931Z/t10-pi-replay` | 三次各匹配 2 次请求，SSE 正文摘要匹配，独立验证得 1.0。改输入后 4 次失配，验证得 0，CLI 退出 1。证据为 WSL2 功能试验。 |
| 2026-12-06 | T10 Codex Responses 预检 | blocked | 在隔离 Docker 网络内使用现有 Codex 0.174.0 和本地 Ollama 执行一个 Bash 写文件任务 | `runs/t10-wiremock/20261206T034010Z-codex-responses` | 首次请求返回完整 SSE，实际文件已生成。第二次请求为 4123 token，Ollama 本地上限 4096，返回 HTTP 400。需要为已安装模型提供至少 8192 的本地上下文配置，再核验工具结果续轮和隔离回放。 |
| 2026-12-06 | T10 Codex 关闭思考对照 | blocked | 原样重发失败的第二轮 Responses 请求，只增加 `think: false`，保留 `reasoning.effort: none` | `runs/t10-wiremock/20261206T035843Z-codex-think-off` | Ollama 仍返回 HTTP 400，输入长度仍为 4123 token，实际上下文仍为 4096。 |
| 2026-12-06 | T10 Codex Responses 续轮 | passed | 核验新模型标签为 8192 上下文，用本地 Ollama 跑同一任务，再用从缓存原生二进制构建的 Codex 镜像运行 Harbor 独立验收 | `runs/t10-wiremock/20261206T040725Z-codex-responses-8192`，镜像 `runs/installed-images/67543b7df7c64eb981b73e79018d5d75` | 两轮均返回完整 Responses SSE，目标文件 3 字节。Harbor 评分 1.0，ATIF 保留工具调用与两轮用量。 |
| 2026-12-06 | T10 Codex 流式回放小任务 | passed | 先记录两次匹配失败以定位每次运行生成的消息 ID 和多行规则解析，再按限定格式匹配。重录后连续跑三次正向回放与一次目的文件名失配 | 录制 `t10-codex-record/20261206t041617z-97290d5623d14fff9df0f6a3d5e37224`，回放实验 `t10-codex-replay` | 三次各命中两轮并达到评分 1.0，响应正文摘要相同。更改输入后 CLI 退出 1，保持断网。运行时标识、日期和计时匹配限定格式，任务指令与工具输出仍按原样匹配。 |
| 2026-12-06 | T10 公开任务运行镜像 | in_progress | 从已核验的两份任务源、镜像和评分锁构建两个公共运行环境，镜像内实测 Node 与三个 Harness 版本 | `runs/public-runtimes/a3d2c6805dd24354` | 两份镜像断网构建成功，保留原始任务指令、断网评分容器和上游断言。等待实际 Harness 的公开基准资格。 |
| 2026-12-06 | T10 三套小任务批次 | passed | 对三套 WireMock 录制两次生成批次计划，固定顺序为 Codex、OpenCode、Pi，每套预热与测量阶段各一次 | `t10-stream-batch-qualification/batches/20261206t042028z-c90521878d6a4258bbb9bad14ff74f5b` | 两次计划相同，6 次任务与请求匹配均通过。保存预热标记、计划和运行引用。该批次验证执行机制，用例为内部小任务。 |
| 2026-12-06 | T10 OpenCode 公开任务本地资格 | failed | `log-summary-date-ranges` 保持原始指令与断言，90 秒 Harness 上限，Ollama `qwen3:0.6b-ctx8192` | `t10-opencode-record/20261206t042427z-2d0d58b70fe24cd09167ab543568d522` | 完成录制与评分。Agent 只执行读文件，未生成 `/app/summary.csv`，两条独立断言失败，得分 0。WireMock 三次成功请求的服务窗口并集约 65 秒，其中包含本地模型与代理处理。 |
| 2026-12-06 | T10 公开任务失败回放 | passed | 在只允许内部通信的网络重放 OpenCode 的三条请求，再由同一隔离评分器评分 | `t10-opencode-replay/20261206t042919z-b5c90c19a7314b059cab3c64d7cf3a86` | 三条全部命中，响应正文摘要一致，上游连接 0，原始得分 0 可重现。CLI 返回 1 并保留 `matched` 与 `failed` 两项独立状态。 |
| 2026-12-06 | T10 Pi 公开任务本地资格 | failed | 与 OpenCode 使用同一公开快照、模型标签、时间上限与评分镜像 | `t10-pi-record/20261206t043108z-cf188879c1b4407e90c3bc0bf1bd545c` | 录制一条模型请求，无实际工具动作，未生成目标 CSV，得分 0。请求中的 `max_completion_tokens = 256` 和末帧实际 `completion_tokens = 2676` 分别归档。 |
| 2026-12-06 | T10 Codex 公开任务本地资格 | failed | 用同一公开快照和评分镜像，Ollama 8192 上下文，Codex Responses 流为独立录制 | `t10-codex-record/20261206t043226z-bfc4d6b851a941a385106873275ed3f4` | 正常结束，四轮用量与三次工具动作留档。未生成目标 CSV，两个断言失败，得分 0。 |
| 2026-12-06 | A05 云端资格准备 | blocked | WSL 检查 `codex login status` 和实验用云端凭据变量是否可用 | WSL Codex 显示未登录，当前进程无 OpenAI 或 GLM 凭据变量 | 所有小任务回放使用本地录制，真实云端资格需要可用的模型服务授权。 |
| 2026-12-06 | WSL2 异步双实例监测 | passed | `harbor-async` 对 OpenCode 和 Pi 的固定录制做两轮单跑与同机并发，核对实际 cgroup 与 Agent 时间窗 | `runs/harbor-concurrency/batches/20261206t043724z-3a3c53bcf31a4577b9ce37ac06254b31` | 8 次均通过独立评分并命中回放，核验 212 个归档文件。Agent 窗口分别重叠 2.677 和 2.532 秒。每实例 1 核、512 MiB，耗时中位数 OpenCode 从 11.84 到 14.30 秒，Pi 从 2.81 到 3.02 秒。报告保留 CPU 限流、内存、进程线程、网络、用量和采样覆盖。 |
| 2026-12-06 | T09 报告与本轮归档复核 | in_progress | WSL 回归、封存校验、离线导出和 wheel 构建 | `runs/reports/harbor-ollama-record` 与 `runs/reports/harbor-ollama-replay` | 单元测试 17/17，录制与四次回放归档核验通过，两次批量校准各核验 23 个文件。wheel 构建成功。 |

## T01 预检

- PowerShell 执行 `wsl.exe --list --verbose` 确认 Ubuntu 是 WSL2。通过 Ubuntu 内的 `docker version --format "{{.Server.Version}}"` 检查 Docker 服务，输出要求启用该发行版的 Docker Desktop WSL 集成。
- Windows 执行 `docker.exe version --format '{{.Server.Version}}'`，无法连接 `npipe:////./pipe/dockerDesktopLinuxEngine`，该管道不存在。
- Ubuntu 内执行 `findmnt -t cgroup,cgroup2 -o TARGET,FSTYPE`。`/sys/fs/cgroup/unified` 为 cgroup2，CPU、内存、块 I/O 和 pids 分别挂在 cgroup v1。`/sys/fs/cgroup/cgroup.controllers` 不存在。
- 恢复点是从同一 Linux 环境核验 Docker daemon 和统一 cgroup v2。两者可用后，再执行带标签的限额探针，证明 Docker 实例的 PID 与资源组可观测。

## T01 复验

- 在已有 `[wsl2]` 配置中加入 `kernelCommandLine=cgroup_no_v1=all systemd.unified_cgroup_hierarchy=1`，保留原配置备份后重启 WSL 和 Docker Desktop。Ubuntu 的根 cgroup 已是 `cgroup2fs`，可用 CPU、内存、I/O 和 pids 控制器。
- Docker Desktop 的容器 PID 在 Ubuntu 进程命名空间中不可见。采集探针改在 Docker daemon 的主机 PID 和 cgroup 命名空间执行。读取容器禁用网络、移除 Linux capabilities，与受试容器使用不同资源组。
- 本机 Linux 5.15 未编入 `CONFIG_PSI`，也没有 `memory.peak` 和 `pids.peak`。当前记录明确标记缺失。后续报告分别记录内核计数峰值和采样最大值，正式压力实验使用支持 PSI 的目标环境。
- 测试使用本地 `python:3.12-slim`，保存实际镜像 ID 和摘要，无需拉取。

## T04 结果

| 情况 | 校准运行 ID | 结果 |
| --- | --- | --- |
| CPU 正常完成 | `20261205t152635z-390123f98127423b9bc67b8348ae4e66` | 验证通过。容器 CPU 3.472 s，任务总耗时 3.538 s。 |
| 异常退出 | `20261205t152932z-6858874e0a7e4c09a2e60b62a50a0be5` | `exited_error`，退出码 42。 |
| 起步失败 | `20261205t152935z-cfc23a678c7e400aa3a62820c3f63b2a` | `launch_error`，验证未执行。 |
| 限时 | `20261205t152700z-a9ea23d6ca254fa2b8cce23a25c3b40d` | `timeout`，记录 SIGTERM。 |
| 48 MiB 内存限制 | `20261205t152724z-3929d6e909d94c4093a8b300fd716e21` | `oom_killed`，读取容器的 OOM 证据。 |
| 取消 | `20261205t152936z-ece14c6c47834fbabf9d3e291cc74de5` | `cancelled`，保留证据并关闭项目容器。 |

Docker Desktop 绑定挂载测试期间曾见到 WSL 对 Windows 盘工作目录的查找异常。复验在原生 Linux 当前目录运行，使用项目数据根和 Benchmark 数据的显式路径，连续异常场景均通过。

## T05 结果

| 情况 | 归档 | 观察 |
| --- | --- | --- |
| CPU，200 ms | `calibration/20261205t153252z-7b79af03384149a79fac0d56b21156e9` | 17/17 有效采样，累计计数非递减。实例 CPU 3.515 s，工作进程测得 3.398 s，差 116 ms，在 5% 内。 |
| 时序，500 ms | `calibration/20261205t153354z-dfa462b0ff0743a4af187fd6c02d3b55` | 12 秒窗口覆盖率为 100%。 |
| 内存 | `calibration/20261205t153410z-ef574557f9114f4fa141b1d8056683b7` | 触页 64 MiB 后采样增加 67,239,936 字节。保留采样最大值字段。 |
| 进程线程 | `calibration/20261205t153418z-42f64d5d677944c196a515fb54f09767` | 采到至少 4 个进程和 7 个线程。 |
| 短命子进程 | `calibration/20261205t153423z-8ebac8cf82e54d4a90dad0591b7c055a` | 独立验证器通过，工作计入资源组 CPU 增量。 |
| 块设备 I/O | `calibration/20261205t153427z-62506b4325d74348a1e3afdc06e4ea86` | `io.stat` 写入增量为正，观测含底层写入与缓存行为。 |
| 隔离容器网络 | `network-calibration/20261205t153526z-ea506d9e7d874dd3afacdfc1254459eb` | 1,048,576 字节应用负载的散列匹配，容器 eth0 TX 增量 1,051,506 字节，含网络开销。 |
| CPU 限流 | `calibration/20261205t153633z-687ecaaddd2642fcac8011e09bdd24b0` | CPU 0.5 核预算，实际增加 70 个限流周期。 |
| 采集端异常 | `calibration/20261205t153644z-3cf5a8fc13344ceeab50888691cbe8ec` | 停止本次运行自己的采样容器。负载验收通过，归档明确标记采集部分失效，CLI 返回 1。 |

采集器 CPU 和 RSS 进各次归档。正式三档扰动实验保留到 T11。

## 本地录制回放

| 情况 | 归档 | 验证 |
| --- | --- | --- |
| 离线回放 1 | `harbor-ollama-replay/20261205t182531z-ce880fc850384d2692142d61e851becc` | 奖励 1.0。两轮命中，25 个容器样本。 |
| 离线回放 2 | `harbor-ollama-replay/20261205t182624z-390ba7fa2f344df284f58b99cb5e5f72` | 奖励 1.0。两轮命中，25 个容器样本。 |
| 离线回放 3 | `harbor-ollama-replay/20261205t182828z-4cce734aa3dc4da380338fb9e5317278` | 奖励 1.0。两轮命中，主机进程树 68 个样本，容器 25 个样本。 |
| 改目标文件名 | `harbor-ollama-replay/20261205t182931z-84704c3ebdc14753a4b549ccfa12a7a1` | 匹配失败，返回码 1。Harbor 内部重试产生九次本地拒绝，实际执行零条工具动作。 |

主机进程树用 psutil 7.2.2 记录 Harbor 启动器及可见后代。容器 CPU 与内存使用 Docker 守护端可见的 cgroup v2。第三次回放中 Harbor agent 执行约 1.74 秒。容器采样窗口内 CPU 增量约 0.454 秒，内存采样最大约 9.48 MiB。进程树范围包含 Harbor 的运行与启动支持进程，合计 RSS 含共享页，短命进程可能错过。当前采样范围保持独立，具体工具阶段仍需更细粒度的埋点。

AgentSysPerf 用规范化后的首条用户消息加轮次匹配，已经验证首条输入语义修改。后续工具输出语义变化、原始流式分片与云端端点录制留待各适配器继续验证。Harbor 自带的 `--record` 用于记录工作区文件变化。 [AgentSysPerf 源码](https://github.com/intel/agentsysperf/tree/3f3219036b7d77e4897adcd68596edfb20a3ab94/src/replay) · [Harbor 工作区回放](https://docs.harborframework.com/jobs/record-and-replay)

## 外部 Harness 统一接入进度

| 日期 | 工作 | 状态 | 环境与证据 | 结果与遗留 |
| --- | --- | --- | --- | --- |
| 2026-12-09 | 统一外部 Harness 生命周期与 Mini-SWE-agent 首个适配器 | passed | WSL2 Ubuntu、uv 0.13.12、Docker 29.5.2、cgroup v2；归档 mini-swe-smoke/20261209t071401z-d10a55e7ce8343fc91afeaf40bd383ad | 公共 runner 负责配置解析、selector/key 映射、运行隔离、超时、Docker/cgroup 与主机进程采样、独立文件验收及封存。Mini 适配器提供外部源码检查、YAML overlay、命令、运行环境和原生轨迹映射。任务写入并逐字节校验 RESULT.txt，正常退出；容器与主机采样有数据，采样覆盖率 68/69（98.6%）。配置为 smoke，measurement_eligible=false。外部源码版本 2.4.6，revision 04d809ceab9df28f9adaed044884180159172930，忽略行尾差异后工作树干净。 |
| 2026-12-09 | 配置、适配契约与原有单测 | passed | harness check-config；python -m unittest discover -s tests -q | 30 项通过（包含 4 项适配器契约测试）。 |

| 2026-12-09 | Mini-SWE-agent 最终端到端 smoke 与归档 | passed | WSL2；归档 mini-swe-smoke/20261209t072841z-b7ee5b0da2d04f1db7bbfe03a0a6f9b3 | 任务完成、退出码 0、RESULT.txt 独立校验通过；Mini 原生 trajectory.json 与资源采样进入 20 项归档，校验和验证通过。采样 81/82（98.8%），measurement_eligible=false。用项目选择器所选密钥扫描全部归档文件，未发现密钥明文。 |
