# 单独评分

在仓库根目录把 `run` 设为已封存的单次运行目录，例如 `run=runs/first-batch/<run_id>`。可从批次的 `attempts.jsonl` 获取引用。以下脚本只读取归档，在 `runs/scores/<experiment_id>/<run_id>/<score_id>/` 写入报告和日志。正常评分会生成带 `reward` 的 `report.json`，脚本异常时检查日志，不把异常当成零分。

## TB2.1 日志题

仅支持 `log-summary-date-ranges`。首次构建评分镜像时需要下载依赖。评分时从提交 tar 流中读取不超过 64 KiB 的普通文件 `summary.csv`，使用独立断网容器执行两项原题测试。用 `--tests` 指定迁移后的原题 tests 目录。

```bash
docker build --pull=false -t agent-runtime-toolkits/tb21-log-verifier:1 benchmarks/tb21
python3 scoring/tb21_log_summary.py "$run"
```

## SWE-bench Lite

使用安装了 PyArrow 和 `swebench==4.1.0` 的数据集环境。脚本检查测试集摘要，生成测试脚本，在本地干净镜像中应用提交并执行测试，读取 `FAIL_TO_PASS` 和 `PASS_TO_PASS` 结果。评分容器断网，测试上限 600 秒。迁移数据时用 `--parquet` 指定测试集路径。

```bash
../workloads/swe-bench-lite/.venv-lite/bin/python scoring/swe_lite.py "$run"
```
