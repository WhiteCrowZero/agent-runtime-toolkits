# Harness 和 Workload 接入

## 常驻模式

Pi、Oh My Pi 复用 SDK 进程，逐题创建和释放 AgentSession。OpenHands 逐题创建 Agent 和 Conversation，结束调用 close。DSH 启动一次，逐题调用不带 sessionId 的 run。PicoClaw 保留 Gateway，每题用 run_id 建立新 WebSocket 会话，收到最终回复后关闭连接。ZeroClaw 以 REPL 提示符估计边界，每题后发送 /new 并确认清空，再等待下一题。

仅约束会话边界，不修改框架核心、缓存、内部记忆策略、DSH 的旧对象保留或 PicoClaw 的异步摘要。常驻状态下 A 的本地入口固定，按当前租约绑定 B 的单题模型和 MCP 路径。请求开始时固定该题路由及图像状态，题间关闭转发。原生后台在下一题新发起的请求无法仅凭固定入口判定其来源。

## 当前边界

工具集只包含桥接和采集代码。外部目录为 `<lab>/harnesses/<标识>` 和 `<lab>/workloads/<标识>`，ALFWorld 视觉项目位于 `workloads/alfworld/visual`。外部项目自行准备依赖。禁止在适配器中执行安装、改写外部配置或修改上游源码。

六个 Harness 统一通过模型 Gateway 调用模型，通过 MCP 调用分配给当前任务的 Workload。ALFWorld 统一使用[单帧转发进程](../src/agent_runtime_toolkits/remote/frame_bridge.py)。A 接收首帧和后续 MCP 图片块，转发进程只保留最新一张。原生会话收到任务、动作和工具文本，原生文本压缩和推理历史继续生效。发往 B 的每次视觉决策附加当前 PNG。下表第三列为通用驱动的原生图像入口，ALFWorld 不再通过这些入口向会话写入图片。

| Harness | MCP 客户端 | 通用图像入口 |
| --- | --- | --- |
| Pi | 项目轻量适配，向 SDK 注册 workload 工具 | prompt 的 images 参数 |
| Oh My Pi | 原生 MCPManager | prompt 的 images 参数 |
| OpenHands | 原生 Agent 的 mcp_config | 消息中的 ImageContent |
| DSH | 原生 dsh-mcp-client | run 的文本和图片内容块 |
| ZeroClaw | 原生 HTTP MCP | REPL 的 IMAGE 标记 |
| PicoClaw | 原生 MCP | WebSocket 输入消息的 media 字段，输入驱动留在观察组 |

PicoClaw 通过网关访问模型时，DeepSeek 协议同时设置 `deepseek/` 模型前缀和 `agents.defaults.provider=deepseek`，确保流式工具轮回传 `reasoning_content`。模型地址仍为题目专属网关，其他协议沿用 OpenAI 兼容配置。

工具包的启动适配器在 Pi、Oh My Pi、DSH 和独立模式 OpenHands 读取启动参数后立即移除临时 `bridge.json`。其余入口不生成此文件。原生工具、模型配置和 MCP 配置仍由原有接口使用。若本地工具读回原生配置，B 端 Gateway 在转发和记录之前只遮盖工具结果文本中本次运行的模型及工具路由令牌，记录 `tool_route_redacted=true`。控制凭证或其他位置仍含令牌时拒绝转发。

A 端的 [启动隔离](../src/agent_runtime_toolkits/edge/sandbox.py) 在每次启动 Harness 时建立独立挂载、PID 和 IPC 命名空间。原生 Shell 和读写工具继承这个范围。只读提供系统运行库、必要配置、桥接脚本、当前 SDK 或编译出的网关程序。可写范围包括私有 HOME 和临时文件系统。控制密钥、外部题库、其他 SDK、归档和采集器工作目录不在常规挂载范围。PicoClaw 输入驱动单独隔离，与网关共享该 HOME。常驻期间不清除原生记忆、转存文件或页缓存。需要逐题重建 HOME 时用 `--lifecycle isolated`。该机制没有限制网络访问。

六个 Harness 在 A 端使用原生本地工具。Pi 激活会话已注册的所有工具。Oh My Pi 允许自动批准，关闭把工具挂在 Bash 命令下的展示方式，使 MCP 和本地工具同时以独立名称出现。OpenHands 加载 SDK 默认工具集。DSH 保留平台 Shell，在 `sdk-minimal` 启用文件读写、编辑和图片读取。ZeroClaw 使用 `full`，允许全部命令并关闭高风险命令拦截。PicoClaw 沿用原生工具开关。

PicoClaw 的 `tools.mcp.max_inline_text_chars` 由上游决定，当前安装版本默认 16,384 字符。长文本会转存，模型可调用 `read_file` 读取。后续请求中出现回执时再关联反馈。旧批次中曾禁用文件读取或覆盖上限为 65,536 字符。

