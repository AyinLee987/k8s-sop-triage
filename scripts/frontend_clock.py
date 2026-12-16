"""Audit within-page timing evidence in the 24 fixed learning investigations."""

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
from triage import frontend_clock, holmes_io


def summarize(runs):
    pages = [p for run in runs.values() for p in run["pages"]]
    seen = sum(r["verified"] for r in runs.values())

    def metrics(selected):
        pairs = [row for page in selected for row in page["pairs"]]
        return {
            "pages": len(selected),
            "with_intervals": sum(bool(p["intervals"]) for p in selected),
            "intervals": sum(p["intervals"] for p in selected),
            "with_pairs": sum(bool(p["pairs"]) for p in selected),
            "pairs": len(pairs),
            "relations": dict(Counter(item["relation"] for item in pairs)),
        }

    return {
        "runs": len(runs),
        "abstained": sum(r["state"] == "abstain" for r in runs.values()),
        "verified_pages": seen,
        "rejected_pages": seen - len(pages),
        "with_pairs": sum(any(p["pairs"] for p in r["pages"]) for r in runs.values()),
        "backsteps": sum(p["backsteps"] for p in pages),
        "max_backstep_ns": max((p["max_backstep_ns"] for p in pages), default=0),
        "reversed_requests": sum(p["reversed_requests"] for p in pages),
        "ordered": metrics([p for p in pages if not p["backsteps"]]),
        "interleaved": metrics([p for p in pages if p["backsteps"]]),
        "all": metrics(pages),
    }


def collect(*, partial=False):
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    if tuple(p.name for p in files) != trajectory_cost.FILES:
        raise ValueError("unexpected cohort")
    runs, screens, digests = {}, {}, {}
    for file in files:
        payload = holmes_io.read_payload(file)
        raw = holmes_io.parse_object(payload)
        runs[file.stem] = frontend_clock.inspect(raw, partial=partial)
        screens[file.name] = {"total_tokens": trajectory_cost.audit(raw)[0]["total_tokens"]}
        digests[file.name] = sha256(payload).hexdigest()
    result = {"version": 1, "summary": summarize(runs), "runs": runs}
    if partial:
        result["partial_pages"] = [
            {"run": name, "call": page["call"], "intervals": page["intervals"], **page["partial"]}
            for name, run in runs.items()
            for page in run["pages"]
            if "partial" in page
        ]
    review_queue_audit.checked_grades(screens, digests, verify_snapshot=True)
    return result


def render(report):
    summary = report["summary"]
    rows = summary["all"]
    late = summary["interleaved"]
    lines = [
        "# 同一前端日志页上的请求区间",
        "",
        (
            f"共 {summary['runs']} 份调查，{summary['abstained']} 份暂不核对。"
            f"工具往返可核对的前端页 {summary['verified_pages']} 张，时间与页面检查通过 {rows['pages']} 张。"
        ),
        (
            f"共 {rows['intervals']} 次完整区间观测，含 {late['intervals']} 次来自整页时间有倒序的页面。"
            "不跨页拼接，也未在不同页面或调查之间做全局去重。"
        ),
        (
            f"其中 {summary['with_pairs']} 份调查可比较下单与首页，计 {rows['pairs']} 对。"
            "只有同一响应页内的完整请求进入比较，不能据此估计所有业务请求的并发率。"
        ),
        "",
        "| 调查 | 回包 | 首次可见轮 | 下单行 | 首页行 | 关系 | 间隔或重叠毫秒 |",
        "|---|---:|---:|---|---|---|---:|",
    ]
    if "partial_pages" in report:
        lines[2:2] = [
            f"允许保留同页其他请求。额外接纳 {len(report['partial_pages'])} 张部分可用页，未扩大查询区间。",
            *[
                f"- {r['run']} 回包 #{r['call']} 隔离 {r['withheld_requests']} 笔请求，"
                f"剔除 {r['withheld_lines']} 行，保留 {r['intervals']} 个完整区间。"
                for r in report["partial_pages"]
            ],
            "",
        ]
    names = {"overlap": "重叠", "order_first": "下单先结束", "home_first": "首页先结束", "touching": "边界相同"}
    for key, run in report["runs"].items():
        for page in run["pages"]:
            for pair in page["pairs"]:
                a, b = pair["order"]
                x, y = pair["home"]
                lines.append(
                    f"| {key} | {page['call']} | {page['visible_from']} | {a}–{b} | {x}–{y} | "
                    f"{names[pair['relation']]} | {pair['distance_ns'] / 1e6:.3f} |"
                )
    return "\n".join(lines + ["", "时间关系仅限这些 HTTP 请求，不能推出它们在等同一 RPC 或共享故障原因。", ""])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--partial", action="store_true", help="isolate out-of-window request IDs")
    args = parser.parse_args()
    try:
        report = collect(partial=args.partial)
        sys.stdout.reconfigure(encoding="utf8")
        print(json.dumps(report, allow_nan=False) if args.json else render(report))
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        RecursionError,
        OverflowError,
    ):
        parser.exit(2, "Cannot verify frontend intervals.\n")
