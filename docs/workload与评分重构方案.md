# Workload 原生评分与 Runtime Viewer 重构方案

**状态：待实施。** 第一至十二章说明目标设计，示例数字只用于说明界面。第十三至十七章为实施与验收依据。现有 Edge v6 的操作检查不能证明原生任务成功。

| 接手范围 | 从这里开始 |
|---|---|
| 四库数据盘点、训练排除、`all` 范围与清单摘要 | 第 15.4 节 |
| 原生分数、运行时指标、评测开销的归属和验收 | 第 14.4 节 |
| 实施顺序、现有代码改动点 | 第十三章 T01–T09 |
| 运行和评分文件、补评与恢复 | 第十四章 |
| 四个原生适配器、官方结果对照 | 第十五章 A01–A04、N01–N05 |
| 查看器、扩展性与对比测试 | 第十六章 V01–V08 |
| 回归和交付记录 | 第十七章 |

**全量前的判断**。四个上游都有原生评测实现，当前工具集仍只执行 smoke。原生评分尚未端到端验收。按第 15.4 节的主批规则，每个 Harness 单次完整目标为 3,779 项。AssetOpsBench 仅有 3/232 份场景目录，不能宣称四库全量已就绪。下文示例界面中的数字不参与选题。

# 一、首先明确项目的职责边界

整个实验系统应该分成三个相互独立的部分。

| 模块 | 负责什么 | 指标定义权 |
|---|---|---|
| Harness | Agent 如何推理、调用工具、完成任务 | Harness |
| Workload | 提供任务、环境、工具、原生评分 | Workload |
| Agent Runtime Toolkits | 实验调度、性能采集、行为观测、数据归档、分析展示 | 我们 |

整体架构如下：

```text
                    实验配置与调度
                           │
              ┌────────────┴────────────┐
              ▼                         ▼
       Edge · Harness            Host · Workload
       ┌──────────────┐          ┌──────────────────┐
       │ Pi           │          │ 原生任务集         │
       │ OpenHands    │◄────────►│ 原生环境           │
       │ ZeroClaw     │          │ 原生工具           │
       │ ...          │          │ 原生评测器         │
       └──────┬───────┘          └────────┬─────────┘
              │                           │
              ▼                           ▼
       我们采集的运行数据             Workload 原生成绩
              │                           │
              └────────────┬──────────────┘
                           ▼
                     实验数据归档
                           │
                           ▼
                     Runtime Viewer
```

两类数据通过同一个实验标识建立关联，分别存储、分别统计、分别展示，在研究分析时才进行联合比较。

---

# 二、严格区分两类指标

这是整个设计中最重要的原则。

## 2.1 Workload 原生评测指标

这些指标直接使用 Workload 自己的定义、实现、计算方式和聚合规则。

| Workload | 原生评测内容 | 原生评测入口 |
|---|---|---|
| SimuHome | Episode 评分、任务成功情况等 | `episode_evaluator.py` |
| τ²-Bench | Reward、环境状态、操作行为、交互要求等 | `evaluate_simulation()` |
| ALFWorld | `won`、`goal_condition_success_rate` 等 | 原生环境及评测程序 |
| AssetOpsBench | 场景评分、代码评分、语义评分、LLM Judge 等 | `evaluation/evaluator.py` |

这里有几个明确要求：

- 不自行重新定义任务成功条件。
- 不为每一道题编写评分代码。
- 不强制将所有 Workload 的成绩转换为百分制。
- 不擅自将连续 Reward 转换成通过或失败。
- 保留原生评分的完整输出、评分依据及版本。
- 原生评测器如何处理多次运行，就遵循其原生聚合规则。

例如，ALFWorld 原生代码已经能够返回：

```python
feedback, done, commands, won, goal_condition_success_rate, expert_actions
```

而目前我们的代码只取了：

```python
feedback, _, commands, *_ = env.get_results()
```

也就是已经存在的原生评测信息被丢弃了。

这部分应该直接保留。

## 2.2 我们自己的运行时观测指标

这部分才是 Agent Runtime Toolkits 的核心价值。

| 指标类别 | 具体指标 |
|---|---|
| 时间 | Harness 总运行时间、初始化时间、模型等待时间、工具调用时间 |
| CPU | CPU 时间、平均核心占用、峰值占用 |
| 内存 | 内存峰值、时间加权平均值、RSS、PSS、USS |
| 进程 | 进程数量、线程数量、子进程创建和退出 |
| 磁盘 | 读取量、写入量、I/O 次数 |
| 网络 | 模型通信量、工具通信量、控制通信量 |
| 模型交互 | 请求次数、首 Token 延迟、输入输出 Token |
| Agent 行为 | 工具调用次数、调用顺序、失败次数、重试情况 |
| 实验成本 | 模型费用、单题消耗、完整批次消耗 |
| 采集质量 | 采样间隔、采样丢失、数据完整性、观测开销 |

以上是目标指标范围，部分已经实现，部分需要继续完善。

这里也要注意，部分 Workload 自己就包含耗时、Token、费用等指标。例如 AssetOpsBench 原生实现中就有独立的运行指标统计。

即使字段重名，也需要保留各自的来源。

```text
Workload 原生指标
└── AssetOpsBench
    └── 原生统计的 Token 和费用

Runtime 观测指标
└── Model Gateway
    └── 实际观测的 Token 和费用
```

两者可能因为统计范围、重试、模型调用方式不同而产生差异，这些差异本身也具有研究价值。

## 2.3 实验系统自身的状态

还有第三类信息，需要独立出来管理。

| 字段 | 含义 |
|---|---|
| Execution Status | 实验进程是否正常运行结束 |
| Collection Status | 性能数据是否完整 |
| Archive Status | 实验数据是否成功归档 |
| Evaluation Status | 原生评分程序是否执行成功 |
| Measurement Eligibility | 是否满足正式性能实验的使用条件 |

举个例子：

```text
实验执行           成功
数据采集           完整
数据归档           完成
原生评分           完成
原生任务结果       失败
```

这条实验依然是一条很有价值的研究数据。

Agent 使用了大量 CPU、内存和 Token，最终却没有完成任务，本身就是需要分析的现象。

因此，**不能继续使用一个笼统的 `ok` 或者 `functional_pass` 表示所有事情。**

---

# 三、Workload 如何接入，才能保证扩展性？

## 3.1 每个 Workload 只实现一个适配器

建议将目前集中在 `worker.py` 中的逻辑拆分为独立适配器。

```text
src/agent_runtime_toolkits/
├── workloads/
│   ├── base.py
│   ├── registry.py
│   ├── simuhome/
│   │   └── adapter.py
│   ├── tau2_bench/
│   │   └── adapter.py
│   ├── alfworld/
│   │   └── adapter.py
│   └── assetopsbench/
│       └── adapter.py
│
├── edge/
├── collectors/
├── remote/
└── archive/
```

适配器负责将不同 Workload 自己的接口接入统一的实验流程。

每个适配器需要提供的能力大致如下。

```python
class WorkloadAdapter:

    def list_tasks(self, filters):
        ...

    def create_session(self, task_id, seed):
        ...

    def get_task_description(self):
        ...

    def get_tools(self):
        ...

    def step(self, action):
        ...

    def is_done(self):
        ...

    def finalize(self):
        ...

    def evaluate(self, artifacts):
        ...

    def close(self):
        ...
```

这只是接口设计示意，实际实现还需要允许对话式、交互式和批量评测等不同模式。

其中 `evaluate()` 负责调用原生评测器和保存结果。仅支持实时评分的环境通过 `finalize()` 保存原生成绩，不要求事后重跑。

比如 τ²-Bench 已经提供的：

```python
evaluate_simulation(...)
```

AssetOpsBench 已经提供的：

```python
Evaluator.evaluate(...)
```

我们负责准备它们需要的输入，并保留输出。

## 3.2 不允许针对每道题开发

以当前 SimuHome 快照的 600 道题为例。

理想情况下，我们只需要实现一个 SimuHome Adapter。

```text
SimuHome Adapter
    │
    ├── Task 1
    ├── Task 2
    ├── Task 3
    ├── ...
    └── Task 600
```

所有任务均由原生任务集动态加载。

新增任务、修改任务内容、改变任务选择范围，在原生接口不变的情况下均不需要修改框架代码。

目前配置中的：

```toml
tasks = "all"
```

未来应该表示当前选定的原生数据集或任务分组中的全部任务。

需要处理好兼容性。现有的 `all` 仅对应三个操作样例，不能升级后直接变成数千道付费任务。

建议明确区分运行模式，例如：

```toml
[experiment]
mode = "benchmark"

[workloads.simuhome]
task_set = "snapshot"
tasks = "all"
evaluation = "native"

[workloads.tau2-bench]
task_set = "text_nontrain"
tasks = "all"
evaluation = "native"

[workloads.alfworld-visual]
task_set = "visual_eval"
tasks = "all"
evaluation = "native"

[workloads.assetopsbench]
task_set = "suite_all"
tasks = "all"
evaluation = "native"
```

