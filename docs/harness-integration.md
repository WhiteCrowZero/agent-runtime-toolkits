# Harness 和 Workload 接入

## 当前边界

工具集只包含桥接和采集代码。外部目录为 `<lab>/harnesses/<标识>` 和 `<lab>/workloads/<标识>`，ALFWorld 视觉项目位于 `workloads/alfworld/visual`。外部项目自行准备依赖。禁止在适配器中执行安装、改写外部配置或修改上游源码。

| 入口 | 启动方式与工具 |
| --- | --- |
| Pi Coding | Node + tsx 导入 Pi SDK，使用自定义 workload 工具和内存会话 |
| OpenHands SDK | 外部项目 .venv 运行 bridge.py，注册原生 ToolExecutor，启用流式 condenser |
| DeepSeek Harness | dsh.mjs 启动原生 SDK 客户端及 sdk-minimal 子进程，两者都在 Harness 组。使用临时配置绑定本地模型路由和 MCP，禁用 shell、终端和文件工具，保留 compaction-basic |
| Oh My Pi | 使用 Bun 和自定义工具，关闭扩展发现 |
| ZeroClaw | REPL 与临时 MCP 配置，选用原生上下文压缩 |
| PicoClaw | Gateway 与 MCP。测试输入由观察侧 WebSocket 客户端发送，客户端不计入 Go Gateway 的资源组 |

DSH 需要已构建的 `apps/cli/lib/bin.js` 和 `packages/sdk/client/lib/index.js`。使用[原生配置](../src/agent_runtime_toolkits/edge/native.py)和 [SDK 驱动](../src/agent_runtime_toolkits/edge/dsh.mjs)，不回退到其他 profile。

## 调用流程

1. [worker.py](../src/agent_runtime_toolkits/edge/worker.py) 在 Workload 自身的 Python 中按需加载环境，向父进程报告任务和允许的操作。标准输出只传输协议行，库日志写入 workload.log，退出时关闭模拟器。
2. [runner.py](../src/agent_runtime_toolkits/edge/runner.py) 为每题创建临时 HOME 和回环服务。桥接只获得本地路由和占位密钥。真实上游凭据留在主控。
3. Harness 原生循环接收提示并选择工具。网关核对模型返回的工具名和调用 ID，由工作进程执行约定操作。下一轮上下文必须能关联返回的凭据标记。未得到有效回执的调用不能计为成功。
4. 新增适配时同步更新注册表、矩阵断言和运行说明。检查失败清理、独立分组、流式请求、重试与重复派发防护。记录任何更改原生行为的设置。

## 模型配置

仅在明确选择 `--live` 时读取根目录 `.env`。首次配置可用 `cp -n .env.example .env`。设置 `MODEL_PROTOCOL`、`MODEL_NAME` 和 `MODEL_API_KEY_ENV` 指向的密钥变量。支持 `openai`、`deepseek`、`bigmodel` 的默认地址或 `MODEL_BASE_URL` 指定的兼容网关。自定义地址填 API 基础路径，裸域名会补上 `/v1`。不要填写完整请求端点或在 URL 中附带凭据。

实际模型服务须支持 Chat Completions、工具调用和 SSE。两项每百万 token 价格应按实际费率一起填写。未知模型采用估价，费用保护存在延迟，实际费用以服务商账单为准。详见[运行指南](edge-matrix.md)。
