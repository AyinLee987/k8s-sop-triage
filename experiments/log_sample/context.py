"""Hold the ten-line display fixed and vary how many visible lines inform a single expansion."""

from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction

from experiments.log_sample import reduced
from scripts import trajectory_cost
from triage import holmes_io, log_severity

DEPTHS = tuple(range(1, reduced.TAIL + 1))


def choose(sizes, visible, depth):
    """Only pass page lengths and the retained suffix. A short page never offers an expansion."""
    if type(depth) is not int or depth not in DEPTHS or len(sizes) != len(visible):
        raise ValueError("invalid context")
    if any(
        len(lines) > reduced.TAIL or n and len(lines) != reduced.TAIL
        for lines, n in zip(visible, sizes, strict=True)
    ):
        raise ValueError("inconsistent display")
    hints = [(log_severity.summarize(lines[-depth:]) or {}).get("hint") for lines in visible]
    ranks = reduced.rank(sizes, hints)
    pool = ranks["random"]
    return {
        "size": ranks["size"],
        "visible": ranks["severity"],
        "unknown": any(hints[i] is None for i in pool),
        "marked": sum(hints[i] is True for i in pool),
        "candidates": len(pool),
    }


def evaluate(pages):
    sizes = [max(0, len(p.lines) - reduced.TAIL) for p in pages]
    visible = [p.lines[-reduced.TAIL :] for p in pages]
    plans = {str(k): choose(sizes, visible, k) for k in DEPTHS}
    novel, seen, conflicts = reduced._outcomes(pages, reduced.TAIL)
    hits = [bool(v) for v in novel]
    amounts = [len(v) for v in novel]
    results = {}
    for depth, plan in plans.items():
        choices = plan["visible"]
        baseline = plan["size"]
        hits_now = reduced._mean(hits, choices)
        hits_before = reduced._mean(hits, baseline)
        improved = hits_now - hits_before
        results[depth] = {
            "runs": 1,
            "pages": len(pages),
            "candidates": plan["candidates"],
            "unknown_runs": int(plan["unknown"]),
            "marked_pages": plan["marked"],
            "ties": int(len(choices) > 1),
            "changed": int(choices != baseline),
            "better": int(improved > 0),
            "same": int(not improved),
            "worse": int(improved < 0),
            "oracle": int(any(hits)),
            "seen_5xx": seen,
            "new_5xx": len(set().union(*novel)),
            "conflicts": conflicts,
            "baseline": str(hits_before),
            "hit": str(hits_now),
            "requests": str(reduced._mean(amounts, choices)),
            "lines": str(reduced._mean(sizes, choices)),
        }
    return results


def inspect(raw):
    return evaluate(reduced._pages(raw)[0])


def summarize(runs):
    if not runs:
        raise ValueError("no investigations")
    summary = {}
    for k in map(str, DEPTHS):
        rows = [r[k] for r in runs]
        summary[k] = {
            key: (str(sum(Fraction(r[key]) for r in rows)) if isinstance(v, str) else sum(r[key] for r in rows))
            for key, v in rows[0].items()
        }
    return summary


def render(data):
    first = data["1"]
    lines = [
        "# 屏幕上保留 10 行时，参考多少行的日志级别",
        "",
        f"{first['runs']} 份调查始终使用同样的 {first['pages']} 页、{first['candidates']} 个可展开页和同一组请求。按可展开行数优先可在 {first['baseline']} 份调查里首次找到某个请求的 5xx 完成记录，事后上限是 {first['oracle']} 份。",
        "",
        "| 参考末几行 | 命中调查 | 找回请求数 | 展开行数 | 改选 | 改善 | 持平 | 退步 | 含未知 | 并列 |",
        "|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for k in map(str, DEPTHS):
        row = data[k]
        values = [
            row[f]
            for f in ("hit", "requests", "lines", "changed", "better", "same", "worse", "unknown_runs", "ties")
        ]
        lines.append("| " + " | ".join(map(str, [k, *values])) + " |")
    lines.extend(
        [
            "",
            "只变更级别提示读取的行数，保留的 10 行始终算作已见。命中、请求和行数使用并列均匀随机时的期望，改选指候选集合发生变化，改善和退步按各调查的命中概率比较。任一候选页的级别不明就回到行数策略。各行重复使用同一批调查，不能据此选出通用阈值。",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        data = summarize(
            [
                inspect(holmes_io.read_response(path))
                for path in trajectory_cost.sources(trajectory_cost.DEFAULT)
            ]
        )
        print(json.dumps(data, sort_keys=True) if args.json else render(data))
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
        parser.exit(2, "Could not verify the complete learning cohort.\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    main()
