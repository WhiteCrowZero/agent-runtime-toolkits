# Harness 与基准接入难度

这张表用于选择实验组合。目标是让同一 Harness 连续运行一组有代表性的任务，每题独立启动、采集、保存提交和轨迹、回收环境，并保留后续评分所需的证据。按公开任务和当前项目架构估算，不考虑本机已下载的数据或镜像。实际支持范围见[接入指南](harness-integration.md)和[已注册的 Harness](../src/agent_runtime_toolkits/harnesses/__init__.py)。

## 组合矩阵

每格估算 **Harness 已有基本接入后**，首次支持该类任务的增量工作。★ 表示论文或官方基准采用过该 Harness。星标和难度都不表示本项目已接入。

| Harness | EC²-Bench | AgBench | MCPAgentBench | SWE-bench Lite/Verified | TB 2.0/2.1 | TUA-Bench | TerminalWorld | AgentBench-OS v0.2 | OSWorld | WebArena | ALE-CLI | ScienceAgentBench | AppWorld |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Mini-SWE-agent | 🟠 较难 | 🟡 中等 | 🟠 较难 | 🟢 容易 | 🟢 容易 | 🟢 容易 | 🟢 容易 | 🟡 中等 | 🔴 很难 | 🔴 很难 | 🔴 很难 | 🟡 中等 | 🟠 较难 |
| SWE-agent | 🟠 较难 | 🟡 中等 | 🟠 较难 | 🟢 容易 | 🟢 容易 | 🟢 容易 | 🟢 容易 | 🟡 中等 | 🔴 很难 | 🔴 很难 | 🔴 很难 | 🟡 中等 | 🟠 较难 |
| Pi Coding | 🟠 较难 | 🟡 中等 ★ | 🟡 中等 | 🟢 容易 | 🟢 容易 | 🟢 容易 ★ | 🟢 容易 | 🟡 中等 | 🔴 很难 | 🔴 很难 | 🟠 较难 ★ | 🟡 中等 | 🟠 较难 |
| OpenHands | 🟠 较难 | 🟡 中等 | 🟡 中等 | 🟢 容易 | 🟢 容易 | 🟢 容易 ★ | 🟢 容易 | 🟡 中等 | 🔴 很难 | 🟠 较难 | 🟠 较难 ★ | 🟡 中等 ★ | 🟠 较难 |
| DeepSeek Harness | 🟠 较难 | 🟡 中等 | 🟡 中等 | 🟢 容易 | 🟢 容易 | 🟢 容易 ★ | 🟢 容易 | 🟡 中等 | 🔴 很难 | 🔴 很难 | 🟠 较难 ★ | 🟡 中等 | 🟠 较难 |
| AgentScope | 🟠 较难 | 🟡 中等 | 🟡 中等 | 🟢 容易 | 🟢 容易 | 🟢 容易 | 🟢 容易 | 🟡 中等 | 🔴 很难 | 🔴 很难 | 🟠 较难 | 🟡 中等 | 🟠 较难 |
| OpenClaw | 🟡 中等 ★ | 🟡 中等 | 🟡 中等 | 🟡 中等 | 🟢 容易 | 🟢 容易 | 🟢 容易 | 🟡 中等 | 🔴 很难 | 🟠 较难 | 🟠 较难 | 🟡 中等 | 🟠 较难 |

**估算范围**　TerminalWorld 仅指单容器 CLI 任务。需要 Docker Compose 的多服务任务升为**较难**，涉及服务启动、就绪、隔离和资源归属。AgentScope 按选定并固定一套有 Shell 和文件工具的 Agent 估算。

**当前支持**　Mini-SWE-agent、Pi Coding 和 OpenHands SDK 可使用 [SWE-bench Lite](../configs/tasks/swe-lite.toml) 和 [TB 2.1](../configs/tasks/tb21.toml) 的运行路径。Pi 的 TB 2.1 日志题已实跑并独立评分，Lite 此前仅检查了配置。合并列中的 Verified 和 TB 2.0 仍是接入估算。各题评分覆盖见[评分说明](../scoring/README.md)。

| 档位 | 一人增量工时 | 典型工作 |
| --- | --- | --- |
| 容易 | 0.5–2 人日 | 复用容器和现有工具，改入口、工作目录、提交路径或镜像映射 |
| 中等 | 3–5 人日 | 增加初始化、持久会话、工具配置或状态导出 |
| 较难 | 1–2 人周 | 拆分上游运行流程，替换专用工具，或接入有状态服务 |
| 很难 | 3 人周起 | 新增桌面或浏览器交互能力，并解决环境恢复、采集和状态保留 |

这些是工程估计，按熟悉项目的一人、已有可用模型接口计算。不含全量回归、模型运行等待、官方评分实现或复现论文全部实验。不同组合会共用代码，不能把各格相加。

