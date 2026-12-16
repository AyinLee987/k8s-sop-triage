"""Compare smaller display budgets on the fixed FL learning cohort. No model, judge or tool calls."""

from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.log_sample import reduced
from scripts import trajectory_cost
from triage.holmes_io import read_response

CAPS = (1, 2, 5, 10, 20, 40, 80, 160)


def inspect(raw):
    pages, skipped = reduced._pages(raw)
    return {str(n): {**reduced.evaluate(pages, tail=n, compare_visible=True), "skipped": skipped} for n in CAPS}


def summarize(runs):
    return {str(n): reduced.summarize(run[str(n)] for run in runs) for n in CAPS}


def collect():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    runs = [inspect(read_response(path)) for path in files]
    return summarize(runs)


def _number(value):
    q = Fraction(value)
    return str(q) if q.denominator == 1 else f"{float(q):.2f}"


def render(data):
    methods = ("random", "size", "visible", "severity")
    header = [
        "# 调低单页展示上限后的补查收益",
        "",
        f"固定 {data['10']['runs']} 份学习调查。每份最多展开一页。只使用原来已展示的单容器 frontend 行。保留各页末尾指定行数，其余作为模拟省略区。",
        "",
        "随机等概率选择一页。按行数优先展开模拟省略行最多的页。两种级别策略分别参考保留区和模拟省略区的顶层日志级别，任一候选页级别判断未知时回到行数策略。并列均匀分摊。事后上限是确实能新增 5xx 完成记录的调查数。",
        "",
    ]
    for metric, label in (
        ("hit", "预计至少新增一条 5xx 完成记录的调查数"),
        ("requests", "预计首次看到 5xx 完成记录的请求数"),
        ("lines", "预计额外展开行数"),
    ):
        end = {"hit": "事后上限", "requests": "全部候选页并集", "lines": "无候选的调查数"}[metric]
        header.extend(
            [
                f"## {label}",
                "",
                "| 保留行数 | 随机 | 按行数 | 保留区级别 | 省略区级别 | " + end + " |",
                "|---:|---:|---:|---:|---:|---:|",
            ]
        )
        for n in CAPS:
            row = data[str(n)]
            final = row[{"hit": "oracle", "requests": "new_5xx", "lines": "empty"}[metric]]
            values = [_number(row[m][metric]) for m in methods]
            header.append("| " + " | ".join([str(n), *values, str(final)]) + " |")
        header.append("")
    header.extend(
        [
            "同一调查内按请求 ID 去重。首次看到完成记录的请求，此前可能已有其他错误提示。全部候选页并集不一定能靠一次展开取回。",
            "",
            "10 行为预先固定的比较。其他行数和保留区级别是后续敏感性分析。同一批调查反复测量，不能相加。仅衡量找回已保存的请求，无法推断未记录的日志、真实费用或诊断正确率。",
            "",
        ]
    )
    return "\n".join(header)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        results = collect()
        print(json.dumps(results, sort_keys=True) if args.json else render(results))
    except (
        TypeError,
        ValueError,
        KeyError,
        IndexError,
        OSError,
        RecursionError,
        AttributeError,
        OverflowError,
    ):
        parser.exit(2, "Could not verify the complete FL cohort.\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    main()
