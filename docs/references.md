# 参考材料与复用决策

以下材料用于确定方法和技术顺序。项目文档显示的能力会在目标版本和环境中逐项验收。

## 1. 科研项目与基准

| 材料 | 采用的做法 |
| --- | --- |
| AgentSysPerf | 参考分层测量、固定负载、录制回放、并发扫描和存储导出。先试独立使用 Replay 和现有分析能力，平台基线以本项目实测为准。 [Intel AgentSysPerf](https://github.com/intel/agentsysperf) |
| AgentSysBench | 参考控制变量方法。把 workload、Harness、模型和服务环境视作可分开的因素，每个正式对比优先只修改一项。 [AgentSysBench](https://github.com/open-agent-infra/agent-sys-bench) |
| Agency | 参考模型、工具与系统活动的统一时间线，复用关键路径和深入诊断。已有交互会话和 ARM64 支持按实际能力核验。 [Agency](https://github.com/agency-project/agency) · [System Optimizations for Cost-Efficient Agent Harnesses](https://arxiv.org/abs/2611.12122) |
| AgentSight | 参考利用系统边界把进程和网络行为与 Agent 事件对应。优先在深度诊断环节验证。 [AgentSight](https://github.com/eunomia-bpf/agentsight) · [AgentSight 论文](https://arxiv.org/abs/2508.02736) |
| Harbor / Terminal-Bench | 复用公开任务、固定容器环境、任务验证器和批量运行模式。记录任务和环境的版本，按 CPU 设备与目标预算选择子集。 [Harbor](https://github.com/harbor-framework/harbor) · [Terminal-Bench](https://www.tbench.ai/) |
| Infrastructure noise in agentic coding evals | 将资源预算及其执行方式作为可控实验变量。冻结预算、镜像、任务组合及采集条件。单独处理机器和共享资源干扰。 [Anthropic 研究](https://www.anthropic.com/research/infrastructure-noise) |

## 2. 系统工具

| 材料 | 接入级别与用途 |
| --- | --- |
| Linux cgroup v2、PSI、procfs | 必接。完整实例的累计计数、限额、OOM、压力和进程补充。PSI 指标须保留系统或组的作用域。 [cgroup v2](https://docs.kernel.org/admin-guide/cgroup-v2.html) · [PSI](https://docs.kernel.org/accounting/psi.html) · [procfs](https://docs.kernel.org/filesystems/proc.html) |
| Docker、psutil | 必接。利用容器提供的资源边界和网络计数，利用进程库获取角色归因需要的明细。 [Docker 运行指标](https://docs.docker.com/engine/containers/runmetrics/) · [psutil](https://psutil.io/) |
| Linux perf、bpftrace/BCC | 按需诊断。优先用 perf 解释调度等待和 CPU 热点，获得足够证据后控制采集开销。内核工具可用性纳入 T01。 [perf stat](https://www.man7.org/linux/man-pages/man1/perf-stat.1.html) · [perf sched](https://www.man7.org/linux/man-pages/man1/perf-sched.1.html) · [bpftrace runqlat](https://github.com/bpftrace/bpftrace/blob/master/tools/runqlat.bt) · [BCC](https://github.com/iovisor/bcc) |
| WireMock | AgentSysPerf 不能覆盖某个协议时的录制与回放候选。按真实流式和匹配测试决定是否复用。 [WireMock 文档](https://wiremock.org/docs/record-playback/) |
| cAdvisor、py-spy | 首版延后。持续容器时间序列成为需求时考虑 cAdvisor。瓶颈定位到 Python 调用栈时按需使用 py-spy。 [cAdvisor](https://github.com/google/cadvisor) · [py-spy](https://github.com/benfred/py-spy) |
| Docker 预算与内部网络 | 验证资源约束的实际生效值，离线 Replay 验证网络隔离。 [资源约束](https://docs.docker.com/engine/containers/resource_constraints/) · [内部网络](https://docs.docker.com/reference/cli/docker/network/create/) |
| uv | 复用项目锁定、检查和安装流程。以锁定模式安装和运行。 [锁定与同步](https://docs.astral.sh/uv/concepts/projects/sync/) |

## 3. Harness 原生接口

| 对象 | 先验证的接口 |
| --- | --- |
| Codex CLI | 非交互 JSON Lines、轮次结束用量和工具活动。 [非交互模式](https://learn.chatgpt.com/docs/non-interactive-mode) · [源码仓库](https://github.com/openai/codex) |
| OpenCode | 非交互运行、结构化输出和模型接入配置。 [CLI 文档](https://opencode.ai/docs/cli/) · [Provider 文档](https://opencode.ai/docs/providers/) |
| Pi | JSON 模式、模型配置和执行事件。 [Pi 源码与文档](https://github.com/earendil-works/pi) |
| Claude Code | 可选对照。程序化输出和 OpenTelemetry 字段，保留其不同的缓存 token 定义。 [程序化运行](https://code.claude.com/docs/en/headless) · [监测与用量](https://code.claude.com/docs/en/monitoring-usage) |
