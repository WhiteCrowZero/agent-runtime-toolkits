# Edge 实验数据契约 v7

`plan.json` 冻结部署方式、任务顺序、批次 ID、task_set、seed、trial、题目标识和输入文件可用性、模型、路径、采集档、控制组和超时。每次尝试用独立 run_id。批次分母来自计划。活动索引为 `batch.jsonl`，固定和真实模式续跑均保留原批次 ID 与历史尝试。每次启动使用独立派发会话，派发上限不改变计划。归档已封存但索引追加中断时，从 manifest.json 和 result.json 恢复，修复前备份非空原索引。v7 单独复核一批，不混算固定与真实模式。

`plan.json` 的 `mcp_clients` 记录每个 Harness 的客户端类型。Pi 为 `adapter`，其余五个为 `native`。

受控组在 `plan.json` 和 `config.resolved.json` 冻结 `comparison`。计划中 `max_tool_iterations` 记录六个所选 Harness 的统一上限。每条 Agent 请求的 `decision` 从 1 计数，同一决策的多次尝试共用编号。辅助摘要不占编号。`received_bytes` 是 Gateway 从 A 收到的请求体大小，`request_bytes` 和 `input` 对应统一参数后的上游请求。超限或图像不符时，可见 `iteration_limit`、`decision_limit`、`context_budget_exceeded`、`output_budget_exceeded` 或 `visual_mismatch`。

选择 DSH 时，`plan.json` 的 `dsh` 字段冻结 `profile=sdk-minimal`、`reasoning_effort`（默认 high）和 `thinking_format`。后者按 DeepSeek、BigModel、OpenAI 协议分别取 `deepseek`、`zai`、`openai`，固定 SSE 使用 `openai`。启用网关采集时，可从单题 `requests.jsonl` 的 `input` 复核发送参数。

| 相对单题目录的路径 | 用途 |
| --- | --- |
| `manifest.json`、`result.json` | v7 版本、run 标识、文件路径、执行与采集状态。清单只记录路径，不校验文件内容 |
| `environment.json`、`config.resolved.json` | A/B 的主机名、boot_id、内核和时钟对、配置、场景、路由模式。完整配置见批次计划 |
| `instances/<h>/resources/light.jsonl` | A 单调纳秒、序号、实际读取时长、cpu_us、user_us、system_us、memory_bytes |
| `instances/<h>/resources/processes.jsonl` | 组及观察组原始内核计数，PID 与启动 tick、线程、上下文切换、RSS/PSS/USS、进程 I/O、缺失项及 smaps 读取耗时 |
| `instances/<h>/resources/seconds.jsonl` | 以首个 A 快速点为起点的秒窗，记录点数、覆盖时长、时间加权内存、采样最大值和按时长分摊的 CPU 估值。超过两倍周期的空档不补点 |
| `instances/<h>/trace/links.jsonl` | 模型请求 ID → tool_call_id → invocation_id → receipt → 下一次请求 |
| `observer/meter.json`、`observer/control.jsonl` | A 分组及起止计数、退出状态、版本、采样器和控制请求 |
| `system.jsonl`、`remote/system.jsonl` | A 整机原始内核源和 B 可选整机背景。两端时钟、设备、归属独立 |
| `requests.jsonl` | B 应用层请求字节、模型输入、可见输出、工具参数、状态、首末增量、用量来源、估价、连接复用及错误。时间表示网关读写。缺用量不等于免费 |
| `tools.jsonl`、`remote/network.jsonl` | B 的调用、动作、结果、回执，工具 HTTP 及证据上传的应用层字节。整机网卡流量不能当作 Harness 字节 |

`execution_status` 按原生进程、模型交互和环境协议判定。无工具回答或一次工具报错不会自动判整题失败。`collection_status`、`collection_complete` 和 `collection_issues` 表示采集质量。报告另列归档校验、评分、开销与正式测量资格。

## ALFWorld 图片归档

