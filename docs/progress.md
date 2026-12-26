# 实施进度和验证记录

## 2026-12-26 · 双机混合冒烟

[启动指南](双机真实采集启动.md)使用两份独立的 10 题清单。WSL 中通过 `scripts/vm_pair.py` 核对路由、密钥与目录，并用原生 `Host.start` 的预览分支 预览真实和固定响应计划。每台 Pi 10 项、全六个 Harness 60 项，阻塞 0 项，跨清单共 20 个不同的任务。未在 VM 上启动新版批次，未请求真实模型。

另用 WSL 的两个原生 ALFWorld Worker 检查隔离。各完成 10 次移动和取图，关闭一路后另一路继续完成 10 次移动。仅验证 B 端实例隔离，未测 A 端性能干扰。此前正式批次的归档和续跑情况见[12 月 26 日复核](experiment_reports/真实批量采集复核-1226.md)。

## 2026-12-24 · 默认独立启动与执行计时

Windows SSH 连接 VM。B 端以 xvfb-run -a .venv/bin/art serve --config configs/smoke.toml 启动，使用 Windows 转发和固定 SSE。初次用户委派缺 io.stat，中断该诊断批次。临时系统服务委派 CPU、内存、pids 和 io 后，isolated-full-1224 的六个 Harness × 三个 Workload 共 18 项均完成，独立 PID 和 cgroup 各 18 个。evaluate --missing-only 复用 6 项、补评 12 项，edge-report --require-grid --require-cgroup 复核执行、归档、采集及评分各 18 项。

VM 入口 sh scripts/vm_edge.sh --config configs/smoke.toml --workload simuhome --harness zeroclaw openhands --timeout 0.5 --output isolated-timeout-1224 验证超时接续。OpenHands 启动 10.87 秒后执行超时，58 个资源样本保留，缺模型轨迹，下一题 ZeroClaw 成功。仅验证固定响应链路，未做真实模型全量或 5% 采集开销验收。

## 2026-12-24 · 本地文件隔离与 Viewer 回归

- A 端启用 bubblewrap，分离常驻采集目录和 HOME。两端同步代码并另开批次。详见[部署指南](edge-matrix.md)和[接入指南](harness-integration.md)。未部署 VM，未运行付费模型。
- `ART_REMOTE_HTTP_TEST=1 .venv/bin/python -m unittest discover -s tests` 共 209 项，203 通过，6 跳过。临时 local_http 配置和定制固定 SSE 运行 `.venv/bin/art edge --config <临时清单> --diagnostic-root-pid --output <新批次> --timeout 45 --lifecycle resident`，再以 isolated 另跑一批。六个 Harness 各两题，两批 24 项完成。核对了五个 Harness 的 Shell 写入和文件回读，PicoClaw 四次长结果回读含对应回执。单题服务日志有客户端断开记录。诊断模式缺少 cgroup 采样，不能判断正式测量资格。
- WSL 本机以相同临时 HOME、空 SDK 和 `/bin/true` 交替比较普通启动和隔离启动。2 对预热后 20 对，包含命令构造、启动和退出，墙钟中位数分别 0.65 和 7.42 ms，配对差中位数 6.84 ms。未测实际设备常驻内存、稳态 I/O 或采集器扰动。
- 在 runtime-viewer 执行 `python3 build.py`、`node test-viewer.cjs`、`python3 -m unittest test_pack`。浏览器导入第五轮 SimuHome 60 条实际记录，核对 7 个进程、断点、单题增量和 B 端时间线。旧归档保留原值。

## 2026-12-23 · 原生本地工具和 PicoClaw 转存回读

六个 Harness 放开原生本地工具，PicoClaw 恢复上游内联上限。两端需同步工具集代码，重启服务并另开批次。见[接入指南](harness-integration.md)。

- 本地临时 `local_http` 清单和定制固定 SSE 在 SimuHome 的 `qt3_feasible_seed_1` 验证了六个 Harness 的 Shell 写入、原生读文件与 Workload 调用。PicoClaw 的 `get_home_state` 返回 30,207 字符，转存后按固定指令执行 `read_file`，后续模型输入中的观测与回执均与 Workload 记录一致。另一次连续重复字符测试触发了 PicoClaw 原生大段类 Base64 内容过滤，回读可能仍被省略。
- `art edge-report --details` 复核最后一批，6 项执行完成，6 项归档有效。使用 `--diagnostic-root-pid`，未做正式 cgroup 测量、评分或真实模型实验。固定调用无法验证模型能否主动回读。
- `ART_REMOTE_HTTP_TEST=1 .venv/bin/python -m unittest discover -s tests` 共 197 项，191 项通过、6 项跳过。虚拟机仅只读检查，未部署。

## 2026-12-22 · τ² Telecom Solo 本地接入与验证

`tau2-bench` 切换到英文 `telecom_solo_base`，选用 114 道工单。由外部 Harness 操作原生 Solo 工具，离线严格回放环境断言和动作检查，无用户模型和 Judge。详见[选题范围](experiment-method.md)和[运行命令](edge-matrix.md#单独运行-τ²-telecom-solo)。

- 本地 `art edge --plan-only` 预检六个 Harness 共 684 项，阻塞 0 项。两道工单分别覆盖两种奖励依据，用临时 `local_http` 配置、固定 SSE 和 `--diagnostic-root-pid` 各跑六个 Harness。`art evaluate --missing-only --aggregate` 和 `art edge-report --details` 核对 12 项执行、归档、评分和分组汇总。固定动作只查询网络状态随后结束，均为 0 分。未使用正式 cgroup 采样，不能用于性能比较。
- 在 τ² 虚拟环境中逐题回放，固定查询后结束的 114 题均得 0 分，上游参考动作的 114 题均得 1 分，496 个预期写操作全部匹配。两组均跳过数据库比较。参考动作仅用于验证评分，未提供给 Harness。
- `ART_REMOTE_HTTP_TEST=1 .venv/bin/python -m unittest discover -s tests` 共 177 项，171 项通过、6 项跳过。未运行付费模型或虚拟机实验。

## 2026-12-22 · 受控对比组，待运行验证

当时的四份清单共用 [controlled.toml](../configs/controlled.toml)，统一六个 Harness 的上下文、决策预算和模型生成参数。ALFWorld 固定为当前单帧和原生文本历史，保存原始观测，环境限 50 步。加入依赖预检、边缘端单帧转发、网关检查和归档复核。未运行回归测试或模型实验，尚未确认端点参数兼容性、六个 Harness 的实际表现及新增观察开销。

## 2026-12-21 · Edge v7 原生评分接入，待验收

已改动原生清单、会话、归档、独立评分和报告接口。三个适配器的具体入口见[数据契约](data-contract.md)，使用方式及模型配置见[运行指南](edge-matrix.md)。六个 Harness 均已接入首帧和 MCP 工具返回图像。Pi 使用项目适配，其余使用原生 MCP 客户端。第一阶段模型采集统一走 Gateway。τ² 范围为英文文本。无旧版兼容路径。

此次收尾仅静态核对代码，未追加测试或实验。A01–A03、N01–N05 均未验证，未生成评分样例或差异报告。Runtime Viewer 未改动，V01–V08 未执行。采集完整性与开销均待验证。

v5、v6 的运行记录可查阅 Git 历史，旧归档需使用对应版本复核。
