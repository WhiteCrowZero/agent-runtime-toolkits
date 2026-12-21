# Harness 和 Workload 接入

## 当前边界

工具集只包含桥接和采集代码。外部目录为 `<lab>/harnesses/<标识>` 和 `<lab>/workloads/<标识>`，ALFWorld 视觉项目位于 `workloads/alfworld/visual`。外部项目自行准备依赖。禁止在适配器中执行安装、改写外部配置或修改上游源码。

六个 Harness 统一通过模型 Gateway 调用模型，通过 MCP 调用分配给当前任务的 Workload。首帧随任务提示发送，后续画面通过 MCP 工具结果的独立图片块返回。

| Harness | MCP 客户端 | 首帧输入 |
| --- | --- | --- |
| Pi | 项目轻量适配，向 SDK 注册 workload 工具 | prompt 的 images 参数 |
| Oh My Pi | 原生 MCPManager | prompt 的 images 参数 |
| OpenHands | 原生 Agent 的 mcp_config | 消息中的 ImageContent |
| DSH | 原生 dsh-mcp-client | run 的文本和图片内容块 |
| ZeroClaw | 原生 HTTP MCP | REPL 的 IMAGE 标记 |
| PicoClaw | 原生 MCP | WebSocket 输入消息的 media 字段，输入驱动留在观察组 |

DSH 需要已构建的 `apps/cli/lib/bin.js` 和 `packages/sdk/client/lib/index.js`。使用[原生配置](../src/agent_runtime_toolkits/edge/native.py)和 [SDK 驱动](../src/agent_runtime_toolkits/edge/dsh.mjs)，不回退到其他 profile。

仅 DSH 固定使用 `sdk-minimal` 和 `high`。SDK 显式传入 `reasoningEffort`，临时模型配置只声明 `high`。网关转发前检查 `reasoning_effort=high`，DeepSeek 和 BigModel 路由还要求 `thinking.type=enabled`。不满足时拒绝转发。固定 SSE 只模拟交互，真实端点是否接受并执行该设置还需实际验证。比较不同 Harness 时应单列思考配置、模型等待和 token 用量。

## v7 调用与采集

在 [workloads](../src/agent_runtime_toolkits/workloads/) 实现适配器并登记 REGISTRY。catalog 只枚举任务，原生依赖延迟到独立 worker 中导入。Session 公开 prompt、description、step 和 finalize。通用 workload 工具的 action 为字符串，视觉任务使用命令，其余适配器使用包含 name 和 arguments 的 JSON。不得把隐藏答案、用户侧指令或专家动作放入提示。


A 的 [启动器](../src/agent_runtime_toolkits/remote/client.py) 只读取 Harness 及运行所需工具。B 独立加载 Workload。两者使用不同的临时 HOME 和最小环境。网关保留模型实际看到的工具定义。新增适配器必须在客户端初始化时限制外部操作，并记录仍可见的原生工具。

第一阶段由 Gateway 记录模型请求、响应、耗时和用量，结合 Workload 回执关联工具调用与反馈。A 端保留整体资源采样。SDK 仅用于运行 Harness，不订阅内部事件、不包装方法、不解析会话或运行日志。OpenHands 丢弃流式增量以保持流式调用。上下文压缩事件、GC、内存分配和函数级分析留待后续阶段。

密钥、部署、控制组和费用规则见[运行指南](edge-matrix.md)。