以上仅展示拟新增的选择字段，保留原服务地址等配置。该示例预览应报告 AssetOpsBench 缺 229 项。仅验证公开场景时显式改为 `suite_open`。各清单的边界与验收数见第 15.4 节。

原来的三道操作样例可以保留在 `smoke` 模式下，专门用于快速检查部署和采集链路。

## 3.3 Harness 与 Workload 必须解耦

假设未来有：

- 10 个 Harness
- 20 个 Workload
- 每个 Workload 1000 道题

在接口能力兼容的情况下，应该只需要维护：

```text
10 个 Harness Adapter
20 个 Workload Adapter
```

无需针对每个组合分别实现接入逻辑。

对于某些能力无法匹配的组合，例如要求视觉输入的任务遇到仅支持文本的 Harness，应明确标记为不支持，不能悄悄将原生视觉任务降级成文本任务。

---

# 四、原生评分应该什么时候执行？

四个 Workload 的评分方式并不完全相同，不能统一要求全部在归档之后运行。

我查阅实际源码后，建议支持三种评测时机。

| 评分方式 | 执行时间 | 适用场景 |
|---|---|---|
| 环境实时评测 | 任务交互过程中或结束时 | ALFWorld |
| 单题离线评测 | 单题执行结束并保存必要证据后 | 经原生输入重放验证的 SimuHome、τ²-Bench 分支 |
| 批量离线评测 | 一批实验完成后 | AssetOpsBench、原生批次统计等 |

具体采用哪种方式，由原生评测协议决定。

## 4.1 环境实时评测

例如 ALFWorld：

```text
Agent 执行动作
      ↓
原生环境状态发生变化
      ↓
环境返回 won、目标条件完成率
      ↓
保存原生指标
      ↓
关闭环境
```

这种情况下，必须在环境销毁之前获取结果。

现有框架需要特别调整这一点。当前宿主机 `run.close()` 会关闭 Workload 会话，之后才执行 `seal()` 归档。

如果原生评分依赖仍然存活的环境，就必须在会话关闭之前完成必要的 `finalize()` 或原生评测。

## 4.2 单题离线评测

例如原生评测器需要：

- 任务定义
- 用户交互记录
- Agent 操作轨迹
- 最终回答
- 环境最终状态
- 初始状态或随机种子

应该按原生要求保存这些输入，之后调用原生评测器。

```text
任务执行结束
      ↓
冻结原生评测输入
      ↓
归档运行数据
      ↓
调用 Workload 原生评测器
      ↓
独立保存评分结果
```

需要注意，当前的资源采样、工具记录和模型请求日志未必足以还原原生评测输入。

例如 τ²-Bench 需要符合其协议的 `SimulationRun` 和 `Task`，不能只用我们现有的工具调用列表替代。

## 4.3 批量离线评测

对于需要额外调用 Judge 模型或执行较重计算的评测器，建议默认放在整个实验批次结束后执行。

这样能够避免评分程序与下一道实验争抢宿主机资源。

```text
执行 Task 1 → 运行归档
执行 Task 2 → 运行归档
执行 Task 3 → 运行归档
...
全部实验结束
      ↓
批量调用原生评测器
      ↓
生成独立评分归档
```

### 特别注意评分带来的额外消耗

Judge 模型的 Token、费用和延迟需要独立记录。

| 消耗 | 归属 |
|---|---|
| Agent 调用模型的 Token | Harness 实验消耗 |
| Agent 调用工具产生的时间 | 任务执行消耗 |
| 原生评测器调用 Judge 的 Token | 评测消耗 |
| 评测器运行 CPU、内存 | 评测开销 |
| 上传和归档产生的消耗 | 实验框架管理开销 |

不能把 Agent 的推理费用和 Judge 的评测费用合并为 Agent 的运行成本。

---

# 五、归档机制设计

建议保留目前的运行归档机制，在其基础上增加独立评分归档。

**运行数据和评分结果分开保存。**

这点尤其重要，因为后续可能需要重新评分、更换评测器版本或者更换 Judge 模型，而不希望重新执行整套实验。

## 5.1 推荐目录结构

```text
runs/
└── experiment-001/
    ├── plan.json
    ├── batch.jsonl
    │
    ├── 001-pi-simuhome-1/
    │   └── <run_id>/
    │       ├── result.json
    │       ├── manifest.json
    │       ├── environment.json
    │       ├── config.resolved.json
    │       │
    │       ├── instances/
    │       │   └── pi/
    │       │       ├── resources/
    │       │       └── trace/
    │       │
    │       ├── requests.jsonl
    │       ├── tools.jsonl
    │       ├── observer/
    │       ├── remote/
    │       │
    │       └── workload/
    │           ├── task.json
    │           ├── episode.json
    │           ├── evaluation-input.json
    │           └── native/
    │
    └── ...

scores/
└── experiment-001/
    ├── <run_id>/
    │   ├── <evaluation_id_1>/
    │   │   ├── source.json
    │   │   ├── report.json
    │   │   ├── manifest.json
    │   │   └── native/
    │   │
    │   └── <evaluation_id_2>/
    │       └── ...
    │
    └── _aggregate/
        └── <evaluation_batch_id>/
```

其中 `workload/` 内的文件由适配器按需提供，允许不同 Workload 保留原生格式，不要求每个 Workload 都生成完全相同的文件。

这么设计还有一个现实好处。目前项目已有的 Runtime Viewer 已经支持 `runs/` 与 `scores/` 分开保存的结构，可以继续复用。

## 5.2 为什么要允许多次评分？

假设一次 Agent 实验已经完成，消耗了大量时间和模型费用。

之后可能需要：

- 修复原生评分程序的问题。
- 更新 Workload 评测器版本。
- 更换 Judge 模型。
- 使用另一种官方支持的评测配置。
- 补跑之前失败的评分。
- 验证评分的稳定性。

只要原生协议允许，而且必要证据保存完整，就应该能够只重新评分。

```text
同一次实验 run_id
    │
    ├── 评分 A · 原生评测器 v1
    ├── 评分 B · 原生评测器 v2
    └── 评分 C · 不同 Judge 模型
```

每次评分生成新的 `evaluation_id`，原始运行数据保持不变。

对于必须依赖实时环境且无法重放的任务，则明确标记不支持离线重评。

## 5.3 原生评分文件怎么设计？

我不建议给四个 Workload 强行设计固定的业务评分字段。

可以统一外层结构，内部保留原生指标。

以 ALFWorld 为例，以下为建议的数据契约。

```json
{
  "schema_version": 1,
  "run_id": "run-001",
  "evaluation_id": "eval-001",
  "workload": "alfworld-visual",
  "task_id": "native-task-id",
  "status": "completed",
  "evaluator": {
    "type": "native",
    "version": "git-commit",
    "mode": "online"
  },
  "native_metrics": {
    "won": true,
    "goal_condition_success_rate": 1.0
  },
  "native_artifacts": [
    "native/result.json"
  ]
}
```

如果换成 τ²-Bench，`native_metrics` 内就保存其官方的 Reward 及相关分项结果。

统一的是实验关联、评测状态、版本信息和存储方式。

评分指标的具体内容由各自的 Workload 决定。

另外，评分结果应关联原始归档的内容摘要，防止文件移动、重名或原始数据变化导致评分与实验错误配对。

---

# 六、查看器整体设计

我检查了项目原有的 `runtime-viewer/`，它已经具备不少功能：

- 本地离线 HTML。
- 文件夹拖入。
- 多次运行查看。
- 时间轴。
- 资源监控。
- Agent 行为。
- 采集诊断。
- 独立评分。
- 原始文件查看。

建议**直接在原来的 Runtime Viewer 上扩展**，不需要再开发一套独立的评分查看器。

但原查看器的评分模型明显偏向测试用例通过数、失败数，需要改造成支持任意 Workload 原生指标的通用查看器。同时补齐 Edge v6 数据契约的识别和兼容验证。

## 6.1 查看器导航结构

```text
Runtime Viewer
│
├── 实验总览
├── 实验列表
├── 对比分析
├── Workload 评测
├── 运行详情
│   ├── 运行概览
│   ├── 原生评分
│   ├── 执行时间轴
│   ├── 资源监控
│   ├── Agent 行为
│   ├── 模型请求
│   ├── 工具调用
│   ├── 采集诊断
│   └── 原始文件
│
└── 数据导出
```

主要使用场景分成三个层次：

1. 看整批实验的情况。
2. 比较不同 Harness 的差异。
3. 深入到某一道题，分析为什么会有这些差异。

---

# 七、查看器页面一：实验总览

用户直接拖入一个实验目录，首先看到整个批次的情况。

以下数据均为界面示意。

```text
实验批次  experiment-001
模型      DeepSeek
设备      Linux Edge A
时间      2026-12-21

┌──────────┬──────────┬──────────┬──────────┐
│ 计划实验  │ 执行完成  │ 采集完整  │ 评分完成  │
│   720    │   718    │   710    │   695    │
└──────────┴──────────┴──────────┴──────────┘

Harness     [全部 ▼]   Workload  [全部 ▼]
模型         [全部 ▼]   设备       [全部 ▼]
评分版本     [选择 ▼]   采集状态   [全部 ▼]
```