## 项目还需要付出的一次性成本

当前项目由主机 Harness 调模型，在断网容器执行工具，分别采集主机进程树与容器 cgroup。接入新 Harness 要能控制采集开始和结束、超时清理、识别任务容器、导出原生轨迹和关联工具事件。只记录外层 CLI 的启动退出，无法得到每次内部工具调用前后的资源快照。[项目采集约定](harness-integration.md)

| Harness | 首次接入估计 | 影响估计的主要因素 |
| --- | --- | --- |
| Mini-SWE-agent | 已有 | 现有工具事件、任务容器和归档路径可以复用 |
| Pi Coding | 已有 | [Pi SDK 接入](harness-integration.md#pi-coding-agent)覆盖容器文件操作和 Shell，按工具串行采集 |
| OpenHands | 已有 | [OpenHands SDK 接入](harness-integration.md#openhands-sdk)在主机上运行 SDK，使用断网容器执行 Shell 工具 |
| DeepSeek Harness | 4–7 人日 | 有[无交互入口](https://github.com/deepseek-ai/deepseek-harness/blob/master/docs/cli-help.md)和 [Harbor 适配器](https://github.com/harbor-framework/harbor/blob/main/src/harbor/agents/installed/deepseek_harness.py)，仍要处理隔离、插件版本和工具事件 |
| AgentScope | 4–8 人日 | [框架](https://github.com/agentscope-ai/agentscope)提供工具和沙箱，需要固定 Agent 实现、工具集合、停止规则和日志 |
| OpenClaw | 5–10 人日 | [Docker 沙箱](https://docs.openclaw.ai/install/docker/sandbox-and-troubleshooting)与[容器内本地执行](https://github.com/harbor-framework/harbor/blob/main/src/harbor/agents/installed/openclaw.py)的资源归属不同，需选定运行模式并关联会话 |

## 为什么这样分级

- **SWE-bench Lite** 的提交是补丁。已有[补丁提取逻辑](../src/agent_runtime_toolkits/tasks/swe_lite.py)，能在指定仓库工作的新 Harness 大多可以共用。OpenClaw 需额外隔离会话和工作区引导文件，避免混入提交。[SWE-bench 官方说明](https://github.com/SWE-bench/SWE-bench)
- **TB 与 TerminalWorld** 都有 Harbor 路径。[Harbor](https://github.com/harbor-framework/harbor/blob/main/src/harbor/models/agent/name.py) 提供多种 Harness 的适配器。其执行实现可供参考，项目仍需保留自己的采集边界。[TB 2.1](https://www.tbench.ai/news/terminal-bench-2-1) 是 2.0 的修订版，当前[加载器](../src/agent_runtime_toolkits/tasks/tb21.py)绑定了 2.1 的目录、任务名和部分输出路径。[TerminalWorld](https://github.com/terminalworld/TerminalWorld) 还需处理镜像构建及多服务题型。
- **ScienceAgentBench** 各行按中等估算。选用可离线执行的 CPU 数据分析题，复用 Shell 和文件工具，按题准备数据和 Python 依赖，归档独立程序供[官方评分流程](https://github.com/OSU-NLP-Group/ScienceAgentBench#evaluation-of-generated-code)使用。[论文实验](https://arxiv.org/html/2410.05080v1#S3)采用 OpenHands CodeAct，故标 ★。本项目使用 OpenHands SDK，仍需适配任务环境和提交提取。
- **AppWorld** 各行按较难估算。[官方环境](https://github.com/StonyBrookNLP/appworld)支持 Python、HTTP API 和 MCP，按数据库终态判分。各 Harness 都需要按题重置数据库与模拟时间、保持跨轮状态、区分应用服务和 Harness 的资源开销，并在回收前保存可复评的状态。仅支持 MCP 不计为官方采用。
- **AgentBench-OS v0.2** 的[原始实现](https://github.com/THUDM/AgentBench/blob/v0.2/src/server/tasks/os_interaction/task.py)包含初始化脚本、持久 Bash、结束和回答动作。有些题要保留系统状态。只抽取提示词会丢掉会话语义。
- **AgBench** 按[个人设备基准论文第 3 节](https://arxiv.org/html/2609.38652v1#S3)评估。论文用 Pi 实现循环，任务由指令、隔离环境和验证器构成。60 题涉及文件、检索、多媒体等，联网工具和环境状态是额外成本。只选本地文件题可降为容易。论文关联的匿名仓库未能打开，这一列置信度较低。
- **EC²-Bench** 的[官方实现](https://github.com/OpenBMB/EC2-Bench)将 OpenClaw、技能、模拟服务和会话组织在一起。[运行入口](https://github.com/OpenBMB/EC2-Bench/blob/main/eval/run_batch.py)还负责任务评分及清理。沿用 OpenClaw 要拆开运行和评分，其他 Harness 还需复现工具和服务交互。只抽取文件处理题可降为容易，但结论仅适用于该子集。
- **WebArena** 需要[站点、登录态和重置](https://github.com/web-arena-x/webarena)，部分[判分逻辑](https://github.com/web-arena-x/webarena/blob/main/evaluation_harness/evaluators.py)读取实时页面。按 [OpenHands](https://github.com/OpenHands/software-agent-sdk/tree/main/openhands-tools/openhands/tools/browser_use) 和 [OpenClaw](https://docs.openclaw.ai/tools/browser) 可复用浏览器能力估算。若先统一建设浏览器工具，其他 Harness 的后续成本会下降。
- **OSWorld** 即使用现成的 [Harbor Ubuntu 适配器](https://github.com/harbor-framework/harbor/tree/main/adapters/osworld)，也要管理虚拟机、桌面观察和动作、客体状态恢复。容器 cgroup 能看到虚拟机整体开销，无法直接拆出客体内各应用的资源消耗。

## 对实验设计的影响

比较 Harness 时，优先固定 SWE-bench Lite 和 TB 2.1 的题目、模型、预算与采集窗口，再换 Harness。扩充终端任务时优先考虑 TerminalWorld 单容器子集。研究非编程负载时可从 AgBench 本地文件和办公任务开始。

评分保持独立。补丁和文件可以封存后重放。依赖页面、模拟服务、桌面或会话的任务，需要在回收前导出足够的状态，或保留可恢复环境。无法可靠恢复时，应明确标记该题不能离线复评。

## Prosus Vending Bench · 远程工具与长程决策候选

[Prosus 3.0.0 源码快照](https://github.com/ProsusAI/vending-bench/tree/08c5a42a24bedf40fbabee03748ac77ad0e600df)提供 22 个 Streamable HTTP MCP 工具。默认经营 6 台售货机、3 个地点、30 个模拟日。工具动作推进模拟时间，适合观察大量工具调用中的会话内存增长、上下文压缩和连接管理。不能据此推断真实数日的空闲驻留和事件唤醒性能。尚未接入采集框架。

**部署建议**。设备 A 运行被测 Harness 及 MCP 客户端。设备 B 为每次试验启动独立 sim-server、状态文件和独立评分环境。官方 Compose 只在内部网络 expose 8000，跨机需要在 B 上向 A 提供受限的 /mcp 路由，替换容器内服务名。不要把整个 8000 端口暴露给 Agent。服务内的单一 Engine 由所有连接共享，不能靠不同 MCP 会话隔离试验。模型推理另计，记录 MCP 请求耗时、字节数和网络基线，避免用端到端耗时直接代表 Harness 开销。

**评分**。结束 Agent 后，由 B 的控制器调用 POST /verifier/finalize 封存轨迹，交给独立 verifier。完整且未破产时按非负最终银行余额计分，库存不计入。未完成或破产计零，封存文件缺失属于评分错误。保留终止原因和模拟天数，区分经营失败、提前停止、网络错误与上下文溢出。见[任务配置](https://github.com/ProsusAI/vending-bench/blob/08c5a42/tasks/vending-bench/task.toml)和[评分脚本](https://github.com/ProsusAI/vending-bench/blob/08c5a42/tasks/vending-bench/tests/test.sh)。

**本机初验**。WSL 中用 `/usr/bin/time python3 scripts/local_run.py --seed N` 分别运行 1、2、3，参考策略在进程内直接调用引擎，耗时 0.09–0.16 秒，峰值 RSS 约 17–20 MiB。另用本机 FastMCP 3.4.8 启动独立服务，smolagents MCPClient 在回环网络执行官方参考策略。seed 1 共 506 次调用，客户端策略循环约 3.36 秒，服务进程峰值 RSS 约 106 MiB。服务端封存 completed=true、reward=3302.96，与直接调用一致。未运行完整 Harbor verifier、真实模型或跨机测试。官方依赖固定 FastMCP 2.11.3，正式接入需复核版本。参考策略预知商品参数，不用于评判模型能力。

**接入顺序建议**。先用 smolagents 做双机验证，随后验证 PicoClaw、nanobot、ZeroClaw 的 HTTP MCP 配置与长会话。OpenHands SDK 和 DeepSeek Harness 有 HTTP MCP 接入路径，Pi Coding 需要扩展或工具桥。各自检查工具名称映射、嵌套参数、迭代上限、上下文压缩和结束信号。先用短周期排查连接问题，再用原始 30 天任务验证完整性，分开报告。
