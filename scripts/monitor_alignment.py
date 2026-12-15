"""Private retrospective timing audit of the fixed delayed learning pilot. No model or cluster access."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.trajectory_cost import DEFAULT, FILES, sources
from triage.holmes_io import read_response
from triage.monitor_alignment import SLACKS, analyze


def collect(src):
    rows = {path.stem: analyze(read_response(path)) for path in sources(src)}
    if not rows or any(r["state"] != "checked" for r in rows.values()):
        raise ValueError("invalid delayed pilot")
    metrics = {}
    for mode in ("visible", "nominal"):
        metrics[mode] = {
            key: sum(bool(r[mode][key]) for r in rows.values())
            for key in ("seen", "orders", "order_counts_agree", "unmatched_min")
        }
    sweep = []
    for i, slack in enumerate(SLACKS):
        sample = [r["sensitivity"][i] for r in rows.values()]
        sweep.append(
            {
                "slack_s": slack,
                "some_interiors": sum(bool(v["interior"]) for v in sample),
                "some_interiors_orders": sum(bool(v["orders"]["interior"]) for v in sample),
                "some_possible_orders": sum(
                    v["orders"]["interior"] + v["orders"]["boundary"] > 0 for v in sample
                ),
                "interior_conflict": sum(bool(v["interior_unmatched_min"]) for v in sample),
                "requires_exclusion": sum(bool(v["outside_or_excess_min"]) for v in sample),
            }
        )
    return {"version": 1, "runs": len(rows), "summary": metrics, "sweep": sweep, "records": rows}


def _finding(row):
    nominal = row["nominal"]
    if not row["visible"]["orders"]:
        return "未见下单"
    if not nominal["orders"]:
        return "估算窗内未见下单"
    if nominal["unmatched_min"]:
        return "仍有计数冲突"
    if nominal["order_counts_agree"]:
        return "三项相符"
    if nominal["orders"] == row["monitor"]["orders"]:
        return "下单统计有差异"
    return "仅见部分下单"


def markdown(report):
    before, after = report["summary"]["visible"], report["summary"]["nominal"]
    lines = [
        "# 监控时段与排障日志能否对上",
        "",
        "仅供实验复盘。这里使用了当时未提供给模型的采集起点，不能用作模型漏看证据的判据。",
        "",
        (
            f"{report['runs']} 条记录中，原先有 {before['orders']} 条能看到前端下单完成行。"
            f"按采集起点和记录时长筛选后，{after['orders']} 条仍可看到下单，"
            f"其中 {after['order_counts_agree']} 条的下单数、失败数和下单中位数都与摘要相符。"
        ),
        (
            f"存在数量或耗时分布冲突的记录从 {before['unmatched_min']} 条变为 {after['unmatched_min']} 条。"
            f"筛选后有 {report['runs'] - after['seen']} 条没有可核对的前端完成行，不能将空样本算作验证成功。"
        ),
        "",
        "## 各次调查",
        "",
        "下表按请求去重。最后一列只说明下单统计能否对上。窗口按应用完成时间估算，不能由计数相符证明逐笔相同。",
        "",
        "| 记录 | 可见下单 | 摘要下单 | 窗内下单 | 窗内慢下单 | 摘要全部慢请求 | 窗内下单首次可见轮次 | 核对结果 |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for name, r in report["records"].items():
        n, m = r["nominal"], r["monitor"]
        lines.append(
            f"| {name} | {r['visible']['orders']} | {m['orders']} | {n['orders']} | {n['slow_orders']} |"
            f" {m['slow']} | {n['first_order_turn'] or '—'} | {_finding(r)} |"
        )
    complete = [(name, r) for name, r in report["records"].items() if r["nominal"]["order_counts_agree"]]
    if complete:
        lines.extend(
            [
                "",
                "### 三项相符的下单记录",
                "",
                "| 记录 | 下单数 | 失败数 | 下单中位数 |",
                "|---|---:|---:|---:|",
            ]
        )
        for name, r in complete:
            n = r["nominal"]
            lines.append(
                f"| {name} | {n['orders']} | {n['failed_orders']} | {n['order_upper_median_ms']} 毫秒 |"
            )
    lines.extend(
        [
            "",
            "## 对时间误差有多敏感",
            "",
            (
                "起止点各自允许向两边移动，终点另留半秒取整误差。各列均为调查次数。"
                "落在所有候选时段内表示时间上始终相容，仍需核对采集范围和请求身份。"
            ),
            "",
            "| 每端允许偏差 | 始终有同一笔下单在窗内 | 至少一种情况下有下单在窗内 | 始终在窗内的记录仍有计数冲突 | 至少应排除一笔前端请求 |",
            "|---|---:|---:|---:|---:|",
        ]
    )
    for item in report["sweep"]:
        lines.append(
            f"| {item['slack_s']} 秒 | {item['some_interiors_orders']} | {item['some_possible_orders']} | "
            f"{item['interior_conflict']} | {item['requires_exclusion']} |"
        )
    lines.extend(
        [
            "",
            "## 哪次调用带回了哪些下单",
            "",
            (
                "按完整记录回看，将同一笔下单记在首次见到可核对完成行的调用。"
                "单独查旧基线和后续状态有价值，估算窗外的请求不能直接替代原时段的计数。"
            ),
            "",
            "| 记录 | 调用 | 可见轮次 | 早于估算窗 | 在估算窗内 | 晚于估算窗 |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for name, r in report["records"].items():
        for p in r["calls"]:
            if p["orders"]:
                lines.append(
                    f"| {name} | #{p['call']} | {p['visible_from']} | {p['earlier_orders']} | "
                    f"{p['nominal_orders']} | {p['later_orders']} |"
                )
    lines.extend(["", "半秒之外的偏差是敏感性分析假设。采集、容器写日志和应用记时之间的实际误差未知。"])
    return "\n".join(lines) + "\n"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path, help="new local output directory")
    parser.add_argument("--run", choices=[Path(f).stem for f in FILES])
    args = parser.parse_args(argv)
    try:
        report = collect(DEFAULT / (args.run + ".json") if args.run else DEFAULT)
        note = markdown(report)
        data = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
        args.out.mkdir(parents=True, exist_ok=False)
        (args.out / "report.md").write_text(note, encoding="utf8", newline="\n")
        (args.out / "summary.json").write_text(data + "\n", encoding="utf8", newline="\n")
    except (ValueError, TypeError, OSError, RecursionError, OverflowError):
        parser.exit(2, "Incomplete or unsupported FL input, or output unavailable. Use a new directory.\n")
    print(json.dumps(report["summary"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
