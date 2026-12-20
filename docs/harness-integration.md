# Harness 和 Workload 接入

## 当前边界

工具集只包含桥接和采集代码。外部目录为 `<lab>/harnesses/<标识>` 和 `<lab>/workloads/<标识>`，ALFWorld 视觉项目位于 `workloads/alfworld/visual`。外部项目自行准备依赖。禁止在适配器中执行安装、改写外部配置或修改上游源码。

| 入口 | 启动方式与工具 |
| --- | --- |
| Pi Coding | Node + tsx 导入 Pi SDK，使用自定义 workload 工具和内存会话 |
| OpenHands SDK | 外部项目 .venv 运行 bridge.py，注册原生 ToolExecutor，启用流式 condenser |
| DeepSeek Harness | dsh.mjs 启动原生 SDK 客户端及 sdk-minimal 子进程，两者都在 Harness 组。使用临时配置分别绑定远程模型路由和 MCP，禁用 shell、终端和文件工具，保留 compaction-basic |
| Oh My Pi | 使用 Bun 和自定义工具，关闭扩展发现 |
| ZeroClaw | REPL 与临时 MCP 配置，选用原生上下文压缩 |
| PicoClaw | Gateway 与 MCP。测试输入由观察侧 WebSocket 客户端发送，客户端不计入 Go Gateway 的资源组 |

DSH 需要已构建的 `apps/cli/lib/bin.js` 和 `packages/sdk/client/lib/index.js`。使用[原生配置](../src/agent_runtime_toolkits/edge/native.py)和 [SDK 驱动](../src/agent_runtime_toolkits/edge/dsh.mjs)，不回退到其他 profile。

## v6 调用与事件

A 的 [启动器](../src/agent_runtime_toolkits/remote/client.py) 只读取 Harness 及运行所需工具。B 独立加载 Workload。两者使用不同的临时 HOME 和最小环境。网关保留模型实际看到的工具定义。新增适配器必须在客户端初始化时限制外部操作，并记录仍可见的原生工具。

| Harness | 调用路径和指标来源 | 限制 |
| --- | --- | --- |
| ZeroClaw | 原生 HTTP MCP，milestones 使用 INFO 级 runtime-trace.jsonl 中的 llm_request / llm_response、时间和轮次 | 记录级别可能增加成本，未提供客户端首增量 |
| PicoClaw | Gateway 的原生 MCP，白名单提取 session JSONL 的角色，WebSocket 输入端单独标记就绪和收到回复 | 驱动事件不能代替模型首帧。原生 reaction 工具仍可能公开 |
| Pi | Node SDK 自定义工具直连 HTTP JSON，会话订阅轮次、消息、首个可见增量与工具事件 | 未打开全文 provider Hook |
| Oh My Pi | Bun 自定义工具，订阅会话和 RequestMonitor，保留响应头到达时刻、首末帧、帧数和重试数 | 进程时间起点不同，用 A 的墙钟配对换算并标估计 |
| DSH | sdk-minimal 经原生 MCP 访问工具，提取 result.events 序号和自身时间 | 不将 run 返回时间赋给全部事件，原生 MCP 资源工具可能仍可见 |
| OpenHands | ToolExecutor 直连 JSON，StreamingLLM 保留原 on_token，记录可见首增量和 generate 起止 | 摘要和主调用仍可能无法可靠区分，无法从配置推断已发生压缩 |

记录队列只保留有限里程碑，临时 HOME 不整包上传。主机端模型轨迹承担可见内容记录。密钥、部署、控制组和费用规则见[运行指南](edge-matrix.md)。新增 Harness 时检查允许的工具、端点、分组、反馈、重试、取消和清理。新版本的能力需重新验证。
