"""Hold a synthetic investigation fixed while changing only its initial route table.

The numerical oracle reads synthetic duration buckets, never a route table or
a report. Only the initial FL monitor lines are used to generate the cases.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import holmes_pilot
from scripts import route_witness_repro as witnesses
from triage import (
    matched_bounds,
    route_prompt,
    route_review,
    sample_proof,
    trajectory,
    wording,
)

CLAIMS = {
    "only_checkout": "本次监控中所有耗时{op}180毫秒的请求均来自下单接口。",
    "all_checkout_slow": "本次监控中所有下单请求都耗时{op}180毫秒。",
}


def _record(stats, snapshot, statement):
    """One empty lookup and one fixed submission. No historical answer is used."""
    sc = {"symptom": "请核实本次下单的情况。"}
    prompt = holmes_pilot.build_prompt(sc, "boutique", "prod", stats, "v4")
    extra = {}
    if snapshot is not None:
        prompt += "\n\n" + route_prompt.section(stats, snapshot)
        extra = {"route_count_mode": route_prompt.MODE, "route_counts": snapshot}
    cause = {
        "object": "boutique/Deployment/checkoutservice",
        "role": "primary",
        "mechanism": "unknown",
        "cause": "unknown",
        "confidence": "medium",
        "explains": statement,
        "evidence": [],
        "alternatives": [],
    }
    answer = json.dumps(
        {"root_causes": [cause], "not_causes": [], "unexplained": [], "explanation": ""}, ensure_ascii=False
    )
    tool = "fetch_pod_logs"
    args = json.dumps({"namespace": "boutique", "pod_name": "frontend-synthetic"})
    call = {"id": "one", "function": {"name": tool, "arguments": args}}
    return {
        **extra,
        "before": stats,
        "prompt_version": "v4",
        "prompt": prompt,
        "messages": [
            {"role": "user", "content": prompt},
            {"role": "assistant", "tool_calls": [call]},
            {"role": "tool", "name": tool, "tool_call_id": "one", "content": "no data"},
            {"role": "assistant", "content": answer},
        ],
        "tool_calls": [
            {"tool_call_id": "one", "tool_name": tool, "result": {"status": "no_data", "data": "no data"}}
        ],
        "result": answer,
    }


def _decision(total, lower, upper):
    if not total:
        return "unknown"
    if upper < total:
        return "no"
    return "yes" if lower == total else "unknown"


def _oracle(buckets, kind, op):
    n = k = slow = both = 0
    for row in buckets:
        ge = row["ms"] >= 180 if op == "≥" else row["ms"] > 180
        count = row["count"]
        n += count
        k += count * row["checkout"]
        slow += count * ge
        both += count * (row["checkout"] and ge)
    total = slow if kind == "only_checkout" else k
    return n, total, both, _decision(total, both, both)


def _verify_draft(draft, kind, op, n, total, both, statement):
    if draft is None:
        return False
    (field,) = draft["fields"]
    if kind == "only_checkout":
        detail = f"耗时 {op}180 毫秒的 {total} 笔中，{both} 笔为下单尝试，{total - both} 笔来自其他接口"
    else:
        complement = "≤" if op == ">" else "<"
        detail = (
            f"{total} 笔下单尝试中，{both} 笔耗时 {op}180 毫秒，另有 {total - both} 笔耗时 {complement}180 毫秒"
        )
    if (
        not 0 <= both < total
        or field["field"] != "root_causes.0.explains"
        or field["before"] != statement
        or field["after"] != f"本次路由表共计 {n} 笔请求，{detail}。"
    ):
        raise ValueError("unexpected edit")
    return True


def _test(stats, snapshot, buckets, kind, op):
    statement = CLAIMS[kind].format(op=op)
    ordinary = _record(stats, None, statement)
    raw = _record(stats, snapshot, statement)
    trace = trajectory.review(raw)
    view = route_review.inspect(raw, trace)
    if not view or view["visible_from"] != 1 or view["report_turn"] != 2:
        raise ValueError("unexpected evidence timeline")
    (item,) = view["checks"]
    n, total, both, truth = _oracle(buckets, kind, op)
    for key, expected in (("total", total), ("exceptions", total - both)):
        low, high = item[key]
        if not low <= expected <= high:
            raise ValueError("reported interval excludes generated data")
    if item["decision"] not in ("unknown", truth) or item["kind"] != kind:
        raise ValueError("decision disagrees with generated data")
    if route_review.inspect(ordinary, trajectory.review(ordinary)) or wording.preview(ordinary, None):
        raise ValueError("baseline acquired a route table")
    plan = wording.plan(raw, trace, None, None, None)
    draft = wording.preview(raw, plan)
    edited = _verify_draft(draft, kind, op, n, total, both, statement)
    if edited and (item["decision"] != "no" or plan["edits"][0]["basis"] != "prompt.routes"):
        raise ValueError("draft lacks visible evidence")
    before = None
    if op == "≥":
        # The ordinary monitor already constrains some statements via ranks.
        public = sample_proof._public(ordinary, stats)
        bounds = matched_bounds.infer(public, []) if public else None
        if bounds:
            before = _decision(total, bounds["low"], bounds["high"])
        elif not stats["slow_180ms"]:
            before = _decision(total, 0, 0)
        if before not in ("unknown", truth):
            raise ValueError("ordinary observation mismatch")
    return {
        "truth": truth,
        "initial_without_table": before,
        "with_table": item["decision"],
        "total": total,
        "exceptions": total - both,
        "draft": edited,
    }


def reproduce():
    summary = {}
    rows = {}
    skips = Counter()
    for name, witness, pair in witnesses._trials():
        if pair is None:
            skips[witness["abstain"]] += 1
            continue
        if pair[0][0] != pair[1][0]:
            raise ValueError("ordinary pilot inputs differ")
        rows[name] = {}
        for kind in CLAIMS:
            for op, tag in (("≥", "ge"), (">", "gt")):
                key = f"{kind}_{tag}"
                counts = summary.setdefault(key, Counter())
                sides = [
                    _test(stats, snap, witness[arm]["buckets"], kind, op)
                    for (stats, snap), arm in zip(pair, witnesses.SIDES, strict=True)
                ]
                rows[name][key] = sides
                for side in sides:
                    truth, verdict = side["truth"], side["with_table"]
                    counts[{"yes": "supported", "no": "refuted", "unknown": "empty"}[truth]] += 1
                    counts["drafts"] += side["draft"]
                    counts["unresolved_nonempty"] += verdict == "unknown" and truth != "unknown"
                    if op == "≥":
                        counts["resolved_from_summary"] += side["initial_without_table"] != "unknown"
                        counts["newly_resolved"] += (
                            side["initial_without_table"] == "unknown" and verdict != "unknown"
                        )
                if {s["truth"] for s in sides} == {"yes", "no"}:
                    counts["opposite_pairs"] += 1
                    counts["switched_correctly"] += all(s["truth"] == s["with_table"] for s in sides)
                    counts["only_false_side_edited"] += all(s["draft"] == (s["truth"] == "no") for s in sides)
    return {
        "synthetic": True,
        "pairs": len(rows),
        "abstentions": dict(skips),
        "summary": summary,
        "results": rows,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new file")
    result = reproduce()
    with args.out.open("x", encoding="utf-8", newline="\n") as dest:
        dest.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
