# Edge 实验方法

## 性能实验固定题单

[四份正式清单](remote-config.md#选择清单)分别运行 SimuHome QT2 + QT3、SimuHome QT4、τ² Telecom Solo 和 ALFWorld Visual。下表按 Workload 汇总。每个 Harness 使用同一组原生任务 ID 和 seed 42，每题 1 次，重试另计。独立模式打乱全部组合，各 Harness 的实际题序可以不同。[双机冒烟](双机真实采集启动.md)单独归档，不计入下表。

| Workload | 纳入规则 | 题数 | 六个 Harness 单轮计划项 |
|---|---|---:|---:|
| SimuHome | 当前公开快照中由模拟器直接判分的全部可行任务，五类各 50 题 | 250 | 1,500 |
| ALFWorld Visual | 官方 TextWorld 两个验证集的全部配对 ID，在 THOR 视觉环境执行，已见 140、未见 134 | 274 | 1,644 |
| τ² Telecom Solo | 英文 Telecom 完整 base，使用 No-User 模式 | 114 | 684 |
| **合计** | | **638** | **3,828** |

### 论文方法与结果口径

本研究按工作负载分别比较运行时间、CPU、内存、模型等待和工具调用开销，同时报告任务完成、原生得分、超时与采集覆盖率。初步冒烟实验用于检查接入和确定实验范围。正式题单不按单题得分、耗时或人工判断增删。主分析覆盖全部计划任务，逐项指标仅使用有有效观测的样本并报告分母。另在全部 Harness 均成功且采集完整的同题子集上做配对比较，以区分提前失败和完成相同目标的开销。详见[统计口径](#全部任务与共同成功题)。

已知风险包括 SimuHome 频道号字段的评分兼容性、ALFWorld 持物遮挡，以及 30 道 τ² 彩信工单未明示评分所需的充值量。保留这些任务和原生评分，按风险分组补充报告，避免将每个零分都解释为模型错误。

## 各题库的划分依据

### SimuHome 选题与排除原因

从 `data/benchmark/*.json` 的 600 道题中，按[适配器规则](../src/agent_runtime_toolkits/workloads/simuhome.py)保留目标可行且无需 LLM Judge 的 250 道题。[原论文的评测方法](https://arxiv.org/pdf/2509.24282)将这些类别与需要 LLM Judge 的任务分开。完整纳入五类可行任务，避免引入额外的模型判分请求。[官方仓库](https://github.com/holi-lab/SimuHome#readme)说明公开快照在论文实验后重新生成，因此结果仅对应当前快照。

[SimuHome 论文](https://arxiv.org/pdf/2509.24282)提供 Matter 文档检索工具。[上游实现](https://github.com/holi-lab/SimuHome/blob/main/src/agents/tools.py)使用 FAISS 和 OpenAIEmbeddings。默认清单关闭该工具，需按[配置手册](remote-config.md)显式开启。记录结果时应披露检索条件，避免将不同工具集的结果直接合并比较。

| 任务分类 | 原有 | 选用 | 排除 | 依据 |
|---|---:|---:|---:|---|
| 所有类型的不可行题（`infeasible`） | 300 | 0 | 300 | 目标无法满足，考查 Agent 能否识别并解释原因，需要 LLM Judge |
| qt1 可行题 | 50 | 0 | 50 | 目标可行，但回答仍需 LLM Judge 评分 |
| qt2、qt4-1、qt4-2、qt4-3 可行题 | 200 | 200 | 0 | 每类 50 题，使用原生在线评分 |
| qt3 可行题 | 50 | 50 | 0 | 使用原生离线评分，无需 LLM Judge |
| **合计** | **600** | **250** | **350** | |

不可行指任务目标无法满足，模拟器仍能运行这类题。qt1 的 50 道不可行题已经计入第一行。

### ALFWorld Visual 选题与排除原因

[原论文表 1](https://arxiv.org/pdf/2010.03768)、[官方数据说明](https://github.com/alfworld/alfworld/blob/master/alfworld/data/README.md)和 [RoboAgent 补充材料](https://openaccess.thecvf.com/content/CVPR2026/supplemental/Xu_RoboAgent_Chaining_Basic_CVPR_2026_supplemental.pdf#page=6)均列出已见 140 题、未见 134 题。本批用[官方 AlfredTWEnv](https://github.com/alfworld/alfworld/blob/master/alfworld/agents/environment/alfred_tw_env.py) 的两个评测模式枚举 ID，再以相同的 split、任务目录和 trial 匹配视觉轨迹。274 个 ID 均已匹配。文本配对只决定任务范围，不向 Agent 提供文本环境的解法，也不保证视觉任务可解。

| 本批任务类型 | 已见 | 未见 | 合计 |
|---|---:|---:|---:|
| 简单取放 | 35 | 24 | 59 |
| 在灯光下查看物体 | 13 | 18 | 31 |
| 清洗后放置 | 27 | 31 | 58 |
| 加热后放置 | 16 | 23 | 39 |
| 冷却后放置 | 25 | 21 | 46 |
| 取放两个物体 | 24 | 17 | 41 |
| **合计** | **140** | **134** | **274** |

[官方 THOR 枚举逻辑](https://github.com/alfworld/alfworld/blob/master/alfworld/agents/environment/alfred_thor_env.py)从本地两个验证集的 506 条轨迹中排除移动容器、切片等 127 条，得到 379 条视觉候选（已见 187、未见 192）。其中 105 条不在上述配对集合内，已包含 23 条目标容器关系风险记录。论文中应注明使用配对验证集的视觉执行结果，避免将其外推到全部 379 条轨迹。

采用[上游评测配置](https://github.com/alfworld/alfworld/blob/master/configs/eval_config.yaml)中的 THOR Oracle 路径，六类任务、模板目标、300 × 300 画面、关闭平滑导航、`load_receps=false`、最多 50 步。两个验证集均保留。项目使用六个 Harness、当前帧和文本历史，与论文的 Agent 和评测流程存在差异。

### τ² Telecom Solo 选题与排除原因

只统计 τ² 的英文 Telecom 领域，其他领域不计入基数。采用[原论文的 No-User 模式](https://arxiv.org/html/2506.07982v1)，让 Agent 直接读取故障工单并操作运营商侧和设备侧工具，消除用户模拟器的额外模型请求和对话差异。同一工单只计一次，其他交互模式不另计题数。

按[上游 Solo 实现](https://github.com/sierra-research/tau2-bench/blob/main/src/tau2/agent/llm_agent.py)提供策略和工单，保持用户私有场景与参考动作对 Agent 不可见。预检查找需要精确充值量但工单没有数字加 GB 或 gigabytes 的题目。该检查仅提示复核，不判断用户授权是否充分，也不改变评分。

以本地 `data/tau2/domains/telecom/tasks.json` 为题库，按同目录 `split_tasks.json` 的原生 ID 划分。采用[原论文及附录 A](https://arxiv.org/pdf/2506.07982)按故障类型和子任务数量抽取的完整 `base` 114 题。全量 `full` 中彩信故障占 86.8%，选用后占 43.0%，降低单类故障对总体指标的影响。若去掉 30 道充值量提示不足的工单，彩信题占比将降至 19/84（22.6%），改变原有任务构成，因此只作标注。

| 故障类型 | 全量 `full` | 选用 `base` | 其中 `train` | 其中 `test` | 排除（`full` 中未入选 `base`） |
|---|---:|---:|---:|---:|---:|
| 通信服务 `service_issue` | 47 | 29 | 14 | 15 | 18 |
| 移动数据 `mobile_data_issue` | 254 | 36 | 27 | 9 | 218 |
| 彩信 `mms_issue` | 1,984 | 49 | 33 | 16 | 1,935 |
| **合计** | **2,285** | **114** | **74** | **40** | **2,171** |

全部 2,285 题均有工单。排除的 2,171 题仅因未进入官方分层样本，三类互斥。选用的 `base` 是 `train` 与 `test` 的并集，不能把 114 题都报告为独立测试集。若用 `train` 调优，应单列 40 道 `test` 的结果。

选用题中 94 题仅按环境断言计分，20 题同时检查环境断言和动作。[τ² 适配器](../src/agent_runtime_toolkits/workloads/tau2.py) 按 `base` 顺序读取，使用原生 Solo 策略和工具，离线严格回放动作并按原生规则组合奖励。所有入选题的计分依据均不含数据库相等性，因此跳过该比较。用 [remote.toml](../configs/remote.toml) 指定 `--workload tau2-bench` 即可选取全部 114 题。固定回复只查网络状态并结束，用于检查链路。

## 研究问题

- **任务成本与资源**：在指定任务、Harness、模型和设备条件下，记录任务是否通过、运行时长、模型调用与用量，以及 Agent 进程和任务环境的 CPU、内存、进程、线程、I/O、网络等数据。
- **资源受限时的行为**：观察资源压力、工具执行与任务时序，判断运行在哪个阶段受限。因果结论需要有明确的对照实验支撑。
- **并发承载能力**：在明确设备、任务和资源预算的条件下，记录并发任务的完成率、吞吐、时延和失败情况，并保留每个实例的归属。

## 测量边界

- 每个结果都应绑定实际任务、Harness/Agent 版本、模型、运行环境、资源预算和采集配置；不同边界的数据不能直接混为同一指标。
- 任务结果由独立验证器判断。Agent 自报完成、进程正常退出和任务验证通过是不同信息。
- 模型端的 API 用量、远端响应等待，与边缘端 Harness 进程组和服务端整机资源数据分别记录。
- 合成校准、真实模型运行、固定 SSE、WSL2 功能验证和 Linux 真机测量分别标记。WSL2 结果不能代替真机性能结论。
- 容器隔离和监控会改变运行条件。报告需说明实际运行边界；若要归因于被测 Agent 或任务程序，应将启动、采样和环境成本单独考虑。

每个 B 同时只派发一项。双机并跑通过两套独立服务完成，A 端进程组分开计量，B 端整机数据共享。跨批次比较需记录并跑时段、设备条件和模型限流，见[双机干扰检查](vm-pair.md#启动与小规模验证)。原生评分等价性和采集开销仍需单独验收。

## 测量对象

A 只测量 Harness cgroup 及原生后代，另外记录观察组和整机背景。模型 Gateway、固定上游、仿真、任务校验在 B 运行。A 与 B 分别使用本地单调时钟，仅用任务、调用和回执标识关联跨端因果。虚拟机和宿主机共享硬件，不能把两端计数直接相加。B 网关的模型等待含传输、服务排队和推理，无法分离模型服务内部资源。

六个 Harness 统一使用 Workload 业务接口，各自保留原生工具。模型可见的工具定义、调用和后续反馈见 `requests.jsonl` 的 `input.tools`、`calls` 与后续 `input.messages`。A 端组内执行的文件和 Shell 操作计入 Harness 总资源，现有采样无法拆出单次本地调用的精确耗时和资源用量。`tools.jsonl` 和报告的工具耗时只统计 B 端 Workload。比较旧批次时应单列工具策略和工具定义字节数。

## ALFWorld 视觉观察

每次决策只向模型附加当前一张 RGB 图片。任务目标、动作、环境文本反馈和可选命令交给原生会话管理。保留 Harness 自身的推理内容处理与文本压缩，不调用额外视觉摘要模型。单题沿用原生 50 步上限，提前成功可结束。每轮恰好一次模型决策、没有重试且跑满 50 步时，累计输入 50 张次。实际请求次数、重试、用量、缓存命中和字节分别统计。

A 的单帧进程在 SDK 写入会话历史前分离图片，在向 B 发出模型请求前附加最新帧。它与采集器同属观察组，因此 Harness 指标反映文本会话和工具循环的开销。研究完整边缘端代价时需要另列观察组开销和整机背景。其转发时间包含在任务总时长中。旧版原生多帧运行、不同 Oracle 观测设置以及旧版观察组数据应分批比较。

## 运行与对照

1. 按[运行指南](edge-matrix.md)冻结题集、设备、服务、模型、采集档和版本。默认每题新进程、新会话及独立 Workload。分开报告启动和任务执行的 CPU、内存采样峰值与耗时。保留失败、超时和未启动项。
2. 固定 SSE 先行，单独建批次请求真实 API。真实批次可多轮。只有检测到可见正文或工具增量才记录首个有效内容，心跳与角色不计入。缺时间点的原生步骤不推测。通过 VM 网络的时延包含 Windows 转发时需注明。
3. 常驻模式下每个 Workload 按 seed 随机排列任务和 trial，同一题序依次交给各 Harness。独立模式打乱全体组合。续跑只跳过已完成项。使用常驻归档中的进程序号和题间资源变化研究长期行为，异常重启另起一段。
4. 用 `--require-plan --require-cgroup` 复核。分开看执行、原生评测、采集和开销。5% 门槛针对同工作量下关闭周期采集的 Harness，空转与任务分别检查，不能以全机容量为分母。固定响应只用于校准和功能验证。

## 开销筛查

隔离策略固定后再比较 S0 和 S2。两侧均启用 bubblewrap，进程组含隔离启动器及其后代，启动和退出阶段单列。常驻模式跨题保留进程、文件及缓存，报告会话起点、净变化和匿名页、文件页、内核内存。进程启动成本只计算一次。隔离本身的额外成本需另做配对测量，不能用启动微测判定采集器是否满足 5% 门槛。

在同一固定服务上运行以下 A 端对照，示例使用 ZeroClaw 和 PicoClaw 的一条原生题。每批标签必须唯一。S0 只保留起止和必要的公共计量，S1 启用核心采样，S2 启用完整采样。三组均开启网关记录。G0 直连固定服务，G2 由网关转发并记录，G3 仅转发。三组均关闭周期资源采样。

```bash
for group in S0 S1 S2 G0 G2 G3; do
  .venv/bin/art edge --config configs/remote.toml --control "$group" --harness zeroclaw picoclaw --workload simuhome --task qt3_feasible_seed_1 --output "task-$group"
done
for group in S0 S2; do
  .venv/bin/art edge --config configs/remote.toml --control "$group" --idle-seconds 60 --harness zeroclaw picoclaw --workload simuhome --task qt3_feasible_seed_1 --output "idle-$group"
done
# B
.venv/bin/art edge-overhead runs/run-all/task-S0 runs/run-all/task-S2
.venv/bin/art edge-overhead runs/run-all/idle-S0 runs/run-all/idle-S2
```

空转只支持 ZeroClaw REPL 与 PicoClaw Gateway。在输入前由独立进程等待 FIFO 或就绪标志，每秒读取两个组的累计 CPU 和内存。输入驱动不在空转窗口发送健康检查。空转结束再发送正常题目。就绪不可证实、未取得样本或零分母时标未验证。筛查不自动授予性能资格。正式验收仍需独立计量误差、工作量等价、足够的交替重复、P95 和网络、I/O 的对照。

多轮时交替执行 S0→S2、S2→S0。将同一计划、同次启动的设备和相同窗口按配对顺序交给 B，例如 `art edge-overhead runs/run-all/pair-{1..12}-{S0,S2}`（Bash）。一对始终先传 S0。每批只用一次。当前筛查要求两次成功模型请求、一个成功且动作相同的工具调用、有效归档、分组及完整 S2 采集。不同计划与采样周期分开报告。

| 输出 | 计算与含义 |
| --- | --- |
| `percent`、`status` | 同一 Agent 的 (S2 − S0) / S0，任务看全程墙钟、CPU 和内核峰值，空转看 CPU、时间加权内存及采样峰值 |
| `meter_percent.meter_cpu`、`meter_status` | C 采集器自身 S2 CPU / S0 Harness CPU，含两组都有的公共工作。旧档缺自计时则未验证 |
| `meter_percent.incremental_meter_cpu` | C 采集器 CPU 的 S2 − S0，除以 S0 Harness CPU，估计开启周期采样新增的成本 |
| `observer_delta_percent` | 观察组 S2 − S0，除以 S0 Harness 对应指标。包含输入驱动等波动，峰值差不代表同时刻总内存 |

各项以百分数表示。正向超过 5% 记 `exceeded`，负值保留用于观察噪声。每项按有效配对报告中位数、单侧 95% 中位数上界、经验 P95 和超限次数。上界按二项分布次序统计量计算，假定各对独立，少于五对时无有限上界。单对 `within_limit`、中位数低于门槛或负增幅均不足以证明整套系统通过。S0 仍有阶段信号、起止计量、输入驱动及网关。此对照无法独立估算这些公共操作对无仪器运行的影响。

## 指标解释

| 指标 | 解释 |
| --- | --- |
| `cpu.stat.usage_usec` | 组累计 CPU 时间。比较同一组起止差值，除以同一窗口墙钟时间可得到平均占用的核数 |
| `memory.current` | 整组内存记账，可能包含文件缓存和内核内存。采样最大值依赖采样间隔 |
| `memory.peak` | 本组存在期间的内核高水位。内核未提供时保留缺失，不能用采样峰值冒充 |
| RSS | 每个进程的驻留内存。相加时共享页可能被重复计算 |
| PSS、USS | 从 smaps_rollup 读取的比例分摊内存及私有内存，适合分析多进程内存构成 |
| 观察开销 | A 独立观察组的 CPU、内存与 I/O，包括 PicoClaw WebSocket 输入驱动。准备、上传和 B 的系统监控需另看 |
| 应用层字节 | 模型、工具请求体及响应体的计数。未含传输头、TLS 及重传，不等同实际网卡流量 |

默认每 200 ms 读核心计数，2 秒读取 A 的进程明细和整机。B 默认每 2 秒并在起止补采，允许关闭。短操作可能没有周期点。进程消失、无权读取、接口不可用等缺失要与零值区分。组内存均值用相邻采样间的前值估算。分窗 CPU 按有效覆盖时长分摊。进程未全部覆盖时不计算完整进程树 PSS 或 USS 合计。

## 全部任务与共同成功题

`edge-report --json` 的 `performance` 按 Workload 和 Harness 分组。`all_tasks` 保留包括执行失败在内的有效归档指标，另列计划、已启动、已评分、超时和各状态数量。有效原生分数取 score、reward 或 average_points。成功要求执行完成、原生满分且未使用模拟 Judge。成功率以计划数为分母，尚未评分时为空，另列已评分分母的成功率。超时率以启动数为分母。

`paired_success` 只统计所选全部 Harness 均成功、采集完整且各有唯一归档的同一原生题 ID 和 trial。共同题目见 `common_success`。单 Harness 不做配对。指标报告有效样本数、均值、中位数、总体标准差和最近秩 P90、P95。请求延迟按请求计，其他指标按有记录的任务或阶段计。I/O 按设备分别统计。题间后台工作保留在实际运行窗口，不能据此判断其因果来源。
