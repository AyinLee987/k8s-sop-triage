"""Compare the pilot's single checkout count and full initial route table on fixed diagnoses."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.log_sample import route_trial
from scripts import route_claim_repro as trial
from triage import route_prompt, route_review, trajectory, wording


def _record(stats, snapshot, claim):
    raw = trial._record(stats, None, claim)
    count = route_prompt.compact(stats, snapshot)
    if count is None:
        raise ValueError("compact projection failed")
    section = route_prompt.section(stats, count, mode=route_prompt.COMPACT_MODE)
    if section != route_trial._short(snapshot):
        raise ValueError("not the sentence used by readers")
    prompt = raw["prompt"] + "\n\n" + section
    raw["messages"][0]["content"] = prompt
    raw.update(route_count_mode=route_prompt.COMPACT_MODE, route_counts=count, prompt=prompt)
    return raw


def _inspect(stats, snapshot, buckets, kind, op):
    statement = trial.CLAIMS[kind].format(op=op)
    full = trial._test(stats, snapshot, buckets, kind, op)
    raw = _record(stats, snapshot, statement)
    trace = trajectory.review(raw)
    view = route_review.inspect(raw, trace)
    if (view["visible_from"], view["report_turn"]) != (1, 2) or "slow_5xx" in view["facts"]:
        raise ValueError("invalid scope")
    (item,) = view["checks"]
    n, total, both, truth = trial._oracle(buckets, kind, op)
    if item["kind"] != kind or item["decision"] not in (truth, "unknown"):
        raise ValueError("wrong compact decision")
    if op == "≥" and item["decision"] != truth:
        raise ValueError("not enough evidence for an inclusive claim")
    for key, count in (("total", total), ("exceptions", total - both)):
        low, high = item[key]
        if not low <= count <= high:
            raise ValueError("invalid interval")
    plan = wording.plan(raw, trace, None, None, None)
    preview = wording.preview(raw, plan)
    if preview:
        (edit,) = plan["edits"]
        (field,) = preview["fields"]
        if (
            item["decision"] != "no"
            or edit["basis"] != "prompt.slow_orders"
            or not field["after"].startswith("本次监控共计 ")
        ):
            raise ValueError("incorrect attribution")
        # Check every number and the exact intervention against the same
        # oracle as the full variant after accounting for the new attribution.
        normalized = {**field, "after": field["after"].replace("本次监控共计 ", "本次路由表共计 ", 1)}
        trial._verify_draft({"fields": [normalized]}, kind, op, n, total, both, statement)
    return {
        "truth": truth,
        "full": full["with_table"],
        "short": item["decision"],
        "full_draft": full["draft"],
        "short_draft": bool(preview),
        "total": item["total"],
        "exceptions": item["exceptions"],
        "both_thresholds_refuted": item["both_thresholds_refuted"],
    }


def reproduce():
    summary, items = {}, {}
    for name, witness, pair in trial.witnesses._trials():
        if pair is None or name in items or pair[0][0] != pair[1][0]:
            raise ValueError("unpaired witness")
        checks = items[name] = {}
        for kind in trial.CLAIMS:
            for op, tag in (("≥", "ge"), (">", "gt")):
                key = f"{kind}_{tag}"
                outcomes = checks[key] = [
                    _inspect(stats, table, witness[side]["buckets"], kind, op)
                    for (stats, table), side in zip(pair, trial.witnesses.SIDES, strict=True)
                ]
                counts = summary.setdefault(key, Counter())
                for q in outcomes:
                    counts["nonempty"] += q["truth"] != "unknown"
                    counts["false"] += q["truth"] == "no"
                    for arm in ("full", "short"):
                        counts[arm + "_decided"] += q[arm] != "unknown"
                        counts[arm + "_drafts"] += q[arm + "_draft"]
                    counts["short_lost_decision"] += q["full"] != "unknown" and q["short"] == "unknown"
                    counts["short_lost_draft"] += q["full_draft"] and not q["short_draft"]
                if {q["truth"] for q in outcomes} == {"yes", "no"}:
                    counts["opposite_pairs"] += 1
                    for arm in ("full", "short"):
                        counts[arm + "_both_correct"] += all(q[arm] == q["truth"] for q in outcomes)
                        counts[arm + "_edit_only_false"] += all(
                            q[arm + "_draft"] == (q["truth"] == "no") for q in outcomes
                        )
    if not items:
        raise ValueError("no witness pairs")
    return {"synthetic": True, "pairs": len(items), "summary": summary, "items": items}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new file")
    report = reproduce()
    with args.out.open("x", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(report, indent=2, allow_nan=False) + "\n")
    print(json.dumps(report["summary"]))


if __name__ == "__main__":
    main()
