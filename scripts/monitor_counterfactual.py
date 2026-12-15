"""Distinguish monitor summaries from route-level evidence using synthetic request populations."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.trajectory_cost import DEFAULT, FILES, sources
from triage import (
    checkout_cross,
    current_witness,
    monitor_witness,
    population_ranks,
    remediate,
    symptom_scope,
)
from triage.holmes_io import read_response
from triage.kube import KubeResult

# Only this experiment materializes the historical compressed witnesses as JSON lines.
MAX_REQUESTS = 10_000
SIDES = ("minimum", "maximum")


def _line(record):
    lines = [x for x in symptom_scope._user_lines(record) if x.startswith(symptom_scope.MARKER)]
    if len(lines) != 1:
        raise ValueError("missing unique user measurement")
    return lines[0][len(symptom_scope.MARKER) :]


def _events(stats, ranks, witness):
    """Construct 200/500 completions and paired payment errors. Prefer the same failure time in both arms."""
    pending = {True: stats["failed"], False: stats["http_5xx"] - stats["failed"]}
    cards = stats["card_refusals"]
    buckets = []
    lines = []
    center = ranks["checkout_p50_ms"]
    for b in sorted(witness["buckets"], key=lambda item: (item["ms"] != center, item["ms"])):
        order, ms, count = b["checkout"], b["ms"], b["count"]
        errors = min(pending[order], count)
        refused = min(cards, errors) if order else 0
        pending[order] -= errors
        cards -= refused
        buckets.append({**b, "http_500": errors, "card_refusals": refused})
        for i in range(count):
            base = {
                "http.req.id": f"synthetic-{len(lines)}",
                "http.req.path": remediate.CHECKOUT if order else "/",
                "session": "offline",
            }
            if i < refused:
                lines.append({**base, "message": "request error", "error": "cannot process visa_electron credit cards"})
            lines.append(
                {
                    **base,
                    "message": "request complete",
                    "http.resp.status": 500 if i < errors else 200,
                    "http.resp.took_ms": ms,
                }
            )
    if cards or any(pending.values()):
        raise ValueError("invalid status assignment")
    return sorted(buckets, key=lambda b: (b["ms"], b["checkout"])), lines


def _historical(lines, seconds):
    """Recalculate the user-facing portion of dce7304 from events, independently of the solver."""
    rows = [r for r in lines if r["message"] == "request complete"]
    orders = [r for r in rows if r["http.req.path"] == "/cart/checkout"]
    times = sorted(r["http.resp.took_ms"] for r in rows)
    order_times = sorted(r["http.resp.took_ms"] for r in orders)
    n = len(times)
    slow = sum(t >= 180 for t in times)
    failed = sum(r["http.resp.status"] >= 500 for r in orders)
    return {
        "seconds": seconds,
        "requests": n,
        "slow_180ms": slow,
        "share_slow": round(slow / n, 3),
        **{f"p{q}_ms": round(times[int(n * (q / 100))]) for q in (50, 90, 99)},
        "http_500": sum(r["http.resp.status"] >= 500 for r in rows),
        "checkout_attempts": len(orders),
        "checkout_failed": failed,
        "checkout_p50_ms": round(order_times[len(orders) // 2]) if orders else None,
        "card_rejected": min(failed, sum("cannot process" in r.get("error", "") for r in lines)),
    }


def _replay(stats, ranks, witness, original, *, historical=True):
    buckets, events = _events(stats, ranks, witness)
    show_median = ranks["checkout_p50_ms"] is not None
    old = _historical(events, stats["seconds"])
    if historical and remediate.describe(old, checkout=show_median) != original:
        raise ValueError("could not reproduce historical summary")
    body = "\n".join(json.dumps(r) for r in events)
    tables = []
    measured = remediate.observe(
        SimpleNamespace(_run=lambda *_: KubeResult(True, body)),
        "synthetic",
        min_seconds=0,
        max_seconds=0,
        on_sample=lambda _, rows, body: tables.append(checkout_cross.count(rows)),
    )
    # The only time input to the experiment is the duration in the original prompt.
    measured["seconds"] = stats["seconds"]
    if len(tables) != 1 or not checkout_cross.valid(tables[0], measured):
        raise ValueError("invalid synthetic poll")
    matrix = tables[0]
    if sum(matrix["checkout"][1:]) != witness["slow_orders"]:
        raise ValueError("route counts differ")
    if any(measured[k] != v for k, v in old.items() if k != "checkout_p50_ms"):
        raise ValueError("unexpected collector difference")
    # Compare both estimators in the wording of the original historical prompt.
    # A different presentation must not be counted as a change to the measured median.
    historical_display = {k: v for k, v in measured.items() if k != "summary_revision"}
    same = remediate.describe(historical_display, checkout=show_median) == original
    if not historical and not same:
        raise ValueError("could not reproduce current summary")
    return {
        "slow_orders": witness["slow_orders"],
        "matrix": matrix,
        "current_p50_ms": measured["checkout_p50_ms"],
        "same_current_summary": same,
        "buckets": buckets,
    }


def _distribution(arm):
    totals = Counter()
    for b in arm["buckets"]:
        totals[b["ms"]] += b["count"]
    return totals


def compare(record):
    original = _line(record)
    stats = symptom_scope.monitor(record)
    ranks = population_ranks.read(record)
    if not stats or stats["requests"] > MAX_REQUESTS or not (w := monitor_witness.solve(stats, ranks)):
        raise ValueError("unsupported historical population")
    arms = {name: _replay(stats, ranks, w[name], original) for name in SIDES}
    lo, hi = (arms[name]["slow_orders"] for name in SIDES)
    if _distribution(arms["minimum"]) != _distribution(arms["maximum"]) or lo > hi:
        raise ValueError("different global durations or unordered extremes")
    current = current_witness.solve(stats, ranks)
    if not current:
        raise ValueError("unsupported current population")
    ordinary = {side: _replay(stats, ranks, current[side], original, historical=False) for side in SIDES}
    cl, ch = (ordinary[side]["slow_orders"] for side in SIDES)
    if cl > ch:
        raise ValueError("unordered current extremes")
    return {
        **{k: stats[k] for k in ("requests", "orders", "slow")},
        "checkout_p50_ms": ranks["checkout_p50_ms"],
        "ambiguous": lo != hi,
        "can_flip_only_checkout": lo < stats["slow"] == hi,
        "can_flip_all_checkout_slow": lo < stats["orders"] == hi,
        "both_current": all(arm["same_current_summary"] for arm in arms.values()),
        "current": ordinary,
        "range_changed": (lo, hi) != (cl, ch),
        **arms,
    }


def collect(src):
    rows = {path.stem: compare(read_response(path)) for path in sources(src)}
    summary = {
        "runs": len(rows),
        **{
            k: sum(row[k] for row in rows.values())
            for k in (
                "ambiguous",
                "can_flip_only_checkout",
                "can_flip_all_checkout_slow",
                "both_current",
                "range_changed",
            )
        },
    }
    return {"version": 1, "summary": summary, "records": rows}


def _outcome(total, lo, hi):
    if total == 0:
        return "无样本"
    return "必然" if lo == total else "有可能" if hi == total else "不能"


def markdown(report):
    summary = report["summary"]
    lines = [
        "# 只看监控摘要能确定多少笔慢请求来自下单",
        "",
        (
            f"{summary['runs']} 份摘要中，{summary['ambiguous']} 份可以用不同数量的慢下单逐字复现。"
            f"有 {summary['can_flip_only_checkout']} 份无法单凭摘要判断“所有慢请求都来自下单”，"
            f"另一个问题“所有下单都慢”有 {summary['can_flip_all_checkout_slow']} 份无法判断。"
        ),
        "",
        (
            "每行只用最初发给排障模型的监控数字，构造两批整数毫秒的合成完成记录。"
            "两批的全局耗时逐项相同。两次都按历史规则复算全文，包括 5xx、失败和拒收卡种计数。"
            "慢请求按代码的 ≥180 毫秒计，失败下单也计入。没有使用工具日志、后台观测、诊断或评分。"
        ),
        "",
        "| 记录 | 总请求 | 下单 | 全部慢请求 | 慢下单最少 | 慢下单最多 | 能否全来自下单 | 下单能否全慢 | 两例经现行采集均复现 |",
        "|---|---:|---:|---:|---:|---:|---|---|---|",
    ]
    for name, row in report["records"].items():
        lo, hi = (row[side]["slow_orders"] for side in SIDES)

        lines.append(
            f"| {name} | {row['requests']} | {row['orders']} | {row['slow']} | {lo} | {hi} |"
            f" {_outcome(row['slow'], lo, hi)} | {_outcome(row['orders'], lo, hi)} | {'是' if row['both_current'] else '否'} |"
        )
    lines.extend(
        [
            "",
            "## 改用现行下单中位数后",
            "",
            (
                f"下单数为偶数时，历史版本取偏上的中间一项，现行版本取中间两项的平均。直接回放上表的历史样本时，"
                f"{summary['both_current']} 份摘要的两种构造都能复现。再按现行规则单独找两组样本，"
                f"{summary['range_changed']} 份的可行范围变化。以下仅列变化项。现行两组样本的完整耗时分布可能不同。"
            ),
            "",
            "| 记录 | 历史口径 | 现行口径 |",
            "|---|---:|---:|",
        ]
    )
    for name, row in report["records"].items():
        if row["range_changed"]:
            cl, ch = (row["current"][side]["slow_orders"] for side in SIDES)
            lines.append(
                f"| {name} | {row['minimum']['slow_orders']} 至 {row['maximum']['slow_orders']} | {cl} 至 {ch} |"
            )
    lines.extend(
        [
            "",
            (
                "这项检查说明初始数字留下哪些可能。完整日志、明确的逐笔关联或采集时记录的交叉计数都能继续缩小范围。"
                "不能用构造的数据指认真实请求，也不能据此认定模型判断错误。"
            ),
        ]
    )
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
        (args.out / "witnesses.json").write_text(data + "\n", encoding="utf8", newline="\n")
    except (ValueError, TypeError, OSError, RecursionError, OverflowError):
        parser.exit(2, "Unsupported FL measurement or output unavailable. Use a new directory.\n")
    print(json.dumps(report["summary"], sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
