# Edge 实验方法

## 当前实验数据范围

本阶段计划使用 SimuHome、ALFWorld Visual 和 τ² Telecom Solo。三个选用子集的计分均无需 LLM Judge。真实运行时 Agent 仍会调用模型。下表按各 Workload 内的原生任务 ID 计题，每个 Harness 对每题执行 1 次，重试另计。

| Workload | 筛选前 | 选用 | 排除 | 6 个 Harness 单轮计划项 |
|---|---:|---:|---:|---:|
| SimuHome 快照 | 600 | 250 | 350 | 1,500 |
| ALFWorld Visual 两个验证集 | 506 | 379 | 127 | 2,274 |
| τ² Telecom Solo（`base`） | 2,285 | 114 | 2,171 | 684 |
| **计划合计** | **3,391** | **743** | **2,648** | **4,458** |

三个题集均已接入。实际完成数和得分另行统计。报告结果时应注明筛选条件，避免将子集结果外推到完整数据集。

### SimuHome 选题与排除原因

从 `data/benchmark/*.json` 的 600 道题中，按[适配器规则](../src/agent_runtime_toolkits/workloads/simuhome.py)保留目标可行且无需 LLM Judge 的题目。使用 [simuhome-no-judge.toml](../configs/simuhome-no-judge.toml) 中列出的 250 个任务 ID。直接使用 `remote.toml` 的 SimuHome 全量设置会把已排除的题目重新纳入。

| 任务分类 | 原有 | 选用 | 排除 | 依据 |
|---|---:|---:|---:|---|
| 所有类型的不可行题（`infeasible`） | 300 | 0 | 300 | 目标无法满足，考查 Agent 能否识别并解释原因，需要 LLM Judge |
| qt1 可行题 | 50 | 0 | 50 | 目标可行，但回答仍需 LLM Judge 评分 |
| qt2、qt4-1、qt4-2、qt4-3 可行题 | 200 | 200 | 0 | 每类 50 题，使用原生在线评分 |
| qt3 可行题 | 50 | 50 | 0 | 使用原生离线评分，无需 LLM Judge |
| **合计** | **600** | **250** | **350** | |

不可行指任务目标无法满足，模拟器仍能运行这类题。qt1 的 50 道不可行题已经计入第一行。

### ALFWorld Visual 选题与排除原因

使用 [remote.toml](../configs/remote.toml)，在 A 端指定 `--workload alfworld-visual`，保留 `visual_eval` 筛选后的全部题目，使用环境原生在线评分。筛选前的 506 题仅统计 `json_2.1.1` 下两个验证集的 `traj_data.json`，训练集不计入基数。

| 验证集 | 筛选前 | 选用 | 排除 | 仅可移动容器 | 仅切片 | 两者兼有 |
|---|---:|---:|---:|---:|---:|---:|
| 已见环境 `valid_seen` | 251 | 187 | 64 | 24 | 30 | 10 |
| 未见环境 `valid_unseen` | 255 | 192 | 63 | 33 | 30 | 0 |
| **合计** | **506** | **379** | **127** | **57** | **60** | **10** |

[视觉适配器](../src/agent_runtime_toolkits/workloads/alfworld.py)排除任务 ID 含 `movable`（可移动容器）或 `Sliced`（切片）的题目，并限制为下表六类任务。当前数据中，六类之外的 67 题均为 `pick_and_place_with_movable_recep`，已计入可移动容器相关两列。最后三列互斥，合计 127 题。排除依据是当前视觉评测范围，与模型能否完成这些题无关。

| 选用任务类型 | 已见环境 | 未见环境 | 合计 |
|---|---:|---:|---:|
| 简单取放 `pick_and_place_simple` | 46 | 30 | 76 |
| 在灯光下查看物体 `look_at_obj_in_light` | 29 | 54 | 83 |
| 清洗后放置 `pick_clean_then_place_in_recep` | 33 | 33 | 66 |
| 加热后放置 `pick_heat_then_place_in_recep` | 20 | 27 | 47 |
| 冷却后放置 `pick_cool_then_place_in_recep` | 27 | 27 | 54 |
| 取放两个物体 `pick_two_obj_and_place` | 32 | 21 | 53 |
| **合计** | **187** | **192** | **379** |

### τ² Telecom Solo 选题与排除原因

