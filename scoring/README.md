# 单独评分

在仓库根目录把 `run` 设为已封存的单次运行目录，例如 `run=runs/batch-task/<run_id>`。可从批次的 `attempts.jsonl` 获取引用。以下脚本只读取归档，在 `runs/scores/<experiment_id>/<run_id>/<score_id>/` 写入报告和日志。正常评分会生成带 `reward` 的 `report.json`，脚本异常时检查日志，不把异常当成零分。

## 统一分发

对带有提交摘要的新归档，可以指定单次运行目录或批次目录。批次按日志逐行处理，包括预热记录。结果按行写到标准输出，含运行引用和可用的评分 ID。不会改写原归档或批次日志。

```bash
python3 scoring/score.py "$run"
python3 scoring/score.py "runs/$experiment_id/batches/$batch_id"
```

分发器先调用归档校验并检查提交 SHA-256，再按数据集、题号和提交类型调用下方脚本。Lite 默认使用相邻数据集的环境，可加 `--lite-python <解释器路径>`。退出码 0 表示全部通过，1 表示有未解题，2 表示出现未支持、未保存或评分错误。实际评分异常看对应的 `scorer.log` 或标准输出报告。旧档没有提交摘要时，统一入口拒绝评分，仍可显式使用原数据集脚本，原有文件不能据此获得摘要验证。

## TB2.1 日志题

仅支持 `log-summary-date-ranges`。首次构建评分镜像时需要下载依赖。新归档直接导出 `submission/summary.csv`。导出仅接受普通非符号链接文件，最多保存 65537 字节以检测超限。评分拒绝缺失、长度为零或超过 64 KiB 的提交。对合格提交使用独立断网容器执行两项原题测试。用 `--tests` 指定迁移后的原题 tests 目录。

```bash
docker build --pull=false -t agent-runtime-toolkits/tb21-log-verifier:1 benchmarks/tb21
python3 scoring/tb21_log_summary.py "$run"
```

## SWE-bench Lite

使用安装了 PyArrow 和 `swebench==4.1.0` 的数据集环境。脚本检查测试集摘要，生成测试脚本，在本地干净镜像中应用提交并执行测试，读取 `FAIL_TO_PASS` 和 `PASS_TO_PASS` 结果。评分容器断网，测试上限 600 秒。迁移数据时用 `--parquet` 指定测试集路径。

```bash
../workloads/swe-bench-lite/.venv-lite/bin/python scoring/swe_lite.py "$run"
```