下面分开显示两块数据。

### A. Workload 原生评测结果

| Workload | Harness | 已评分 | 原生主要指标 |
|---|---|---:|---|
| ALFWorld | Pi | 30/30 | Success Rate 80% |
| ALFWorld | OpenHands | 30/30 | Success Rate 83% |
| τ²-Bench | Pi | 28/30 | Mean Reward 0.72 |
| τ²-Bench | OpenHands | 30/30 | Mean Reward 0.76 |

不同 Workload 按各自的原生指标分组展示。

### B. Runtime 性能观测结果

| Harness | 平均耗时 | CPU 时间 | 内存峰值中位数 | 平均 Token |
|---|---:|---:|---:|---:|
| Pi | 12.3 s | 1.2 s | 180 MB | 3200 |
| OpenHands | 15.8 s | 3.6 s | 450 MB | 4100 |

支持选择统计范围、均值、中位数、P95 等。

总览页不生成一个混合所有 Workload 和资源指标的综合分数。

---

# 八、查看器页面二：对比分析

**这将是未来研究中最核心的页面。**

例如你想回答：

> 在相同任务、相同模型的条件下，Pi 与 OpenHands 的性能有什么差异？

用户选择：

```text
Workload     ALFWorld
Harness      Pi、OpenHands、ZeroClaw
Model        DeepSeek
Task         全部共同任务
Device       Edge A
Dataset      valid_seen
评测版本      相同版本
```

## 8.1 原生任务能力对比

- 成功率柱状图。
- Reward 分布图。
- 目标完成率分布图。
- 各任务成功与失败热力图。
- 按任务类别的原生指标比较。

具体展示哪些图由 Workload 原生指标决定。

## 8.2 性能资源对比

- CPU 时间箱线图。
- 内存峰值箱线图。
- 执行时间分布图。
- I/O 读写量对比。
- Token 消耗对比。
- 工具调用次数对比。
- 模型等待时间对比。

## 8.3 能力与资源之间的关联分析

这部分才将两类指标放在同一张图上进行研究。

例如：

```text
任务成功率
  ↑
90│                     ● OpenHands
  │
80│       ● Pi
  │
70│  ● ZeroClaw
  │
60│
  └──────────────────────────────→
                 内存峰值
```

支持用户选择：

| 图表属性 | 可选内容 |
|---|---|
| X 轴 | CPU、内存、耗时、Token、费用 |
| Y 轴 | 当前 Workload 的原生指标 |
| 颜色 | Harness |
| 分组 | 任务类型、模型、设备 |
| 点大小 | 样本数量、调用次数等 |

这里可以帮助研究以下问题：

- 更多的 Token 是否带来了更好的任务成绩？
- 内存占用更大的 Harness 是否具有更高成功率？
- 某个 Harness 的低延迟是否来自提前失败？
- 相同成功率下哪个 Harness 的运行成本最低？
- 不同任务类型对资源消耗的影响有多大？

### 对比时必须考虑公平性

默认建议使用共同任务集进行比较。

比如：

```text
Pi           完成任务 1、2、3、4、5
OpenHands    完成任务 2、3、4、5、6

共同任务     2、3、4、5
```

除了共同任务结果，还应明确展示计划任务覆盖率、未执行任务和执行失败情况，避免只选成功样本造成偏差。

比较条件还需要考虑：

- Workload 版本、数据集和任务 ID。
- 随机种子及重复实验次数。
- 模型版本和推理参数。
- Edge 设备配置。
- 时间限制、步数限制。
- 原生评分器版本。
- 采集器配置。

不满足相同条件的记录，可以让用户主动选择比较，但要明确提示差异。

---

# 九、查看器页面三：单题运行详情

点击某一条实验记录之后，进入完整的单题分析页面。

## 9.1 基础信息

```text
Harness       Pi
Workload      ALFWorld
Task ID       pick_and_place_xxx
Model         DeepSeek
Run ID        xxxxx
Seed          42

执行状态       已完成
采集状态       完整
归档状态       正常
评测状态       已完成
```

## 9.2 原生评分

独立显示当前 Workload 的原生评测结果。

```text
ALFWorld · Native Evaluation

Task Success                 ✓
Goal Condition Success       100%
Evaluator Version            xxxxx

[查看任务描述]
[查看原生评分依据]
[查看评分器输出]
[切换历史评分版本]
```

如果是 τ²-Bench，页面根据实际原生评分内容自动展示分项 Reward。

如果是使用 LLM Judge 的评测器，则可以展示原生输出中的评分理由、Judge 模型、评测配置及其他可公开证据。

## 9.3 资源与行为联动时间轴

这是目前已有查看器值得重点保留和加强的能力。

```text
时间        0s       2s       4s       6s       8s
            │        │        │        │        │

Harness     ████████████████████████████████████

Model       ░░████████░░░░░░░██████████░░░░░░░

Tool        ░░░░░░░░░░███░░░░░░░░░░░░░░░██░░░

CPU         ▁▃█▆▂▁▁▁▂▄▇█▅▂▁▁▁▁▂▄▇▃▁

Memory      ▁▂▃▄▄▄▄▅▆▆▆▆▆▇▇▇▇▆▆▆▆▅▅
```

点击某次 CPU 峰值，可以查看当时：

- 哪个进程正在运行。
- 正在进行第几轮推理。
- 是否发生了工具调用。
- 是否创建了新的子进程。
- 当时的内存、I/O、线程数量。
- 对应的模型请求与工具反馈。

Edge 和宿主机的时间轴需要保留时钟对齐信息及误差范围，避免将不同机器的时间戳直接当成完全同步的数据。

## 9.4 Agent 执行轨迹

例如：

```text
Step 1  接收任务描述
Step 2  模型请求
Step 3  调用环境工具
Step 4  获取环境反馈
Step 5  模型请求
Step 6  执行下一次动作
Step 7  提交最终结果
```

点击每一步可以看到对应的已有记录，包括模型输入输出、工具参数、环境反馈和资源变化。

如果原生环境提供逐步 Reward，也可以在对应步骤展示。

这一部分非常适合分析为什么某个 Harness 完成了任务，而另一个 Harness 没有完成。

---

# 十、查看器如何支持未来新增的 Workload？

这是查看器扩展性的关键。

建议采用**指标描述文件 + 通用展示组件**的方式。

每个 Workload 的适配器可以提供一份描述文件。例如：

```json
{
  "workload": "alfworld-visual",
  "metrics": [
    {
      "key": "won",
      "name": "Task Success",
      "type": "boolean",
      "direction": "higher"
    },
    {
      "key": "goal_condition_success_rate",
      "name": "Goal Condition Success Rate",
      "type": "number",
      "unit": "ratio",
      "direction": "higher"
    }
  ]
}
```

这份描述只决定如何展示原生指标，不负责重新计算评分。

查看器根据数据类型自动选择展示方式。

| 数据类型 | 默认展示方式 |
|---|---|
| Boolean | 成功失败标签、比例图 |
| Number | 数值卡片、分布图 |
| Ratio | 百分比、分布图 |
| Category | 分类统计 |
| Text | 评分理由、文本详情 |
| Array | 明细列表 |
| Object | 结构化详情、原始 JSON |
| Time Series | 时间序列图 |

涉及复杂的原生聚合指标时，直接读取原生评测器生成的批次报告。查看器不能自行套用普通平均值替代官方计算方式。

如果未来新增一个 Workload，例如 Terminal-Bench：

1. 实现 Workload Adapter。
2. 对接其原生任务和评测器。
3. 保存原生评分结果。
4. 补充指标展示描述。

查看器应该自动识别并展示这些指标。

如果没有提供描述文件，至少仍然可以通过通用 JSON 查看器查看原生结果。

对于特殊可视化需求，可以另外增加经过审核的展示组件，但不允许实验归档直接携带并执行任意 JavaScript。

---

# 十一、命令行设计

建议保留现有的三个主要命令，增加独立的评分命令，避免混淆实验执行和离线评分的职责。

下列示例假定已新增显式启用 benchmark 的 `configs/benchmark.toml`，服务端归档根目录为 `runs/`。当前 smoke 配置不产生原生任务评分，新增命令与配置均待实施。

| 命令 | 职责 |
|---|---|
| `art serve` | 模型网关、Workload 环境、运行归档 |
| `art edge` | 实验执行、性能采集 |
| `art edge-report` | 运行结果、数据完整性检查 |
| `art evaluate` | 调用原生评测器、补评、重新评分 |

例如：

```bash
# 执行实验
.venv/bin/art edge \
  --config configs/benchmark.toml \
  --harness pi \
  --workload simuhome \
  --output experiment-001
```

```bash
# 在宿主机执行原生离线评分
.venv/bin/art evaluate \
  runs/experiment-001
```