PicoClaw 驱动在当前会话的 `message.create` 或 `message.update` 中识别带 `usage` 或 `context_usage` 的非空最终回复，忽略思考、工具调用和占位消息。收到原生 `Error processing message:` 失败消息时以退出码 1 结束，无需等待用量字段或空闲超时。收到原生 `max_tool_iterations` 耗尽提示时以退出码 2 结束，按执行失败处理。健康检查等待上限为 60 秒。独立运行时驱动连续 600 秒没有非空文本消息会以 124 退出。远程实验统一使用模型和工具进展计时，见部署与运行指南。

DSH 需要已构建的 `apps/cli/lib/bin.js` 和 `packages/sdk/client/lib/index.js`。使用[原生配置](../src/agent_runtime_toolkits/edge/native.py)和 [SDK 驱动](../src/agent_runtime_toolkits/edge/dsh.mjs)，不回退到其他 profile。

DSH 使用 `sdk-minimal`。SDK 显式传入 `reasoningEffort`，临时模型配置声明所选强度。受控组将六个 Harness 的推理强度统一为公共设置，默认 `high`。网关转发前检查 DSH 推理配置，DeepSeek 和 BigModel 路由还要求 `thinking.type=enabled`。不满足时拒绝转发。固定 SSE 只模拟交互，真实端点是否接受并执行该设置还需实际验证。比较不同 Harness 时应单列思考配置、模型等待和 token 用量。

## v7 调用与采集

在 [workloads](../src/agent_runtime_toolkits/workloads/) 实现适配器并登记 REGISTRY。catalog 只枚举任务，原生依赖延迟到独立 worker 中导入。Session 公开 prompt、description、step 和 finalize。通用 workload 工具的 action 为字符串，视觉任务使用命令，其余适配器使用包含 name 和 arguments 的 JSON。不得把隐藏答案、用户侧指令或专家动作放入提示。


A 的 [启动器](../src/agent_runtime_toolkits/remote/client.py) 只读取 Harness 及运行所需工具。B 独立加载 Workload。两者使用不同的临时 HOME 和最小环境。网关保留模型实际看到的工具定义。新增适配器保留框架本地工具，业务动作仍通过当前任务的 MCP 入口执行。

第一阶段由 Gateway 记录模型请求、响应、耗时和用量，结合 Workload 回执关联工具调用与反馈。A 端保留整体资源采样。SDK 仅用于运行 Harness，不订阅内部事件、不包装方法、不解析会话或运行日志。OpenHands 丢弃流式增量以保持流式调用。上下文压缩事件、GC、内存分配和函数级分析留待后续阶段。

密钥、部署、控制组和费用规则见[运行指南](edge-matrix.md)。

## 迭代与重试

[公共配置](../configs/controlled.toml)的窗口及输出上限分别写入 Pi 和 Oh My Pi 模型、DSH provider 模型、OpenHands LLM、ZeroClaw 自定义 provider 和 PicoClaw Agent defaults。OpenHands 的 `max_iteration_per_run`、ZeroClaw 的 `runtime_profiles.edge.max_tool_iterations` 和 PicoClaw 的 `agents.defaults.max_tool_iterations` 使用同一设置，默认 999。六者另在 Gateway 统一按逻辑决策轮数限制，Pi、Oh My Pi 和 DSH 无需修改上游主循环。原生防循环、环境结束和主动回答均可更早终止。

Gateway 统一输出上限、温度、top_p、推理和流式用量选项，清除不同 SDK 注入的采样及缓存路由覆盖。保留 Harness 提交的工具列表及 `tool_choice`。用户模拟器和离线评分器仍走原生协议。

ZeroClaw 原生 MCP 客户端截短长描述后，Gateway 在发送前用当前会话的完整工具定义恢复 `edge__workload` 描述，保留来源标签。归档记录恢复后的模型输入。

Pi 和 Oh My Pi 的接入关闭了自动重试或将次数设为零，DSH provider 的 `maxRetries=0`，OpenHands 的 `num_retries=1` 计入首次尝试。ZeroClaw 的 provider_retries 和 PicoClaw 的 MaxLLMRetries 上游默认均为 2。真实请求由 Gateway 统一总计最多尝试 3 次（首次加两次重试），耗尽后本题不再转发，避免叠加 SDK 重试。每次尝试独立记录，共用 turn_id。已开始下发的回复不在网关重放。

## τ² Telecom Solo

工单和 Solo 策略随初始提示发送，运营商侧和设备侧工具通过同一个 `workload` 接口暴露。每次传入一个 JSON 字符串动作，例如 `{"name":"check_network_status"}`，最后调用 `{"name":"done"}` 触发原生 `agent_stop`。Gateway 直接转发文本和工具增量，不再把普通回答或 OpenHands 的 `finish` 转成客服消息。环境尚未终止时提前退出记为 `agent_exit`。固定 SSE 常规批次先查询再结束，校准组保留单次工具交互。

### DeepSeek 工具轮与慢启动

OpenHands 和 Oh My Pi 按计划中的 DeepSeek 协议显式启用推理内容回传，避免别名或本地 Gateway 地址导致 SDK 漏掉工具轮的 reasoning_content。Oh My Pi 使用 MCPManager 的 startupTimeoutMs=0 等待首次连接完成，保留原生连接超时。默认 250 ms 的界面发现窗口可能返回尚未加载完的工具列表。
