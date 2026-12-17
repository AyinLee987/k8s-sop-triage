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


def collect(*, window=False):
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in paths) != trajectory_cost.FILES:
        raise ValueError("unexpected checkout cohort")
    results = []
    for path in paths:
        record = holmes_io.read_response(path)
        if grading_feedback.FIELDS.intersection(record):
            raise ValueError("grading data not supported")
        if item := series_coverage.inspect(record, window=window):
            results.append({"run": path.stem, **item})
    return {"version": 1, "runs": len(paths), "indexed": results}


def _window(note):
    lines = ["### 缩小到清单标明的时间", ""]
    if not note:
        return [*lines, "无法用唯一的下单查询时段核对报告中的钟点，暂不推断支付日志覆盖范围。", ""]
    counts = note["within"]
    ending = "包含末尾整分钟" if note["end_minute"] == "through" else "到末尾分钟起点"
    lines.extend(
        [
            f"假定清单的钟点采用 UTC，按下单查询对齐日期，{ending}，共 {note['span_seconds']} 秒。统计包含起点，不含终点。",
            "",
            (
                f"可见下单入口 {counts['place_order']} 条，下单侧支付通过 {counts['paid']} 条。"
                f"支付服务入口 {counts['charge']} 条，报价完成 {counts['quote_end']} 条，换汇完成 {counts['converted']} 条。"
            ),
            "",
            "| 查询 | 首次可见轮 | 与该时段关系 | 已显示 / 省略 | 文本筛选 |",
            "| --- | ---: | --- | ---: | --- |",
        ]
    )
    relation = {"covers": "覆盖全段", "partial": "部分重合", "unknown": "边界未核实", "boundary": "仅边界相接"}
    for page in note["anchors"] + note["payments"]:
        code = page.get("relation")
        side = "支付" if code else "下单"
        if code in ("before", "after"):
            delta = page["gap_ns"] / 1e9
            timing = f"提前 {delta:g} 秒结束" if code == "before" else f"晚 {delta:g} 秒开始"
        else:
            timing = relation[code] if code else "起止相符"
        lines.append(
            f"| {side} #{page['call']} | {page['visible_from']} | {timing} | {page['shown']} / {page['omitted']} | "
            + ("有" if page["filtered"] else "无")
            + " |"
        )
    lines.append("")
    if note["unverified_calls"]:
        lines.append(f"另有 {len(note['unverified_calls'])} 次支付查询无法核实页面，未纳入表格。")
    if note["at_end"]:
        lines.append(f"正好在右边界另有 {note['at_end']} 条支付入口，需核对边界口径。")
    if not counts["charge"]:
        if note["last_earlier_entry_ns"] is not None:
            lines.append(f"可见的上一次支付入口早于时段起点 {note['last_earlier_entry_ns'] / 1e9:g} 秒。")
        lines.append(
            "现有索引无法用同一时段的支付入口复算该清单。建议先核对时区，再查同段支付入口和下游完成日志。未见入口不能推断没有发生支付。"
        )
    else:
        lines.append("出现支付入口只能证明有对应时间的标记。还需核对下单、下游完成和支付入口能否按请求关联。")
    lines.append("")
    return lines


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
            if "window" in item:
                lines.extend(_window(item["window"]))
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
    parser.add_argument(
        "--window", action="store_true", help="compare the stated clock range with validated query windows"
    )
    options = parser.parse_args(argv)
    try:
        result = collect(window=options.window)
        text = json.dumps(result, sort_keys=True, indent=2) if options.json else render(result)
        sys.stdout.buffer.write((text + "\n").encode("utf8"))
    except Exception:  # noqa: BLE001 - do not disclose input data or private paths
        parser.exit(2, "Unable to verify checkout sample coverage.\n")


if __name__ == "__main__":
    main()
