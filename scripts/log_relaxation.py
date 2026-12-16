"""Compare removing log text filters with the time predicate held fixed on the original page."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from hashlib import sha256
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import review_queue_audit, trajectory_cost
from triage import holmes_io, log_filter_counts, log_relaxation, log_stages


def _support(raw, rows):
    for p in rows:
        args = raw["tool_calls"][p["call"] - 1]["result"]["params"]
        methods = log_filter_counts.empty_methods(args, **{k: p[k] for k in ("total", "matched", "excluded")})
        for option in p["options"]:
            option["counter_method"] = methods[tuple(option["clear"])] if methods else "direct"


def collect(*, count_support=False):
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in files) != trajectory_cost.FILES:
        raise ValueError("incomplete log cohort")
    runs, usage, digests = {}, {}, {}
    for f in files:
        data = holmes_io.read_payload(f)
        raw = holmes_io.parse_object(data)
        rows = log_relaxation.inspect(raw)
        if count_support:
            _support(raw, rows)
        runs[f.stem] = rows
        usage[f.name] = {"total_tokens": trajectory_cost.audit(raw)[0]["total_tokens"]}
        digests[f.name] = sha256(data).hexdigest()
    _, checks = review_queue_audit.checked_grades(usage, digests, verify_snapshot=True)
    result = {"version": 1, **checks, "summary": summarize(runs), "runs": runs}
    if count_support:
        options = [p["options"] for rows in runs.values() for p in rows if p["options"]]
        result["support"] = {
            "text_pages": len(options),
            "variants": sum(map(len, options)),
            "methods": dict(Counter(o["counter_method"] for page in options for o in page)),
            "full_pages": sum(all(o["counter_method"] != "withheld" for o in page) for page in options),
        }
    return result


def summarize(runs):
    rows = [row for pages in runs.values() for row in pages]
    return {
        "runs": len(runs),
        "with_pages": sum(bool(r) for r in runs.values()),
        "pages": len(rows),
        "windowed": sum(p["window"] for p in rows),
        "guaranteed": sum(p["without_text"][0] > 0 for p in rows),
        "impossible": sum(p["without_text"][1] == 0 for p in rows),
        "minimal": dict(Counter(" & ".join(" + ".join(s) for s in p["minimal"]) or "none" for p in rows)),
    }


def render(report):
    s = report["summary"]
    lines = [
        "# 空日志页的文本条件对照",
        "",
        (
            f"{s['runs']} 份学习调查中有 {s['with_pages']} 份可核对空页，共 {s['pages']} 页。"
            f"{s['windowed']} 页有时间窗。移除所有文本过滤条件后，{s['impossible']} 页必然仍空，"
            f"{s['guaranteed']} 页确定有行。其余只能给出范围。"
        ),
        "",
        (
            "旧行和逐行时间判断固定，比较展示上限之前的结果。没有发起新查询。"
            "每一项数字都只适用于该次取数，多容器页按合计计算，跨页可能重复。"
        ),
        "",
        (
            "最少移除项表示清空这些字段后，在所有与原计数相容的情况下，与移除两项能留下完全相同的行。"
            "复杂正则可能只能给保守范围。原条件是否符合调查目的，需要另行核对。"
        ),
        "",
        "| 调查 | 回包 | 可见轮 | 服务 | 输入行 | 去包含 | 去排除 | 全清 | 最少移除项 |",
        "|---|---:|---:|---|---:|---|---|---|---|",
    ]
    labels = {"filter": "包含", "exclude_filter": "排除"}
    for name, pages in report["runs"].items():
        for p in pages:
            counts = {tuple(o["clear"]): log_stages._range(o["eligible"]) for o in p["options"]}
            choices = " 或 ".join("、".join(labels[k] for k in c) for c in p["minimal"]) or "仍空"
            lines.append(
                f"| {name} | #{p['call']} | {p['visible_from']} | {p['service']} | {p['total']} | "
                f"{counts.get(('filter',), '—')} | {counts.get(('exclude_filter',), '—')} | "
                f"{log_stages._range(p['without_text'])} | {choices} |"
            )
    lines.extend(["", "破折号表示原来没有该条件。全清仅移除文本条件。时间窗、日志来源和显示上限均未调整。", ""])
    if s := report.get("support"):
        lines.extend(
            [
                "## 新采集时可以核对多少种过滤变化",
                "",
                (
                    f"按旧参数和空页计数，{s['text_pages']} 张含文本过滤的空页共 {s['variants']} 种移除方案。"
                    f"{s['full_pages']} 张的所有方案均有计数方法，"
                    f"共 {s['methods'].get('withheld', 0)} 项仍需放弃。"
                ),
                "",
                "这些是参数适用性检查。没有旧输入行和当时的实际时间边界，无法补算历史值。",
                "",
            ]
        )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--count-support", action="store_true", help="audit potential counter coverage only")
    args = parser.parse_args(argv)
    try:
        r = collect(count_support=args.count_support)
    except (
        TypeError,
        ValueError,
        IndexError,
        KeyError,
        AttributeError,
        OSError,
        RecursionError,
        OverflowError,
    ):
        parser.error("cannot validate original log counters or cohort")
    print(json.dumps(r, ensure_ascii=False, allow_nan=False, indent=2) if args.json else render(r).rstrip())


if __name__ == "__main__":
    main()