```bash
# 仅补充缺失的评分
.venv/bin/art evaluate \
  runs/experiment-001 \
  --missing-only
```

```bash
# 检查实验归档及评分覆盖情况
.venv/bin/art edge-report \
  runs/experiment-001 \
  --details
```

对于原生要求实时评测的 Workload，评分仍然在运行时自动完成。

未来也可以允许配置批次完成后自动评分。涉及额外付费 Judge 的评测需要单独明确授权和记录费用。

---

# 十二、建议的实施顺序

| 阶段 | 实现内容 | 验收标准 |
|---|---|---|
| 第一阶段 | 数据契约重构 | 原生评分、运行指标、系统状态独立存储 |
| 第二阶段 | Workload Adapter 接口 | 新增题目无须修改框架代码 |
| 第三阶段 | 接入一个完整 Workload | 能执行真实原生任务，评测结果与原生程序一致 |
| 第四阶段 | 独立评分与归档 | 支持补评、历史评分、评分版本追踪 |
| 第五阶段 | 扩展现有 Runtime Viewer | 支持 v6 归档、原生指标、动态展示 |
| 第六阶段 | 接入其余 Workload | 四个 Workload 均具备可验证的原生评测流程 |
| 第七阶段 | 对比分析与性能验收 | 支持公平比较、采集开销验证和数据导出 |

建议第三阶段先选择 ALFWorld。它的环境本身已经能返回明确的任务完成状态和目标完成率，比较适合验证从原生任务加载、Agent 多轮交互、任务完成到评分归档的完整流程。

最终验收时必须拿相同的任务和执行轨迹，使用原生评测程序进行对照，确认接入框架没有改变原始任务语义和评分结果。

---

**最后，我认为整个项目应该坚持以下五项设计原则：**

1. **任务属于 Workload。** 框架动态加载原生任务，不逐题开发。
2. **评分属于 Workload。** 框架调用、保存、展示原生评测结果。
3. **性能观测属于我们。** 独立采集 Harness 的运行时数据。
4. **运行归档与评分归档独立。** 支持评分版本管理和有条件的离线重评。
5. **查看器面向通用数据契约。** 新增 Workload 和指标时，尽可能不修改查看器核心代码。

最终，整个 Agent Runtime Toolkits 应该成为一套可以接入不同 Harness、不同 Benchmark、不同模型和不同硬件设备的通用实验观测与分析平台。

---

# 十三、交给实施 Agent 的任务清单

**实施起点**。先交付一条能复核的完整流程。用一个确实支持视觉输入的 Harness 执行 ALFWorld 原生任务，保存运行证据和独立原生成绩，离线打开查看器，能从图表追溯到原始记录。随后接入另外三个 Workload。下列任务均待实施，不能用已跑通的 72 个 smoke 样例替代验收。

## 13.1 任务依赖与交付

| 编号 | 前置 | 实现任务与必须交付的成果 | 完成判据 |
|---|---|---|---|
| T01 | 无 | 按第 15.4 节核对题目 ID 摘要与缺项，固定代码、依赖、数据集版本。保留脱敏的旧版运行、评分及 v6 smoke 样本，记录改动前 CLI 与查看器结果 | 同一组样本可离线重放，列出实际支持版本和已知缺口 |
| T02 | T01 | 更新 `docs/data-contract.md`，提交运行、评分、指标描述、原生汇总的版本化 schema、正反例和读写校验器 | 第十四章的引用、状态、缺失值、损坏与兼容测试通过。此时可并行开发查看器 |
| T03 | T02 | 打通原生任务枚举、计划冻结、能力协商、多轮交互和环境关闭。交付一个不联网的测试适配器 | 见 13.2，新增题目只加原生数据，两个 Harness 使用同一套工具定义 |
| T04 | T02 | 实现独立评分存储、索引重建、`art evaluate`、`edge-report` 只读关联及失败恢复 | 见 14.3 和 15.3，重复补评不重复执行，原运行文件不变 |
| T05 | T03、T04 | ALFWorld 首条真实流程，接入环境结果及原生汇总，交付一个成功和一个未完成的原生对照 | A01、N01–N05 适用项通过，附轨迹、原生输出和差异报告 |
| T06 | T02 | 现有 Runtime Viewer 接入新版运行和评分，支持独立导入、关联、版本选择、通用指标组件和打包 | V01–V05 通过，用 T05 产物复核一次。T05 与 T06 联合验收后再推广 |
| T07a/b/c | T05 | 分别接入 SimuHome、τ²-Bench、AssetOpsBench。每个适配器独立交付、独立列明支持范围 | 分别通过 A02、A03、A04 和 N 系列。只完成某个域时只声明该域 |
| T08 | T06、至少两个真实适配器 | 实现同题对比、原生汇总、筛选后的统计、原始证据定位及导出 | V06–V08 通过，界面与导出可逐行复算 |
| T09 | T07a/b/c、T08 | 运行回归矩阵，更新 README、两端部署、配置、数据契约、查看器使用与进度文档 | 提交第十七章验收记录，分别列出通过、失败、阻塞、未测 |

每项独立交付可运行代码、自动化测试、样本及复核命令。不要把所有验证推迟到 T09。跨任务共用 T02 的样本与契约，修改契约时同步更新生产端、报告端、查看器、打包器和兼容测试。

## 13.2 从当前代码切入

以下路径相对 `src/agent_runtime_toolkits/`。实施时先比对当前分支，保留已有用户改动。

1. **计划**。检查 `edge/runner.py` 和 `remote/plan.py` 中题号 1–3 的限制、静态 Workload 选项和 `remote/scenes.py:freeze()` 的固定取样。沿用旧配置的 smoke 默认值。新增显式 `experiment.mode = "benchmark"`，与模型的 `fixed_sse/live` 分开。原生目录由 B 枚举，A 只传选择条件。原生任务 ID 用字符串，保留大小写和前导零，不能把商品 ID、CSV 行号、数组下标当作原生题号。
2. **计划冻结**。B 保存数据集、split、版本或摘要、原生 task_id、seed、trial、Harness、模型与运行限制。计划内序号只用于显示。任务 ID 与安全的目录名分开，防止斜杠、中文、长 ID 和同名冲突。`remote/evidence.py:check_run()` 现有三位序号正则和固定 `layout_version == 6` 必须按版本分支处理。测试第 999、1000、1001 项及重复试验，旧版仍按旧规则读取。
3. **计划预览**。`--plan-only` 展示候选、可执行、不支持及原因，按 Workload 列出任务数、重复次数和最终组合数。不得启动 Harness、模型或 Judge。保存计划摘要，执行与续跑时核对冻结清单。题库变化不得悄悄改变已建批次。
4. **原生交互**。检查 `remote/server.py` 的固定提示、单 action 校验、`tools/list`，以及 `remote/scenes.py`、`edge/worker.py` 和各 Harness 工具桥接。固定动作保留在 smoke。benchmark 下发任务说明和可用接口，由 Agent 选动作，支持参数、动态可用动作、环境反馈、用户模拟器和终止信号。保留原生禁止动作处理及会话隔离。评分答案、隐藏状态、专家动作、Judge 提示不得泄露给 Agent。
5. **能力协商**。每个适配器声明提供和要求的能力，包括文本、图像、结构化工具、用户交互、在线终态、可否重评、批量汇总。取 Harness、模型、网关与环境共同支持的能力。无法传图时返回 `unsupported` 并注明缺失环节。不能把视觉任务静默改为文本，也不能把原生一次失败的工具调用直接判为整题失败。
6. **关闭时序**。将 `Run.close()` 中会话结果读取和删除分开。环境结束时先冻结原生终态、逐步证据及必要的实时评分，再释放 worker 和临时目录。Edge 上传可晚于终态。按 run_id 合流后调用 `seal()`。超时、断连、取消也要释放环境并保存可用证据，区分原生任务超时和基础设施中断。
7. **判定与报告**。`remote/evidence.py` 的 `assess/seal/check_run/report/metrics` 分开处理。仅 smoke 沿用固定请求次数、指定动作与反馈链检查。benchmark 的执行状态来自进程及协议，采集状态来自观测证据，任务结果只读原生报告。测试合法无工具回答、先错后改、正常退出但任务失败、评分完成但资源样本缺失。

**扩展验收**。用两个不同任务集和同一个适配器执行预览。新增一题后只改变数据和计划，Python、JS 均不变。再注册一个测试 Workload，允许增加适配器包、注册信息、服务端口和配置，禁止在通用调度、Harness、评分核心或查看器中增加按名称分支。新适配器使用其自己的依赖环境，Edge 不安装 Workload 或评分依赖。

# 十四、运行归档和评分契约

## 14.1 谁写入，谁读取