新的 `alfworld_observation` 冻结单帧、原生文本历史和 50 步环境上限。`tools.jsonl` 的 `frame_step` 是工具执行顺序。转发进程以该序号阻止旧回执覆盖新图。每条视觉决策的 `frame_receipt` 指向生成当前帧的工具回执，首帧为 null。归档复核根据工具完成顺序、回执和 `image_ref` 检查每轮是否只有一张当前图。辅助文本摘要不带图。

服务端在单题结束、采样停止并完成反馈关联后，将首帧和后续 PNG 原样写入单题目录的 `media/frame_000000.png` 等文件。文件按首次出现顺序编号，内容相同的画面共用文件。`result.json` 的 `png_count` 表示文件数。请求中的图片出现次数和顺序仍由每条消息的内容块表示。

- 模型消息保留 `type=image_url` 和 `image_url.detail` 等选项，原 `image_url.url` 改为 `image_url.image_ref`。
- 工具、任务及轨迹中的 MCP 图像保留 `type=image`，原 `data` 改为 `image_ref`。原生输入中若包含同类图片也采用相同规则。
- `image_ref` 始终相对单题根目录。其同级字段 `mimeType` 为 `image/png`，`encoded_bytes` 为原 Base64 字符串字节数，不含 Data URL 前缀。引用文件列入清单。旧版内嵌图片归档可继续复核。

模型和工具在运行时仍传输原始内容。流量、用量、时间和回执取自运行记录，不能使用归档后的 JSON 或 PNG 大小推算。

## 原生评测输入与独立评分

`workload/task.json` 保存任务标识、展示给 Agent 的题面和可用的初始图像。`episode.json` 保存动作、回答和终结窗口。`requests.jsonl` 在该子目录内单独记录用户模拟器的可观测请求。受限的 `native/input.json` 包含上游重放输入或在线评测原件。`evaluation-input.json` 使用 schema 1，记录 mode、judge、文件路径、原生入口、身份和阻塞原因。执行失败时仍保留可获取的证据。

评分位于 `scores/<batch_id>/<run_id>/<evaluation_id>/`。评分进程在单个运行目录加文件锁，创建隐藏尝试目录，写入来源和尝试记录后调用评测器。所有文件完成后原子改名发布。只读时从正式目录重建索引。评分分组使用按键排序的评测配置 JSON。

| 评分文件 | schema 1 内容 |
|---|---|
| source.json | batch_id、case_id、run_id、reference、题目、trial、seed |
| report.json | 来源、evaluation_id、evaluator、group、开始和完成时间、评测状态、错误、native_metrics、evaluation_cost |
| native/result.json | 原生结果，含适用分项、原生 ops 和解释 |
| metrics.schema.json | 仅描述字段，source 是报告内的 JSON Pointer，aggregation 为 native_only |
| manifest.json | 除清单本身外的文件路径 |

合法的 `false`、`0`、部分得分和空值原样保留。评分 completed 表示评测器返回可用结果。上游识别的错误哨兵保留在失败报告。模式不支持、缺凭据、缺输入或无法核验来源标为 blocked，不填默认分。仅在同组内按完成时间和 evaluation_id 取最近有效报告，跨组需指定。汇总保存在 `_aggregate/<evaluation_id>`，以有序的运行、评分、trial 关联，不复制到单题。

模型评分继承批次模式。真实模式使用 Agent 的模型、地址和凭据，评分标记 `judge.self_judging = true`。模拟评测器标记 `type = fixture` 和 `judge.simulated = true`，固定判定不代表任务成绩。规则判定和环境计分不受模型切换影响。

### LLM 判分和人工抽查

`requires_llm_judge` 来自冻结的题目规则 `scene.judge`，随新批次写入 `batch.jsonl` 和 `result.json`。复核旧版 v7 批次时按计划恢复。运行后的 `evaluation-input.json` 中 `judge` 表示这次评分准备走的分支，可能因提前结束而改变。

