# 公开任务候选

采用 Harbor Hub 的 [Terminal-Bench 2](https://hub.harborframework.com/orgs/terminal-bench/datasets/terminal-bench-2/latest/tasks) 作为初始来源。2026-12-06 核对 Git 上游的提交 `2fd12b88aafdd04a52c298e3940bcb189f9766d6`，两项均有任务定义、环境、原始验证器和参考解。WSL2 下两项均通过原始评分与断网评分，三套 Harness 的任务资格仍待实测。

| 任务 | 用途 | 入选前验证 |
| --- | --- | --- |
| [log-summary-date-ranges](https://github.com/harbor-framework/terminal-bench-2/tree/2fd12b88aafdd04a52c298e3940bcb189f9766d6/log-summary-date-ranges) | 固定日志与日期范围处理。 | 构建时运行确定性日志生成器。Git 目录树 `5ede3a7233c599672ed632f4ecd1f7cc9ea28139`。Docker 标签 `alexgshaw/log-summary-date-ranges:20251031`，清单摘要 `sha256:cbeb6ba905c2fec294f16cd5e16e3ea7f2e04d38ac2484d51a11de262aa7dc51`。 |
| [multi-source-data-merger](https://github.com/harbor-framework/terminal-bench-2/tree/2fd12b88aafdd04a52c298e3940bcb189f9766d6/multi-source-data-merger) | JSON、CSV 与 Parquet 的结构转换及数据归并。 | 任务源码包含三份固定输入。Git 目录树 `c367ccf88eb5368c4b92d64e23fb1b8f4c97e48f`。Docker 标签 `alexgshaw/multi-source-data-merger:20251031`，已核对 amd64 清单摘要 `sha256:8b32782078ff7383a1b4e5d3cecca8ce287e30f50bb4c0e5db009a18064e666e`。 |

共同准入条件为验证器判定可重跑、模型以外的外部依赖可固定、CPU 环境可执行、按所选环境预算可运行。缺少 ARM64 镜像、依赖外部数据或无法保持初始状态时记录预检证据和处理结果。

两份 workload 镜像已缓存并核对摘要。原始验证入口会执行 apt、下载 uv 并解析依赖。`harbor/public/prepare.py` 使用同一份哈希锁和 12 个已归档 wheel 建立独立评分镜像，原样复用上游 `test_outputs.py`。Harbor 将声明的输出文件传入验证容器，容器只启用 `lo`。两项参考解在原始评分和断网评分均得 1.0，无输出对照均得 0。多源合并的上游评分使用 Python 3.13.5，断网评分统一用定版镜像的 Python 3.13.7。运行索引见 [实施进度](../docs/progress.md)。 [Harbor 独立验证环境](https://docs.harborframework.com/tasks/separate-verifier)