| 文件 | 生产者及写入时机 | 消费者及约束 |
|---|---|---|
| `plan.json`、`batch.jsonl` | B 冻结计划、追加运行索引 | 一次运行一条身份记录，重试保留独立 run_id，不因多次评分增加运行数 |
| 运行目录的 `result.json`、`manifest.json` | B 合并 Edge 与环境证据后封存 | 保留旧归档可读。新布局显式升版。离线评分不得回写运行文件或旧版 `benchmark_scored` |
| `workload/evaluation-input.json`、`workload/native/` | 适配器在会话销毁前保存输入索引、轨迹、终态和在线原始结果 | 记录可重评能力、必需文件及摘要。若原生输入含敏感数据，分离受限原件与可分享视图，缺原件时给出具体限制 |
| 评分目录的 `source.json` | 评分服务核验输入后写入 | 含 batch_id、run_id、case_id、运行 manifest 的 SHA-256、评测输入摘要。保留逻辑 reference 以便旧版兼容 |
| `report.json`、`native/` | B 在原生调用结束后保存结构化报告及原生文件 | 记录 schema_version、evaluation_id、status、评测方式、评测器版本、配置摘要、时间、native_metrics、错误与证据位置 |
| `metrics.schema.json`、评分 `manifest.json` | 评分服务随结果封存描述及文件摘要 | 离线解析不依赖当前安装的适配器。描述缺失可退回原始数据 |
| `_aggregate/<id>/` | 官方汇总入口运行后独立保存 | 保存有序的输入 run_id、evaluation_id、试验集合、官方参数、覆盖率和原始报告。批次指标不得复制成每题成绩 |

批次标签用于显示，不能单独作为身份。批次 ID 固定，目录搬迁不改变关联。旧 v6 的 `reference` 是 `case/run_id`，旧查看器常按 `experiment/run_id` 配对，两者不可互换。新版优先按批次 ID、run_id、来源摘要共同核对。仅导入评分时显示“未加载运行”，加载冲突来源时显示“来源不匹配”，禁止自动合并。旧数据只有路径且存在歧义时保留为未配对。

## 14.2 状态与可复现性

- 运行、采集、归档、评测、正式测量资格分列。评测状态约定为 `not_applicable / pending / running / completed / failed / unsupported / blocked`。无评分文件仅表示本次导入未发现报告。已知计划中需要执行、尚未执行才是 pending。
- `completed` 表示评测器正常生成可解释的原生输出。原生 false、0、部分分及合法负值按其契约保留。评测器异常、依赖缺失、Judge 拒绝或原生基础设施错误单列，不给默认零分。原生协议定义的特殊值同时保存值与含义。
- 每个评分锁定适配器版本、上游提交、数据摘要、原生入口、评测参数、Judge 模型及配置、随机种子和输入摘要。记录来源文件与字段位置。禁止记录密钥值。评分开销和原生 ops 独立存储，不能累加到 Harness 指标。
- 每次运行可有多个评分。先按评测器、版本、配置和输入确定可比组，组内默认选择最近完成的有效报告，时间相同按 evaluation_id 稳定排序。最近一次失败仍可见。跨组要求明确选择，不按文件修改时间或最高分挑选。导出固定当前所选 ID。

## 14.3 命令与故障恢复

第十一章为目标接口。建议补充 `art evaluate <batch> --plan-only`、`--missing-only`、`--retry-failed`、`--reevaluate` 和 `--scores-root`。补缺、重试、重评三种执行策略互斥。沿用已完成结果，重评必须创建新 ID。预览显示需在线 Judge 的数量及未知成本，付费评测需独立显式授权，不能继承 Agent 的 `--live`。

1. 读取运行 manifest，校验所有必要文件与来源。先判断 online-only、可离线重放或仅能读取已保存的在线结果。缺状态时明确报告缺哪份文件，禁止根据日志推测分数。
2. 以运行 ID、输入摘要、评测器版本和配置摘要控制并发。任务开始前登记尝试 ID，处理中间文件不作为正式报告。写完并校验后在同一文件系统原子发布，索引可从已发布文件重建。
3. 对同一命令连续执行两次 `--missing-only`，第二次新增调用数为 0。两个进程同时补同一条时只允许一个执行。模拟 Judge 已受理、本地未收到结果时标记待核对，不自动再次付费。中断恢复不覆盖旧档。
4. `edge-report` 仅读取归档与显式选择的评分集。分别输出计划数、启动数、归档有效数、评测完成数、错误数、不支持数、未评数和可比数。默认复核和查看器打开均不得发起评分。补评前后逐文件核对运行目录摘要相同。

## 14.4 评分、性能和系统状态如何分开验收

在第 14.1 节的归档上按来源分栏。下表为实现契约，路径相对于各自的运行或评分目录。查看器、API 和导出沿用同一分组，不把来源不同的同名列展平覆盖。

| 分组 | 唯一依据 | 可回答的问题 |
|---|---|---|
| 原生评分 | `scores/…/<evaluation_id>/report.json` 的 `native_metrics`、`native/` 原件及独立 `_aggregate/` | 任务完成程度、上游定义的奖励和分项。保留原生单位、原始分母和上下游版本 |
| Harness 性能 | `runs/…/<run_id>/instances/<harness>/resources/`、`trace/`、网关请求与工具时间线 | 被测进程的 CPU、内存、I/O、执行耗时、实际请求及用量。原生报告中的耗时、成本、步数另列 |
| 环境与评测开销 | 按角色标记的请求、宿主机服务指标、每次评分的开销记录 | 用户模拟器、环境服务、在线或离线 Judge、评测器、上传各消耗多少。无法拆分的共享开销标为未归属 |
| 状态与覆盖 | 计划、运行 manifest、采集检查、评分状态和排除清单 | 计划有多少、缺哪些、运行了多少、多少获得有效评分、多少具备性能比较资格 |

**连接和计量**。用 batch_id、run_id 和运行 manifest 摘要核验来源，再选 evaluation_id。按 case_id、协议、语言、seed、trial 做同题比较。原生评分只能来自上游返回。项目派生的分位数、资源曲线、覆盖率、每成功任务成本等标为项目统计，并附公式、样本和缺失策略。不能把观测指标放入原生分数，不能从工具次数反推得分。

- 每个模型请求记录角色、请求 ID、尝试序号、起止时间和用量来源。用户模拟器和 Judge 即使与 Agent 共用网关也分别统计。网关记录与上游报告重复描述同一笔费用时保留两列，不相加。用量缺失显示未知。
- 单独记录 Harness 启停、环境交互、在线评分、离线评分、上传的时间窗口。在线评分阻塞 Agent 时保留其实际经历的墙钟等待，注明重叠。并行区间不重复相加，不从总耗时中猜减。离线重评只增加评分开销。
- 计划覆盖率与上游成绩分母分别显示。例：3 份有效报告对应 232 个计划 ID 时，覆盖为 3/232。分数只按上游允许的集合与规则计算。若协议要求齐套，显示“未满足汇总条件”。采集不完整不删除有效原生分数，评分失败也不抹去性能证据。

| 回归输入 | 预期结果 |
|---|---|
| Agent 正常退出，采集完整，原生 reward 为 0 | 运行正常、采集完整、评分 completed、保留 0 |
| 原生 won 为 true，CPU 样本缺失 | 保留原生结果，性能栏标出缺失和受影响的统计 |
| Judge 未授权或缺原生输入 | 评分 blocked，列出原因，分数为空，保留运行证据 |
| 同一运行补评或重评两次 | 逐次列出评测 ID 与开销。运行数和 Harness 资源总量不因连接多份报告翻倍 |
| v6 只有固定动作通过 | 仅显示 smoke 检查状态，原生评分 not_applicable，不参与正式能力比较 |

# 十五、原生评分接入与对照实验

## 15.1 每个适配器交付一份评测说明

在对应适配器旁记录上游仓库版本、原生任务目录、入口函数、官方调用命令、输入实例、终止条件、原生输出、指标单位与聚合范围、是否依赖在线环境或 Judge、能否离线重评。标出哪些操作由适配器转换格式，哪些由上游直接计算。上游升级后重新运行对照，旧报告仍按旧描述读取。

下列为本次查看本地源码的定位点，短提交号用于定位。实施时重新记录完整提交、未提交差异和数据版本。文件路径相对于各 Workload 仓库。

## 15.2 四份实施任务卡

### A01 · ALFWorld Visual（本地版本 aaba687）

- **保留原生层级**。源码路径从本地 `alfworld/visual/` 起算。当前视觉评测以有效步掩码求步数，对游戏点数序列和目标完成比例序列分别取峰值。保留原生 `res_points / res_gcs / res_steps` 和 `average_points / average_goal_condition_points / average_steps`。这些值由上游提供，不能用外部计数器替代。

