"""Separate a newly displayed completion from an already referenced request in the ten-line replay."""

from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction

from experiments.log_sample import reduced
from triage import holmes_io, log_severity, visible_failures

METHODS = ("random", "size", "visible", "severity")
GROUPS = ("all", "error_seen", "id_seen", "no_id_seen", "business", "business_no_id_seen")


def _index(pages):
    """Inspect parsed top-level fields only, without attributing an error across calls."""
    mentioned, errors, business = set(), set(), set()
    rejected = 0
    for page in pages:
        for line in page.lines[-reduced.TAIL :]:
            try:
                item = holmes_io.parse_object(line)
            except (ValueError, RecursionError, OverflowError):
                rejected += 1
                continue
            req = item.get("http.req.id")
            if isinstance(req, str) and visible_failures._ID.fullmatch(req):
                mentioned.add(req)
                if item.get("message") == "request error":
                    errors.add(req)
        for line in page.lines[: -reduced.TAIL]:
            try:
                item = holmes_io.parse_object(line)
            except (ValueError, RecursionError, OverflowError):
                continue
            req = item.get("http.req.id")
            if (
                item.get("message") != "request complete"
                or not isinstance(req, str)
                or not visible_failures._ID.fullmatch(req)
            ):
                continue
            # Never pair an error from another page. This subset additionally
            # requires an accepted route, application session, duration and clock.
            single = {req: {"request complete": 1}}
            facts = {(req, "request complete"): item}
            if visible_failures._observations(single, facts, set()):
                business.add(req)
    return mentioned, errors, business, rejected


def _plan(pages):
    sizes = [max(0, len(p.lines) - reduced.TAIL) for p in pages]
    hints = [(log_severity.summarize(p.lines[: -reduced.TAIL]) or {}).get("hint") for p in pages]
    visible = [(log_severity.summarize(p.lines[-reduced.TAIL :]) or {}).get("hint") for p in pages]
    return {**reduced.rank(sizes, hints), "visible": reduced.rank(sizes, visible)["severity"]}


def evaluate(pages):
    choices = _plan(pages)
    novel, _, _ = reduced._outcomes(pages, reduced.TAIL)
    mentioned, errors, business, rejected = _index(pages)
    found = set().union(*novel)
    scopes = {
        "all": found,
        "error_seen": found & errors,
        "id_seen": (found & mentioned) - errors,
        "no_id_seen": found - mentioned,
        "business": found & business,
        "business_no_id_seen": (found & business) - mentioned,
    }
    result = {"runs": 1, "unparsed_tail_lines": rejected}
    for key, scope in scopes.items():
        counts = [len(s & scope) for s in novel]
        row = {"requests": len(scope), "oracle": int(bool(scope)), "best_page": max(counts, default=0)}
        for method in METHODS:
            selected = choices[method]
            row[method + "_hit"] = str(reduced._mean([bool(n) for n in counts], selected))
            row[method + "_requests"] = str(reduced._mean(counts, selected))
        result[key] = row
    return result


def inspect(raw):
    return evaluate(reduced._pages(raw)[0])


def summarize(runs):
    if not runs:
        raise ValueError("no investigations")
    result = {"runs": len(runs), "unparsed_tail_lines": sum(r["unparsed_tail_lines"] for r in runs)}
    for key in GROUPS:
        result[key] = {
            k: (
                str(sum(Fraction(r[key][k]) for r in runs))
                if isinstance(v, str)
                else sum(r[key][k] for r in runs)
            )
            for k, v in runs[0][key].items()
        }
    return result


def render(data):
    labels = (
        "全部新增完成记录",
        "同 ID 已有报错标记",
        "同 ID 仅有其他记录",
        "保留区未识别到此 ID",
        "通过业务字段检查",
        "通过业务检查且未见 ID",
    )
    lines = [
        "# 新增完成记录与此前已见的请求",
        "",
        f"固定 {data['runs']} 份学习调查，每个核实的单容器前端页面保留末 10 行。逐调查按请求 ID 去重。未解析的保留行有 {data['unparsed_tail_lines']} 行。只在能解析的顶层字段里检查 ID。",
        "",
        "每种策略列出命中调查数和找回请求数，均按并列随机的期望计算。每份调查最多展开一页，事后最佳按能取回最多请求的一页计算。",
        "",
        "| 5xx 完成记录 | 调查数 | 请求数 | 事后最佳 | 随机 | 行数 | 保留区级别 | 省略区级别 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]

    def expected(value):
        q = Fraction(value)
        return str(q) if q.denominator == 1 else f"{float(q):.2f}"

    for key, label in zip(GROUPS, labels, strict=True):
        row = data[key]
        columns = [label, row["oracle"], row["requests"], row["best_page"]]
        columns.extend(expected(row[m + "_hit"]) + " / " + expected(row[m + "_requests"]) for m in METHODS)
        lines.append("| " + " | ".join(map(str, columns)) + " |")
    lines.extend(
        [
            "",
            "表中第 2 至 4 行按请求互斥，一份调查可同时出现多种情况。后两行额外检查业务路由、会话、时间和耗时。报错标记只表示保留行存在同 ID 的 request error，未跨页补配错误与完成记录。未识别到 ID 不代表其他日志、指标或报告里没有线索。",
            "",
        ]
    )
    return "\n".join(lines)


def main(argv=None):
    from scripts import trajectory_cost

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
        parser.exit(2, "Could not verify the full learning cohort.\n")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    main()
