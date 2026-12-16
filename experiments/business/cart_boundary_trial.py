"""Replay bounded evidence choices from verified, independent in-memory cart boundary controls."""

from __future__ import annotations

import argparse
import json
from itertools import combinations
from pathlib import Path

from triage import cart_path_review as planner
from triage import holmes_io

from . import cart_boundary as lab

BASELINE = ("addresses", "dialed", "admitted")


def _worlds(archive):
    if (
        not isinstance(archive, dict)
        or set(archive) != {"version", "revision", "repeats", "note", "cases", "cumulative"}
        or archive["note"] != lab.NOTE
        or type(archive.get("version")) is not int
        or archive["version"] != 1
        or archive.get("revision") != lab.upstream.REVISION
        or type(archive.get("repeats")) is not int
        or not 1 <= archive["repeats"] <= 20
    ):
        raise ValueError("unverified boundary version")
    rows = lab.verified(archive.get("cases"))
    if not holmes_io._same_json(archive.get("cumulative"), lab.indistinguishable(rows)):
        raise ValueError("inconsistent projections")
    return tuple(
        planner.World(r["case"], tuple(r[op] for op in planner.SOURCES))
        for r in rows
        if r["http"] == 500 and r["catalog"] == "OK" and r["cart"] == "Unavailable"
    )


def _replay(worlds, available, observe, fixed=()):
    """Only the evaluator can see the active control. The decision receives a prefix and shared alternatives."""
    history = []
    steps = []
    state = planner.decide(worlds, available, history)
    while state["next"]:
        op = fixed[len(history)] if len(history) < len(fixed) else state["next"]
        value = observe(op)
        history.append((op, value))
        future = planner.decide(worlds, available, history)
        steps.append(
            {
                "step": len(history),
                "op": op,
                "observation": value,
                "remaining": len(future["possible"]),
                "redundant": value is not None and len(future["possible"]) == len(state["possible"]),
                "budget_risk": future["budget_risk"],
            }
        )
        state = future
    return {
        "steps": steps,
        "possible": state["possible"],
        "answer": state["answer"],
        "units_in_lab": state["units_in_lab"],
        "exhausted": state["exhausted"],
    }


def _compare(worlds, active):
    original = _replay(worlds, planner.SOURCES, active.read, BASELINE)
    fixed = _replay(worlds, planner.SOURCES, active.read, BASELINE[:1])
    efficient = _replay(worlds, planner.SOURCES, active.read)
    risk = next((s["step"] for s in original["steps"] if s["budget_risk"]), None)
    return {
        "case": active.case,
        "first_risk": risk,
        "fixed_order": original,
        "keep_first": fixed,
        "adaptive": efficient,
    }


def _summary(cases, key):
    correct = calls = unknown = 0
    for case in cases:
        outcome = case[key]
        if case["case"] not in outcome["possible"]:
            raise ValueError("excluded actual control")
        if outcome["answer"] is None:
            unknown += 1
        elif outcome["answer"] == case["case"]:
            correct += 1
        else:
            raise ValueError("unsupported decision")
        calls += len(outcome["steps"])
    return {"resolved": correct, "unknown": unknown, "calls": calls}


def _subsets(worlds):
    checks = []
    for size in range(len(planner.SOURCES) + 1):
        for visible in combinations(planner.SOURCES, size):
            known = effect = calls = worst = 0
            for active in worlds:
                observed = _replay(worlds, visible, active.read)
                # Verify the answer against an independent full projection, including unavailable sources.
                all_allowed = [w for w in worlds if all(w.read(k) == active.read(k) for k in visible)]
                amounts = {w.read("units") for w in all_allowed}
                if (
                    observed["possible"] != [w.case for w in all_allowed]
                    or observed["units_in_lab"] != (next(iter(amounts)) if len(amounts) == 1 else None)
                    or observed["answer"] != (active.case if len(all_allowed) == 1 else None)
                    or not observed["exhausted"]
                ):
                    raise ValueError("did not reach the strongest observable partition")
                known += observed["answer"] is not None
                effect += observed["units_in_lab"] is not None
                calls += len(observed["steps"])
                worst = max(worst, len(observed["steps"]))
            checks.append(
                {
                    "available": list(visible),
                    "resolved": known,
                    "effect_known_in_lab": effect,
                    "reads": calls,
                    "worst": worst,
                }
            )
    return checks


def evaluate(archive):
    worlds = _worlds(archive)
    rows = [_compare(worlds, w) for w in worlds]
    return {
        "version": 1,
        "revision": archive["revision"],
        "note": "仅比较本次五个同症状的实验条件。每次读取一个完整字段，未知信息不作为否定证据。未调用实际模型、线上集群或再次加购。",
        "budget": planner.BUDGET,
        "summary": {k: _summary(rows, k) for k in ("fixed_order", "keep_first", "adaptive")},
        "replays": rows,
        "visibility": _subsets(worlds),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--capture", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a new filename")
    try:
        result = evaluate(holmes_io.read_response(args.capture))
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        parser.exit(2, "Cannot verify local experiment or write the review.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