- 从原生 split 枚举游戏，保留游戏路径、任务目标、环境参数、种子和步数限制。向支持视觉的 Harness 传递实际画面及合法观测，不能只传 frame_shape。逐步保存动作、done、won、goal_condition_success_rate 和终止原因。
- 对照 `alfworld/agents/environment/alfred_thor_env.py:get_results()` 与 `alfworld/agents/eval/evaluate_vision_dagger.py`。前者提供逐步环境结果，后者含有效步掩码及跨步汇总。通过原生评测循环或其官方可复用入口消费同一动作序列。不能拿最后一帧代替官方 episode 结果，不能向 Agent 提供 expert_actions。
- **验收**。固定游戏分别跑达成目标、步数耗尽、部分目标曾达成后回退的轨迹。逐步核对原生返回、结束步、官方游戏统计和批次输出。若所选协议无法直接运行官方汇总，只发布有依据的逐步结果，标记汇总未支持。环境销毁后仍能离线查看，缺少重放条件时禁止重新推算。

### A02 · SimuHome（本地版本 83d2883）

- **覆盖全部 12 组**。按 `_EVALUATOR_REGISTRY[(query_type, case)]` 解析原生模块，保存 `episode / final_home_state / tools_invoked`、策略补充材料及 `evaluation_result` 原件。涉及活动 client 的分支在销毁前评分或验证可等价恢复。以 qt1/feasible 为例，异常路径可能返回 score = -1，按该分支解释，禁止把所有负分全局改写为错误。正式开放全量前每组至少核对一条，汇总入口见 `src/pipelines/episode_evaluation/aggregate_results.py`。

- 从原生 episode 加载 query_type、case、冲突类型、seed 和初始配置。按 `src/pipelines/episode_evaluation/runner.py` 的原生分派规则及策略适配器约定构造评测 payload，保存原生要求的动作记录、状态、回答及错误。
- `src/cli/episode_evaluator.py:evaluate_episodes()` 会经 `run_single_config()` 构建并执行 Agent。离线补评应定位原生注册表选中的模块及其 `evaluate` 入口，按该分支签名传入已保存材料及必要的 Judge。禁止再次执行原 Agent。不能复原原生输入时回到运行阶段增加采集，旧数据明确标记限制。
- **验收**。至少覆盖一条 feasible 和一条 infeasible，另测一个不同 query_type 或冲突分支。核对原生选择的 evaluator、实际输入字段、原生 score、解释与异常分类。运行时拒绝访问被测 Agent 模型并监测调用数，补评仍应完成或明确报告仅缺 Judge。原生错误哨兵值不得当作普通分数参与统计。汇总对照上游 `aggregate_results.py` 等适用入口。

### A03 · τ²-Bench（本地版本 baea2cf7）

- **按协议出分**。先做 retail test，之后分别验证三域 test、telecom 扩展、银行知识检索及 intake 文本协议。保留各题实际启用的环境、动作、沟通、自然语言断言等依据。缺少某一适用评审时不能自行删项归一。多语言子集改变了官方样本集合，只有满足原生 frame、试验数和汇总条件时才生成对应官方批次指标。

- 先固定 retail 域、官方任务集及通信模式。从原生 Task 启动用户模拟器与工具环境，按协议记录双方消息、工具参数与返回、用户侧动作、终止原因和重放所需初始状态。商品详情查询只能作为 smoke。
- 构造可由上游读回的 `SimulationRun` 和 `Task`，调用 `src/tau2/evaluator/evaluator.py:evaluate_simulation()`。保留 EvaluationType、reward_basis、solo_mode、domain、通信模式、strict_replay、communicate_scoring 以及原始 RewardInfo。不得由框架自行乘算奖励。批次汇总按选定协议检查 `src/tau2/metrics/benchmark.py` 等官方入口。
- **验收**。覆盖奖励依据不同的两题、需要多轮用户交互的轨迹、环境重放不一致、重复试验缺失。与原生输入逐条比对调用及消息顺序，逐项核对 RewardInfo。原生要求多个 trial 时，单次运行不生成该批次指标。用户模拟器、Agent、Judge 的消耗分别归属。

### A04 · AssetOpsBench（本地版本 b63a5bc）

- 按 `src/evaluation/loader.py` 加载原生 Scenario，保存符合 `PersistedTrajectory` 的任务输入、执行轨迹、最终回答、场景和运行身份。工单 CSV 行不能代表原生场景。执行前检查场景依赖及可用工具。
- 调用 `src/evaluation/evaluator.py:Evaluator.evaluate()`，由原生加载器关联场景和轨迹，沿用场景 scoring_method、默认 scorer 与 Judge 限制。保存 ScenarioResult、EvalReport 及原生 ops。逐项检查提交场景与返回场景，防止 join 丢项或同场景多次试验串配。
- **验收**。选择本地支持的确定性 scorer 和 Judge scorer 各一例，另测缺轨迹、重复场景及错配 ID。核对原生选用的 scorer、结果明细、报告分母及官方汇总。未授权 Judge 时只运行确定性部分，另列未评场景。原生估价与网关费用不得互相覆盖。

## 15.3 原生等价性测试

所有适配器用同一批**冻结输入**走两条独立路径。路径 A 直接运行上游，不能导入本项目适配器。路径 B 使用本项目适配器。先核对任务、输入和协议，再核对输出。不得把适配器产物复制成预期结果，也不能以两次独立随机生成的 Agent 轨迹判定评分器是否等价。

| 编号 | 操作 | 硬性验收 |
|---|---|---|
| N01 | 成功、失败、部分完成或边界输入分别执行 A/B | ID、类别、布尔、顺序、样本数一致。原生数值默认精确一致，需要容差时事先逐字段声明绝对或相对误差及原因，输出最大偏差。忽略时间戳等非业务字段须列白名单 |
| N02 | 直接观察上游评测入口是否被调用，用固定返回替换该入口，再注入异常 | 结果随上游改变，异常保留原因且无替代评分。替换测试仅证明接线，不替代 N01 |
| N03 | 对 Judge 记录相同模型参数、请求及脱敏响应，用固定响应回放两条路径 | 比对提示、输入顺序、解析和聚合，核对 Judge 次数。付费实测另记版本、成本与波动。回放通过不能写成在线 Judge 已验收 |
| N04 | 同一任务重复运行，加入缺 trial、失败、取消和不可评样本 | 官方汇总输入成员、排除原因、分母及结果与直接运行上游一致。只返回批次分时不得虚构逐题分 |
| N05 | 评测失败、重启、补评、重评、只读查看依次执行 | 原运行清单未变，被测 Agent 新增调用 0，旧评分可查，重复导入无重复样本。在线专用适配器仅验证原始输出重读和重评拒绝 |

每组保存上游命令、环境锁定信息、输入摘要、A/B 原始输出、字段差异文件、汇总成员清单。真实环境与模拟测试分开列出。无法取得原生对照时标注阻塞，不能以工具返回成功替代。

## 15.4 数据范围与全量计划（2026-12-21 核验）

**当前结论**。上游评分入口均可在源码定位。Edge v6 仍按 `remote/plan.py` 的 1–3 和 `remote/scenes.py` 的固定取样执行，`edge/worker.py` 分别查房间、查商品、执行 look、读工单。`remote/evidence.py` 仍写入 `benchmark_scored = False`。四条原生链路均待接入和 N01–N05 对照，不能把已完成的 72 项 smoke 当作任何一项原生成绩。下列数字是数据核验结果，不代表已成功运行或评分。

### 15.4.1 选择规则

`all` 需要明确作用域。旧配置未声明实验模式时继续使用 smoke，每个环境 3 个操作。以下是 **benchmark 目标设计**，在实现前不要用这些键启动现有 CLI。

1. `harnesses` 和 `workloads` 选择参与的程序与环境。各环境用 `task_set` 选择一份版本化清单，`tasks = "all"` 枚举该清单全部 ID。下表中的别名由工具集定义，上游 split 和协议原名另存。缺清单时预览列出选项，禁止按目录猜测或沿用 smoke。
2. 本项目的全量推理主批采用下表“完整目标”列。明确排除训练划分、调试题、同题的格式副本。不同语言、语音及不同评测协议另开批次。**覆盖范围是项目选择，单题判分和可用的官方汇总仍由上游决定。** 无上游联合汇总时只分组展示。
3. `--plan-only` 对每个 Harness 分别展示候选、缺材料、能力不支持、可执行、可原生评分的 ID 及原因。先按完整目标比对，再做能力检查。未执行时评测完成数为 0。缺项保留在预览与覆盖率分母中，严格全量计划有缺项时停止派发。需要部分运行时明确选择较小清单，不能自动缩小后称为全量。
4. 单次试验的计划数为所选清单题数之和乘 Harness 数。多试验按各协议的 trial 数展开。重试保留原 trial 身份和新 run_id，补评只增加 evaluation_id。数据集角色、原生协议、语言和模态不同的重复任务不得合并为独立新题。

| Workload | 完整目标（每个 Harness，每次试验） | 本地数据范围 | 评分前提 |
|---|---|---|---|
| SimuHome | `snapshot` 600 | 600 | 加载对应 episode，保留策略产物和必要的模拟器状态，满足分支所需 Judge |
| τ²-Bench | `text_nontrain` 2,568 | 2,568 个基础域 ID | 分域启动用户模拟器、工具和原生评价，明确策略、协议与 Judge |
| ALFWorld Visual | `visual_eval` 379 | 506 条验证轨迹中 379 条满足默认视觉筛选 | 传递真实图像，在线保留每步结果及终态 |
| AssetOpsBench | `suite_all` 232 | 仅 `suite_open` 3 份场景目录，缺 229 份 | 校验场景三件套、引用数据、服务和 scorer，按场景隔离状态 |