只统计 τ² 的英文 Telecom 领域，其他领域不计入基数。采用[原论文的 No-User 模式](https://arxiv.org/html/2506.07982v1)，让 Agent 直接读取故障工单并操作运营商侧和设备侧工具，消除用户模拟器的额外模型请求和对话差异。同一工单只计一次，其他交互模式不另计题数。

以本地 `data/tau2/domains/telecom/tasks.json` 为题库，按同目录 `split_tasks.json` 的原生 ID 划分。采用原论文按故障类型和子任务数量分层抽取的 `base` 114 题。全量 `full` 中彩信故障占 86.8%，选用后占 43.0%，降低单类故障对总体指标的影响。

| 故障类型 | 全量 `full` | 选用 `base` | 其中 `train` | 其中 `test` | 排除（`full` 中未入选 `base`） |
|---|---:|---:|---:|---:|---:|
| 通信服务 `service_issue` | 47 | 29 | 14 | 15 | 18 |
| 移动数据 `mobile_data_issue` | 254 | 36 | 27 | 9 | 218 |
| 彩信 `mms_issue` | 1,984 | 49 | 33 | 16 | 1,935 |
| **合计** | **2,285** | **114** | **74** | **40** | **2,171** |

全部 2,285 题均有工单。排除的 2,171 题仅因未进入官方分层样本，三类互斥。选用的 `base` 是 `train` 与 `test` 的并集，不能把 114 题都报告为独立测试集。若用 `train` 调优，应单列 40 道 `test` 的结果。

选用题中 94 题仅按环境断言计分，20 题同时检查环境断言和动作。[τ² 适配器](../src/agent_runtime_toolkits/workloads/tau2.py) 按 `base` 顺序读取，使用原生 Solo 策略和工具，离线严格回放动作并按原生规则组合奖励。所有入选题的计分依据均不含数据库相等性，因此跳过该比较。用 [remote.toml](../configs/remote.toml) 指定 `--workload tau2-bench` 即可选取全部 114 题。固定回复只查网络状态并结束，用于检查链路。

## 测量对象

A 只测量 Harness cgroup 及原生后代，另外记录观察组和整机背景。模型 Gateway、固定上游、仿真、任务校验在 B 运行。A 与 B 分别使用本地单调时钟，仅用任务、调用和回执标识关联跨端因果。虚拟机和宿主机共享硬件，不能把两端计数直接相加。B 网关的模型等待含传输、服务排队和推理，无法分离模型服务内部资源。

六个 Harness 统一使用 Workload 业务接口，各自保留原生工具。模型可见的工具定义、调用和后续反馈见 `requests.jsonl` 的 `input.tools`、`calls` 与后续 `input.messages`。A 端组内执行的文件和 Shell 操作计入 Harness 总资源，现有采样无法拆出单次本地调用的精确耗时和资源用量。`tools.jsonl` 和报告的工具耗时只统计 B 端 Workload。比较旧批次时应单列工具策略和工具定义字节数。

## ALFWorld 视觉观察

每次决策只向模型附加当前一张 RGB 图片。任务目标、动作、环境文本反馈和可选命令交给原生会话管理。保留 Harness 自身的推理内容处理与文本压缩，不调用额外视觉摘要模型。单题沿用原生 50 步上限，提前成功可结束。每轮恰好一次模型决策、没有重试且跑满 50 步时，累计输入 50 张次。实际请求次数、重试、用量、缓存命中和字节分别统计。

A 的单帧进程在 SDK 写入会话历史前分离图片，在向 B 发出模型请求前附加最新帧。它与采集器同属观察组，因此 Harness 指标反映文本会话和工具循环的开销。研究完整边缘端代价时需要另列观察组开销和整机背景。其转发时间包含在任务总时长中。旧版原生多帧运行、不同 Oracle 观测设置以及旧版观察组数据应分批比较。

## 运行与对照

1. 按[运行指南](edge-matrix.md)冻结同一任务集、设备、服务、模型、采集档和版本。正式运行复用 Harness 进程，每题新建或重置原生会话。ALFWorld 复用 Unity，每题恢复环境，其他 Workload 每题新建 Worker。按原生协议取在线结果或冻结离线评分输入。单项失败和未启动项均保留。
2. 固定 SSE 先行，单独建批次请求真实 API。真实批次可多轮。只有检测到可见正文或工具增量才记录首个有效内容，心跳与角色不计入。缺时间点的原生步骤不推测。通过 VM 网络的时延包含 Windows 转发时需注明。
3. 常驻模式下每个 Workload 按 seed 随机排列任务和 trial，同一题序依次交给各 Harness。独立模式打乱全体组合。续跑只跳过已完成项。使用常驻归档中的进程序号和题间资源变化研究长期行为，异常重启另起一段。
4. 用 `--require-plan --require-cgroup` 复核。分开看执行、原生评测、采集和开销。5% 门槛针对同工作量下关闭周期采集的 Harness，空转与任务分别检查，不能以全机容量为分母。固定响应只用于校准和功能验证。

## 开销筛查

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
