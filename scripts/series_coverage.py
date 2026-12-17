"""Check how many stated sample positions can share the indexed evidence without reusing payments."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import grading_feedback, holmes_io, series_coverage


def collect():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("unexpected checkout cohort")
    results = []
    for path in paths:
        record = holmes_io.read_response(path)
        if grading_feedback.FIELDS.intersection(record):
            raise ValueError("grading data not supported")
        if item := series_coverage.inspect(record):
            results.append({"run": path.stem, **item})
    return {"version": 1, "runs": len(paths), "indexed": results}


def render(summary):
    lines = [
        "# 支付前间隔能逐笔回查吗",
        "",
        f"检查 {summary['runs']} 份学习调查，能同时读到完整数字清单及所需日志标记的有 {len(summary['indexed'])} 份。",
        "",
        "这是宽松上限。起点允许使用任意不晚于支付入口的报价完成或换汇完成行，可以复用。每个支付入口行最多用一次。只比较打印时间差，暂不要求同一时段、同一订单或最后一次下游响应。容差是对照假设。",
        "",
    ]
    for run in summary["indexed"]:
        for item in run["series"]:
            lines.extend(
                [
                    f"## {run['run']} · 第 {run['report_turn']} 轮",
                    "",
                    f"`{item['basis']}` 列出 {item['count']} 笔。可见 {run['prior_rows']} 个候选起点，其中 {run['mixed_prior_rows']} 个来自多容器日志的 server 行。另有 {run['entries']} 个支付入口。",
                    "",
                    "| 容差（毫秒） | 单独有候选 | 不复用支付入口时最多可配 | 至少还缺 |",
                    "| ---: | ---: | ---: | ---: |",
                ]
            )
            for b in item["bounds"]:
                lines.append(
                    f"| {b['tolerance_us'] / 1000:g} | {b['individual']} | {b['distinct']} | {b['uncovered_min']} |"
                )
            lines.append("")
            for b in item["bounds"]:
                competing = b["competing_positions"]
                if not competing:
                    continue
                n = len(competing)
                m = len(b["competing_entries"])
                lines.append(
                    f"- 容差 {b['tolerance_us'] / 1000:g} 毫秒时，{n} 笔合计只有 {m} 个支付入口可选。至少 {n - m} 笔会争用入口。另有 {len(b['no_candidate'])} 笔没有候选。"
                )
            lines.append("")
    lines.extend(
        [
            "位置按原清单顺序从 1 开始。JSON 中的调用编号按归档顺序。配不齐只说明现有行和假设不足，无法指定哪一笔一定错误。即使配齐也不能证明同一笔 RPC，更不能据此定位网络故障。",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    options = parser.parse_args(argv)
    try:
        result = collect()
        text = json.dumps(result, sort_keys=True, indent=2) if options.json else render(result)
        sys.stdout.buffer.write((text + "\n").encode("utf8"))
    except Exception:  # noqa: BLE001 - do not disclose input data or private paths
        parser.exit(2, "Unable to verify checkout sample coverage.\n")


if __name__ == "__main__":
    main()
