# 单独评分

从项目根目录运行 `.venv/bin/python scoring/score.py`。参数可以是一个或多个已封存的运行目录、实验目录或批次目录。无需搬运 `workspaces/`，无需启动 Harness 或请求模型。只对可信来源的归档执行评分，部分测试会在一次性容器中运行提交的代码。

```bash
exp=/mnt/d/edge_download/res/tb21-vm7-all
# 单次或多次，按参数顺序
.venv/bin/python scoring/score.py "$exp"/20261217t062653z-* "$exp"/20261217t062452z-*
# 整个实验，只看直接子目录的 manifest.json，按目录名排序
.venv/bin/python scoring/score.py "$exp"
# 一个批次，按 attempts.jsonl 顺序，包含预热
.venv/bin/python scoring/score.py "$exp/batches/$batch_id"
```

原归档和批次日志保持不变。对 `<数据根>/<实验>/<run_id>`，每次评分在 `<数据根>/scores/<实验>/<run_id>/<score_id>/` 新建报告。上例的数据根是 `/mnt/d/edge_download/res`。标准输出每次尝试一行 JSON，可重定向到文件。重复执行会产生新评分，按本次输出的 `score_id` 查找 `report.json`。

| 退出码 | 状态 | 含义 |
| --- | --- | --- |
| 0 | `passed` | 全部通过，reward 为 1 |
| 1 | `failed` | 至少一份答案未通过，未通过的 reward 为 0 |
| 2 | `unsupported`、`not_saved` 或 `error` | 至少一份未能评分，该份无 reward。看终端错误、`scorer.log` 和 `pytest.log` |

## Terminal-Bench 2.1 首批 20 题

默认题库根目录是项目旁的 `../workloads/terminal-bench-2.1`。换位置后用 `--tb21-root` 指定包含 `terminal-bench-2-1/` 的目录。评分只从该题库加载原题测试，按数据集、题号和提交类型分发。归档的 `scorer` 字段仅记录运行时信息。

```bash
.venv/bin/python scoring/score.py --tb21-root /data/terminal-bench-2.1 "$exp"
```

### 初始化镜像

先准备本地任务镜像。在 WSL / Linux 中执行一次下列命令，构建阶段下载测试依赖。已有基础镜像可跳过第一条。只跑部分题目时可缩短循环中的列表。

```bash
docker build --pull=false -t agent-runtime-toolkits/tb21-log-verifier:1 benchmarks/tb21
for target in merger gcc corewars vim terminal sampler cython; do
  docker build --pull=false --target "$target" -f benchmarks/tb21/workspace.Dockerfile \
    -t "agent-runtime-toolkits/tb21-$target-verifier:1" benchmarks/tb21 || break
done
```

| 镜像目标 | 题号 |
| --- | --- |
| 基础镜像 `log` | `log-summary-date-ranges`、`regex-log`、`fix-git`、`cobol-modernization`、`gcode-to-text`、`cancel-async-tasks`、`sqlite-db-truncate`、`chess-best-move`、`constraints-scheduling`、`schemelike-metacircular-eval` |
| `merger` | `multi-source-data-merger` |
| `gcc` | `polyglot-c-py`、`circuit-fibsqrt`、`write-compressor` |
| `corewars` | `build-pmars`、`winning-avg-corewars` |
| `vim` | `large-scale-text-editing` |
| `terminal` | `headless-terminal` |
| `sampler` | `adaptive-rejection-sampler` |
| `cython` | `build-cython-ext` |

### 评分范围

- 日志汇总题读取 `submission/summary.csv`，长度为零或超过 64 KiB 得零分。其他题读取 `submission/app.tar`，仅在断网容器内恢复 `/app`。缺少归档文件或解包失败没有分数。使用 `score.py` 时，已归档运行的前置检查失败也会保存错误报告，列出缺少的文件。提交完整但答案文件缺失时由原题测试判定。
- `build-pmars` 还需 `local-bin.tar` 里的安装结果。评分前删除评分镜像自带的 pmars。`headless-terminal` 和 `build-cython-ext` 还需 `site-packages.tar`，用于恢复全局 Python 包。缺少这些文件的存量归档无法完整评分。
- 执行题库的 `tests/test_outputs.py`。镜像预装原题验证依赖，评分期间禁止联网和拉取镜像。异步题复制原题的 `test.py`，大文本题清除 CSV 并重新生成输入，Cython 题从镜像内的 pyknotid 0.5.3 副本克隆上游测试。评分器提供 R、GCC、Vim 等工具，不能据此证明 Agent 在原容器执行过哪些安装操作。
- 工作区评分按题库的 `verifier.timeout_sec` 限时，保存 `pytest.log` 和 `ctrf.json`，核对测试数量、结果和进程退出码。只评估归档中保存的提交，不复原容器其他系统状态。日志题的明细在 `logs/ctrf.json`。

本地验证使用临时归档和原题测试，不调用模型。

```bash
ART_TEST_TB21_DOCKER=1 ART_TEST_TB21_WORKSPACE=1 \
  .venv/bin/python -m unittest discover -s tests -p 'test_tb21*.py' -v
```

## SWE-bench Lite

统一入口默认使用项目旁的 `../workloads/swe-bench-lite/.venv-lite/bin/python`，可用 `--lite-python` 指定解释器。使用安装了 PyArrow 和 `swebench==4.1.0` 的数据集环境。脚本根据本地测试集中的任务 ID 生成测试脚本，在本地干净镜像中应用提交并执行测试，读取 `FAIL_TO_PASS` 和 `PASS_TO_PASS` 结果。评分容器断网，测试上限 600 秒。迁移数据时用 `--parquet` 指定测试集路径。

```bash
../workloads/swe-bench-lite/.venv-lite/bin/python scoring/swe_lite.py "$run"
```
