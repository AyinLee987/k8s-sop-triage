"""Check conditional sample changes in the FL learning cohort, without accessing grades."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from experiments.log_sample import rank_replay
from scripts import monitor_counterfactual, trajectory_cost
from triage import (
    failure_timing,
    frontend_failures,
    holmes_io,
    latency_sensitivity,
    population_ranks,
    rank_removal,
    remediate,
    symptom_scope,
    trajectory,
)


def _check(record, view, extra):
    ranks = population_ranks.read(record)
    evidence = view["if_both_included"] if extra else view["if_included"]
    tests = rank_replay.endpoints(ranks, view["removed_ms"], extra_orders=extra)
    if tests["bounds"] != evidence["historical"]:
        raise ValueError("endpoint cap matters")
    first = monitor_counterfactual._line(record)
    seconds = symptom_scope.monitor(record)["seconds"]
    for cases in tests["cases"].values():
        for sample in cases.values():
            old = sample["before"] | {"seconds": seconds}
            if remediate.describe(old, checkout=True) != first:
                raise ValueError("synthetic population changed the question")
            for index, key in enumerate(("before", "after")):
                data = sample[key]
                for field, reference in (
                    ("requests", "requests"),
                    ("checkout_attempts", "orders"),
                    ("slow_180ms", "slow"),
                ):
                    if data[field] != view[reference][index]:
                        raise ValueError("count mismatch")
                if f"{data['share_slow']:.1%}" != view["display_pct"][index]:
                    raise ValueError("percentage mismatch")
            for field in rank_removal.METRICS:
                lo, hi = tests["bounds"][field]
                if not lo <= sample["after"][field] <= hi:
                    raise ValueError("a realized witness violated another bound")
    for case, value in zip(monitor_counterfactual.SIDES, evidence["arithmetic_checkout_p50_ms"], strict=True):
        if tests["cases"]["checkout_p50_ms"][case]["after"]["current_checkout_p50_ms"] != value:
            raise ValueError("arithmetic median mismatch")
    return tests


def analyse(raw):
    trace = trajectory.review(raw)
    scope = symptom_scope.inspect(raw, trace, frontend_failures.evidence(raw, trace["events"]))
    timing = failure_timing.inspect(raw, trace, scope)
    if not (view := latency_sensitivity.inspect(raw, timing)):
        return None
    result = {"view": view}
    if view["kind"] == "conditional_card":
        result["synthetic"] = {"card_only": _check(raw, view, ())}
        if second := view.get("if_both_included"):
            result["synthetic"]["both"] = _check(raw, view, (second["success_ms"],))
    return result


def reproduce():
    files = list(trajectory_cost.sources(trajectory_cost.DEFAULT))
    results = {}
    for path in files:
        if item := analyse(holmes_io.read_response(path)):
            results[path.stem] = item
    return {"version": 1, "runs": len(files), "notes": len(results), "records": results}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    if args.out.exists() or args.out.is_symlink():
        cli.error("use a new filename")
    result = reproduce()
    with args.out.open("x", encoding="utf8", newline="\n") as dest:
        dest.write(json.dumps(result, indent=2, allow_nan=False) + "\n")
    print(json.dumps({"runs": result["runs"], "notes": result["notes"]}))


if __name__ == "__main__":
    main()