完整目标为 **3,779** 项，六个 Harness 一次各跑全部为 **22,674** 项，目前受 AssetOpsBench 缺包等条件限制。显式改用 `suite_open` 时，本地有材料的候选数为 **3,550**，六个 Harness 为 **21,300**。两组均未扣除能力限制，均非成功数、可直接派发数或 API 请求次数。若只比较 τ² 三域标准 test，替换为 `three_domain_test` 后配合 `suite_open` 为 600 + 100 + 379 + 3 = **1,082** 项。三道公开场景只能用于接线验证，单独标注，不用于推断全套表现。

### 15.4.2 SimuHome 与 ALFWorld

- **SimuHome**。按仓库 `83d28837b69f0cbf1bc02ed5334cb8b561a9d54d` 的 [benchmark 快照](https://github.com/holi-lab/SimuHome/tree/83d28837b69f0cbf1bc02ed5334cb8b561a9d54d/data/benchmark) 枚举 `data/benchmark/*.json`，文件名去扩展名作为 ID。qt1、qt2、qt3、qt4-1、qt4-2、qt4-3 各有 feasible 和 infeasible 两组，每组 50。12 组均核对过文件名、meta、query、initial_home_config 和 eval。种子不连续，最大 125。不得用 1–50 拼文件名，也不可把 infeasible 当执行失败。此快照与早期论文数据有差别。
- **ALFWorld Visual**。版本 `aaba6870f86c5be6a08a491f32a50b906227bc3e`。按[官方下载脚本](https://github.com/alfworld/alfworld/blob/aaba6870f86c5be6a08a491f32a50b906227bc3e/scripts/alfworld-download) 的 0.2.2 发布包 `json_2.1.1_json.zip` 核对，两组共 506 个 traj_data.json 路径和 CRC32 与官方目录一致。以 `alfworld/data/alfworld/json_2.1.1/` 下轨迹的相对父目录为 ID。按 `visual/configs/base_config.yaml` 的六类任务和 `AlfredThorEnv` 筛选，保留原始 split，排除 train、valid_train。不得以是否存在 game.tw-pddl 代替视觉版规则。换控制器或筛选规则须生成新清单。

| 原生目录 | 环境 split | 轨迹 | 排除 movable | 排除 Sliced | 视觉候选 |
|---|---|---:|---:|---:|---:|
| valid_seen | eval_in_distribution | 251 | 34 | 30 | 187 |
| valid_unseen | eval_out_of_distribution | 255 | 33 | 30 | 192 |

### 15.4.3 τ²-Bench 的测试、扩展和语言版本

固定 [baea2cf780a4318cbd0385ce2dbd345b658968b0](https://github.com/sierra-research/tau2-bench/tree/baea2cf780a4318cbd0385ce2dbd345b658968b0/data/tau2)。核对 `data/tau2/` 下 domains、benchmarks、task_subsets、multilingual、multilingual_extensions 共 1,023 个跟踪文件，无缺失或本地更改。以 `domain/原始任务ID` 去重，保留字符串。以各域 `tasks.json`、`split_tasks.json` 和原生加载器为准。以下各行分开评测，禁止将五域拼成官方排行榜成绩。

| 域 | 基础记录 | 排除 train | 标准 test | 额外纳入主批 | 主批小计 |
|---|---:|---:|---:|---|---:|
| airline | 50 | 30 | 20 | 无 | 20 |
| retail | 114 | 74 | 40 | 无 | 40 |
| telecom | 2,285 | 74 | 40 | full 扣除 train 与 test 后 2,171 项，标为扩展，单独汇总 | 2,211 |
| banking_knowledge | 97 | 无明确训练划分 | — | 原生全集，保留 required_documents | 97 |
| intake | 200 | 无明确训练划分 | — | 从顶层 tasks 读取 base，文本用 scaffolded 策略 | 200 |
| mock | 10 | — | — | 全部排除 | 0 |

- `three_domain_test` 只含 20 + 40 + 40 = 100 项。`text_nontrain` 是上述 100 + 2,171 + 97 + 200。后面三组属于扩展或独立协议，未声明为官方 test。Telecom 的 tasks_full.json 与 tasks.json 的 2,285 个 ID 相同。不能叠加 base、small、full、voice 或同题的其他表示。
- **单独的多语言实验**。按 `benchmarks/text.json`、`task_subsets/*_50.json` 和语言包的 canonical_task_id 关联。官方 text-v1 为 en、es、pt、hi、zh、ko 六种语言 × 三域 × 50 = 900 个语言化案例。已逐组核对 18 份映射。每种语言有 30、28、27 个基础 ID 属于旧版三域 train，严格排除后为 (20 + 22 + 23) × 6 = **390**。使用独立清单 `text_i18n_nontrain`，保留语言、绑定版本、原始 ID 和本地化 ID。不得将此子集称作完整 text-v1，也不把它直接加到基础题数。
- **语音实验**。保留 voice-v1、voice-v2、banking、entity 等清单来源，主批不启用。启用需单独确认模型、用户模拟器、语音能力、训练交集和对应评价协议。ASR、语音合成及评审费用分别记录。

### 15.4.4 AssetOpsBench 的三种来源

固定 [b63a5bc2bd426aedfb0b5e2fd8da6dd0327b2108](https://github.com/IBM/AssetOpsBench/tree/b63a5bc2bd426aedfb0b5e2fd8da6dd0327b2108/benchmarks/scenario_suite)。

| 清单 | 来源和验证 | 可以声明的结果 |
|---|---|---|
| `suite_all` | `benchmarks/scenario_suite/all.yaml` 含 232 个唯一 ID。逐 ID 在场景根目录核验，完整包单独分发 | 本地覆盖 3/232。列出其余 229 个缺失 ID，禁止按连续编号生成、补零或改算 3/3 |
| `suite_open` | `open.yaml` 的 1、2、3 对应 `src/couchdb/scenarios_data/scenario_<id>/`，三者均有 question.txt、manifest.json、groundtruth.txt | 仅用于验证原生场景接入。与 v6 读取工单前三行是不同任务 |
| `hf_scenarios` | [IBM 公开快照](https://huggingface.co/datasets/ibm-research/AssetOpsBench/tree/5e25bb7f2cd37fb68b9a9e1f99d170ca5be7ce17/data/scenarios) 的 `data/assetopsbench-hf/data/scenarios/all_utterance.jsonl`，109,050 字节，152 个唯一 ID，SHA-256 为 `1e015de054b6e4f493bbceca2d5ebd7b464c91b7271cb3804679e2d40b56770a` | HF 发布名为 train，主批排除。公开题面可用于另立的探索实验。文件缺少逐场景环境清单与标准答案，既不抵扣 229，也不增加 232 |

上游 `load_scenarios()` 可读取 JSONL，但能解析题面不证明可运行对应环境或等价判分。目录模式逐项校验 manifest 引用的共享文件、独立数据和初始库状态。由 loader 读取可选评分元数据。当前 3 个场景未指定额外评分方法，目录加载按 `static_json` 处理。不能因 Evaluator 的兜底为 llm_judge 而改用 Judge。若要验收 Judge，另选上游支持并具备依据的场景，未具备时记录阻塞。

### 15.4.5 冻结、复核和数据变更

B 在计划中保存 `task_set`、上游版本、split、语言、模态、题目 ID 列表、筛选条件、排除原因、缺失 ID、文件相对路径和内容摘要。每次选题保存候选、实际入选以及执行顺序。派发前复核，内容变化必须另建计划。对照以下预期值测试枚举器，禁止把数值写成运行时上限。

以下 SHA-256 仅核验 **ID 集合**。按本节 ID 规则产生字符串，先检查重复，再按 Unicode 码点升序排列，每个 ID 末尾追加一个 LF，拼接后取 UTF-8 无 BOM 字节。AssetOps 用原始十进制字符串。相同 ID 的题面、初态或评分器变更仍须由独立内容摘要检测。

| task_set | ID 数 | ID 集合 SHA-256 |
|---|---:|---|
| snapshot | 600 | `f837d480ba69c529eae95d343a8f82e7c685acf6ed94e93ef9277f08e5a03784` |
| visual_eval | 379 | `391f6033dcee6655be580949a2a941da089608ae81a83f32658c37511e972a9a` |
| three_domain_test | 100 | `a23e281316a77b85ec388e6e4ef70ccff813b979b364cf22c16c5ad2c0adce9a` |
| text_nontrain | 2,568 | `f255ea04fd7e78e2a2f78f8b171960353376d586e646ca95292784321c5ef4e6` |
| suite_open | 3 | `14c5e74c4b96ccef41cd94db73a9ec3348038ac094feca4fd897cecffa07cdae` |
| suite_all | 232 | `1694ce13748391f290f7c66a80caf2aeb6282b9517676041d1df7214f6fc79dc` |

# 十六、Runtime Viewer 扩展实施方案

## 16.1 在原查看器中增加四层处理

| 层 | 文件入口 | 实现要点 |
|---|---|---|
| 发现与解析 | `runtime-viewer/src/app.js`、`worker.js` | 先读清单、配置、运行结果和评分头。按版本选择解析器，分清运行、单次评分和批次汇总。展开单题再解析资源流及大文件。保留旧 v3/v4 和 v6 样本 |
| 索引与配对 | `src/scores.js`、`workspace.js`（本节相对 runtime-viewer） | 保留旧测试报告解析器，新增原生报告解析器。取消新报告对测试通过数、resolved 或固定两段路径的依赖。独立维护运行、实例、评分尝试、官方汇总及异常列表 |
| 指标与页面 | `src/app.js`、`evidence.js`、`triage.js`、页面与样式 | 通用组件按指标描述渲染，筛选状态共享。执行、评测、采集异常分列。页面只读，不启动上游代码，不重新评分 |
| 离线交付 | `pack.py`、`build.py`、`RuntimeViewer.html` | 同步更新文件发现和打包范围。支持运行、评分、两者及官方汇总。重新构建单文件，在断网环境复查，不能只修改生成的 HTML |

### 指标描述的最小契约

沿用第十章示例并增加版本与作用域。下例仅展示元数据，实际值始终读对应原始报告。

```json
{
  "schema_version": 1,
  "workload": "alfworld-visual",
  "metrics": [
    {
      "key": "goal_condition_success_rate",
      "source": "/native_metrics/goal_condition_success_rate",
      "scope": "episode",
      "name": "目标条件完成率",
      "type": "number",
      "unit": "ratio",
      "direction": "higher",
      "aggregation": "native_only",
      "precision": 2
    }
  ]
}
```

- 指标身份由来源、Workload、协议版本、作用域和 key 组成。来源至少分 native、runtime、evaluation_cost、diagnostics。跨来源同名指标不得合并。作用域包括 step、episode、trial、batch。只在兼容范围允许跨记录比较。
- source 为当前报告内的 JSON Pointer，禁止 URL、跨文件任意读取、脚本和公式。描述只影响标签、单位、格式、可用图表与原始定位。ratio 的 0.75 可显示 75%，原始值、导出和比较须注明单位，不能二次乘 100。
- 原生汇总默认只显示官方报告。当前筛选集合与报告成员不符时显示“原批次成绩，未随筛选重算”，另列筛选样本的探索统计。官方指标无适用汇总时显示“未提供”，不得套普通平均或测试通过率。
- 缺失、null、0、false、空数组、解析失败分别处理。未知类型和未知版本保留原始树与警告，禁用无法解释的统计。字符串只按文本渲染。打包拒绝绝对路径、目录穿越和越界链接，缺少附件时列出文件名。对内嵌 HTML、脚本结束标签和超大字段做回归测试。

## 16.2 用户操作与可观察结果

1. **导入**。拖入批次，显示运行数、已配对评分数、缺报告、未配对和冲突。追加 scores 后原列表就地补全，保留筛选和选中项。单独打开评分只展示有依据的内容。
2. **总览**。按模型、设备、Harness、Workload、数据集、seed、评测版本、执行和采集状态筛选。顶部显示计划、运行、评分尝试、已评分运行四种数量。点击任意计数可下钻到构成它的记录。
3. **单题**。先看任务、最终回答、原生成绩与评分依据。可切换历史评分，定位源文件和 JSON Pointer。再看运行时页签，选择模型请求或工具调用，时间轴定位同一调用 ID、回执与相邻资源样本。A/B 时钟不确定时分轨展示并标出误差，禁止推断精确先后。
4. **对比**。固定 Workload、数据和协议版本、模型、设备与预算，按 task_id、split、seed、trial 对齐，区分重复试验和故障重试。默认列出同题交集、计划全集、各侧缺项和排除原因。只有明确选取“仅原生成功”才过滤有效失败。性能样本缺失不影响原生分母。
5. **导出**。分别导出运行表、原生指标长表、评分历史、官方汇总和比较成员清单。包含单位、作用域、来源、版本、选中评分 ID、筛选条件及排除原因。表格导出防公式注入。默认分享不含原始提示、凭据、完整轨迹或受限评测输入，完整证据单独选择。

## 16.3 查看器验收矩阵

| 编号 | 样本与操作 | 预期 |
|---|---|---|
| V01 | 混合旧版、v6 smoke、新版运行和旧测试评分，先导运行、先导评分、同时导入各一次 | 三次关联一致。旧成绩不变，smoke 不出现原生通过率。多实例共享同一运行评分，运行计数不翻倍 |
| V02 | 两个同名批次、搬迁目录、重复拖入、篡改来源摘要、嵌套 native/report.json | 正确来源搬迁后仍配对。重复导入去重，摘要冲突隔离，嵌套原生文件不被误认成独立评分 |
| V03 | 一个运行两次完成、第三次失败，修改文件时间并切换评测配置 | 历史完整，默认版本符合 14.2，最后失败可见。更换评分时运行资源曲线和样本数不变 |
| V04 | **先构建 HTML 并记录摘要，再由另一人或测试程序临时生成第五个未知 Workload**。只提供归档和描述，含任意新名字、布尔 false、数值 0、比例、分类、嵌套对象、数组、时间序列、空值和与 runtime 同名字段 | 不改 JS、打包代码或 HTML，不重新构建。能导入、筛选、显示、定位、比较兼容数值并导出。删除描述仍能查原始值。前后 HTML 摘要相同 |
| V05 | 未知 schema、截断 JSONL、缺附件、恶意文本、非法路径、离线打包后断网打开 | 异常隔离到具体文件与记录，正常样本可用。无脚本执行和外部请求。目录与离线包对同一可见范围的计数、值、配对一致 |
| V06 | A 计划 1–5，B 计划 2–6，均有归档。A 的 3 原生失败，B 的 4 无资源，B 的 5 缺评分 | 交集 2–5 共 4 题，双侧有原生成绩 2、3、4 共 3 题，双侧同时有评分和资源 2、3 共 2 题。3 不因失败消失。能导出所有缺项原因 |
| V07 | 同一批次官方汇总、子集筛选、不同单位和不同评测版本并存 | 不将全批官方分冒充子集分。跨 Workload 不出统一总分。筛选后导出的成员、分母和图表一致 |
| V08 | 生成 1000 条元数据及带大资源文件的样本，记录首次显示、内存和切换耗时 | 首屏未打开的明细流读取数为 0。选择一条只解析所需明细，切换筛选不重扫全部文件，清空后释放索引与缓存。附机器、浏览器、样本规模和实测记录 |

# 十七、验收命令与交接记录

以下在宿主机 WSL 的项目根目录执行。第一条 Python 命令和查看器命令是现有回归入口。新增测试须以对应测试框架可发现的方式纳入，记录实际发现数，禁止零用例通过。查看器构建在修改查看器的实施阶段执行。

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_remote*.py'
.venv/bin/python -m unittest discover -s tests -p 'test_workload*.py'
.venv/bin/python -m unittest discover -s tests -p 'test_evaluat*.py'
(
  set -e
  cd runtime-viewer
  node test-evidence.cjs
  node test-scores.cjs
  ../.venv/bin/python -m unittest test_pack
  ../.venv/bin/python build.py
)
```

第二、三条 Python 命令中的通配符为计划新增测试。新增查看器用例接入现有入口或在 README 补充可执行命令。人工复核用本地 Chrome 或 Edge 打开构建后的 HTML，按 V01–V08 操作，记录实际截图和导出。原生对照使用各 Workload 自己的虚拟环境，依赖、模型、设备或数据不具备时记录具体阻塞项。不要为了跑回归默认启动付费模型。

**每次交付填写以下记录，保存在项目进度文档或对应验收报告中。**

| 项目 | 填写要求 |
|---|---|
| 完成范围 | 任务编号、对应提交、实际支持的域、模态、评分路径和未支持组合 |
| 复现条件 | 代码与数据版本、配置摘要、模型及 Judge、设备、命令、实际样本量 |
| 验收结果 | 按 A/N/V 编号记录预期、实际、通过或未通过、证据相对路径、跳过原因。区分单测、离线回放、真实端到端 |
| 交付入口 | 一份可打开的脱敏运行与评分样本、原生对照差异、查看器操作路径、失败恢复步骤 |
| 独立结论 | 原生评分等价性、查看器兼容性、性能采集完整性、观测开销分别报告。未做开销对照时保留未验证，不能由任务成绩推导 |

**完成标准**。新题只加原生数据。新增 Workload 只接适配器、配置及指标描述。原生评分可溯源到上游和确切输入。重评不修改实验档案。未预置的第五种 Workload 可直接在已构建的查看器中查看。任一项缺证据时保留为未验收。