`edge-report` 的 `llm_judge_tasks` 按 Workload 和任务 ID 去重，`llm_judge_cases` 按计划项计数。`llm_judge_decisions` 是可抽查的真实判定项数，每项标记 `llm_judge_decision`。证据包括 SimuHome 三张有效选票、τ² 非空自然语言断言判定或语义检查依据、AssetOpsBench 模型评分细项。一次运行多张票只计一项。该标记不能用来推算模型请求量或费用。

### 上游入口

- ALFWorld 在关闭 Thor 前保存每步 get_results，使用记录序列调用 evaluate_vision_dagger，保留 res_points、res_gcs、res_steps 及官方平均值。环境结束后不可重新取状态。
- SimuHome 通过注册表指定 evaluate。qt2 和 qt4 的 feasible 使用活动 client，其他分支冻结 episode、终态、工具与策略产物。原生 aggregate_results_for_dir 按组汇总。
- τ² 将外部动作交给文本 Orchestrator，保存 Task、SimulationRun、TextRunConfig。离线 evaluate_simulation 使用 ALL、strict_replay 和原生 communicate_scoring。分域使用 compute_metrics，不生成官方多语言 benchmark frame 成绩。
- AssetOpsBench 由 load_scenarios 解析题面与评分方式，规则题用 PersistedTrajectory 调用 Evaluator.evaluate。模型题直接使用 LLMJudgeScorer，真实批次标记 self_judged。两者均核对 ScenarioResult，保留 EvalReport。分组调用 build_report。

## 终止与末轮反馈

新批次的 `result.json`、索引和 `workload/episode.json` 保存 `termination_reason`，详细报告显示终止原因。ALFWorld 的 `step_limit` 代表耗尽环境步数，`environment` 代表环境原生结束，成功看原生 `won` 和评分。自然回答与无回答退出分别标为 `agent_answer` 和 `agent_exit`。环境结束后网关只在本地应答 SDK 的收尾请求，不再转发模型或执行新动作，不伪造模型用量。

`tools.jsonl` 和 `links.jsonl` 中的 `feedback_status` 为 `linked`、`no_next_request` 或 `missing`。最后一次有效 Agent 请求发起的调用已有结果、回执及关联且没有下一轮时，允许 `feedback_request=null`，标记为 `no_next_request`，不计为丢失。存在下一轮时仍检查回执及视觉图片。旧归档复核沿用写入时的规则。

τ² 的 `requests.jsonl` 保留上游原始 `text`、`calls`、`finish_reason`。程序将客服回复转成工具调用时，额外用 `delivered_calls` 关联 MCP 执行回执。推理增量直接发送，文本和工具参数在确认回复类型后发送。分析时可对比上游首内容时间和下发时间。上游请求和响应长度为 `request_bytes` 和 `response_bytes`，网关收到的请求长度为 `received_bytes`，内部重试记零。发生响应转换时用 `delivered_bytes` 记录实际下发长度。

### 执行失败的诊断

新归档在执行失败时向 result.json 和 batch.jsonl 添加 failure_stage 和 failure_reason，保留原 status 和环境 termination_reason。优先报告模型请求错误，如 model / missing_reasoning_content。若驱动又发生空闲超时，native_failure 另记 idle_timeout。原生桥接仅上传允许列表中的固定错误码，不上传原始 stderr、提示词或异常栈作为诊断。无法确认具体原因的进程退出仍以阶段和退出状态为准。

模型请求和工具记录均为空时，只有原生桥接明确报告调用前失败且进程或驱动异常退出，才免除 trace 缺失告警，trace_status 为 not_started。证据不足时记 unconfirmed 并保留告警。资源采样仍独立检查，执行失败不计为任务通过。旧归档保持原有判定。

远程空转到期记为 `idle_timeout`，控制查询连续失败记为 `idle_control_error`。ALFWorld 非校准任务在环境未结束且最后一轮工具调用后无回答退出时记为执行失败。报告可比较数排除执行失败及 ALFWorld 的 `agent_exit`，历史原件不变。可选 Oracle 设置冻结在场景的 `oracle` 内，原生步骤可记录 `thor_action`、`thor_success`、固定错误类别 `thor_error` 和角度回退原因 `horizon_fallback`。
