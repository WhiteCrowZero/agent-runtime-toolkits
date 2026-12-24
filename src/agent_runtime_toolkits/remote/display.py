"""Compact terminal view for edge-report."""

from shutil import get_terminal_size
from unicodedata import east_asian_width

from ..config import ConfigError


def case_label(result):
    prefix, trial = result["case"].rsplit("-", 1)
    return f"{prefix}-{result['task_id']}-{trial}"


def progress_line(result):
    status = result["status"]
    reason = result.get("failure_reason")
    if reason and reason != status:
        status += f" {reason}"
    if status == "ok" and result.get("collection_issues"):
        status += " [collection: " + ", ".join(result["collection_issues"]) + "]"
    return f"{case_label(result)} {status}"


def _cell(value, width):
    value = " ".join(str(value).split())
    used = 0
    for i, char in enumerate(value):
        size = 2 if east_asian_width(char) in "WF" else 1
        if used + size > width - (i < len(value) - 1):
            return value[:i] + "…" + " " * (width - used - 1)
        used += size
    return value + " " * (width - used)


def _issue(row):
    return (row["status"] != "ok" or not row.get("collection_complete")
            or row["evaluation_status"] in {"failed", "blocked", "unsupported"})


def _score(row):
    status = row["evaluation_status"]
    if status != "completed" or "native_metrics" not in row:
        return status
    metrics = row["native_metrics"]
    key = {"alfworld-visual": "average_points", "tau2-bench": "reward"}.get(row["workload"], "score")
    value = metrics.get(key)
    return "-" if value is None else value


def phase_line(row):
    phases = (row.get("lifecycle") or {}).get("phases", {})
    if not phases:
        return None

    def value(data, key, scale):
        v = data.get(key)
        return "-" if v is None else f"{v / scale:.2f}"

    def summary(key, title):
        data = phases.get(key, {})
        return (f"{title} {value(data, 'wall_ns', 1e9)}s / "
                f"{value(data, 'cpu_us', 1e6)}s / {value(data, 'sampled_peak_bytes', 2**20)}MiB")

    task = summary("task_until_exit", "执行超时") if "task_until_exit" in phases else summary("task", "执行")
    return "  " + summary("startup", "启动") + "   " + task


def print_report(report, details, page):
    width = min(120, get_terminal_size().columns)
    judge = "returned" in report
    rows = report["cases"]
    pages = max(1, (len(rows) + 9) // 10)
    if page > pages:
        raise ConfigError(f"Page out of range (1–{pages})")
    result = "通过" if report["ok"] else "未通过"
    print(_cell(f"批次校验 {result}  {report['mode']}  {report['batch_id']}", width).rstrip())
    if judge:
        print("需 Judge {llm_judge_cases}  真实判定 {llm_judge_decisions}  本次选中 {returned}".format(**report))
    else:
        print("计划 {expected}  执行完成 {execution_completed}  异常 {bad}  缺失 {missing}".format(
            **report, bad=len(report["failures"]), missing=len(report["not_started"])))
        print("归档有效 {verified_archives}  采集完整 {collection_complete}  评分完成 {evaluation_completed}  "
              "评分失败 {evaluation_errors}  可比较 {comparable}".format(**report))
        if not details:
            return
        rows = sorted(rows, key=_issue, reverse=True)
    if not rows:
        return

    def line(harness, workload, task, run, score, termination):
        cells = zip((harness, workload, task, run, score, termination),
                    (10, 15, max(8, width - 68), 10, 11, 17))
        print(" ".join(_cell(value, size) for value, size in cells).rstrip())

    current = rows[(page - 1) * 10:page * 10]
    if not judge and any(phase_line(row) for row in current):
        print("阶段指标依次为耗时 / CPU 时间 / 内存采样峰值，缺测用 - 表示")
    line("Harness", "Workload", "Trial / task", "Run", "Score", "Termination")
    for row in current:
        run = row.get("status") or row.get("execution_status") or "-"
        if run == "ok" and not row.get("collection_complete"):
            run = "incomplete"
        line(row["harness"], row["workload"], f"{row['trial']} / {row['task_id']}", run,
             _score(row), row.get("termination_reason") or "-")
        if not judge and (phase := phase_line(row)):
            print(phase)
    if pages > 1:
        hint = f"  下一页 --page {page + 1}" if page < pages else ""
        print(f"第 {page}/{pages} 页，共 {len(rows)} 项{hint}")
