"""Falsify frozen cart-path decisions with two new upstream gRPC controls."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from triage import cart_path_evidence as evidence
from triage import cart_path_review as frozen
from triage import holmes_io

from . import cart_boundary as lab
from . import cart_boundary_trial as trial
from . import catalog_path

TEST = "TestCartChallenges"
PREFIX = "CART_CHALLENGES="
NEW = ("config_rejected", "post_handler")
FIELDS = (*lab.FIELDS, "resolver_ack", "method_status")
FINDINGS = {
    "empty_resolver": "empty_update_rejected",
    "dial_failed": "dial_without_admission",
    "intercepted": "admission_without_method",
    "before_write": "method_error_without_units",
    "after_write": "method_error_with_units",
    "config_rejected": "nonempty_update_rejected",
    "post_handler": "method_ok_with_units",
}
POLICIES = {"fixed_order": trial.BASELINE, "keep_first": trial.BASELINE[:1], "adaptive": ()}


def capture(source):
    with catalog_path._run_fixture(source, TEST) as (_, proc):
        return catalog_path._read_result(proc, TEST, PREFIX)


def verified(rows, baseline):
    # Validate the original seven against a separate pre-challenge capture.
    expected = {}
    for row in lab.verified(baseline["cases"]):
        ack = {"catalog_error": "none", "empty_resolver": "rejected"}.get(row["case"], "accepted")
        method = row["cart"] if row["handled"] else "none"
        expected[row["case"]] = dict(row, resolver_ack=ack, method_status=method)
    expected["config_rejected"] = dict(expected["empty_resolver"], case="config_rejected", addresses=1)
    expected["post_handler"] = dict(expected["after_write"], case="post_handler", method_status="OK")
    if type(rows) is not list or len(rows) != len(expected):
        raise ValueError("incomplete cart challenge")
    by_name = {}
    for row in rows:
        if type(row) is not dict or type(row.get("case")) is not str:
            raise ValueError("invalid observation")
        name = row["case"]
        if name in by_name or not holmes_io._same_json(row, expected.get(name)):
            raise ValueError("inconsistent observation")
        by_name[name] = {k: row[k] for k in FIELDS}
    return [by_name[name] for name in expected]


def _frozen(worlds, read, fixed):
    history = []

    def observe(op):
        value = read(op)
        history.append([op, value])
        return value

    try:
        out = trial._replay(worlds, frozen.SOURCES, observe, fixed)
    except ValueError:
        # Only classify a genuine contradiction. Planner errors must fail the experiment.
        if not history or any(all(w.read(k) == v for k, v in history) for w in worlds):
            raise
        return {"history": history, "answer": None, "possible": [], "units_in_lab": None}
    return {"history": history, **{k: out[k] for k in ("answer", "possible", "units_in_lab")}}


def _direct(read):
    history = []
    state = evidence.review(history)
    while state["next"] is not None:
        op = state["next"]
        history.append([op, read(op)])
        state = evidence.review(history)
    return {"history": history, **state}


def _compare(worlds, row):
    case = row["case"]
    original = {}
    for name, fixed in POLICIES.items():
        result = _frozen(worlds, row.__getitem__, fixed)
        answer = result["answer"]
        if not result["possible"]:
            outcome = "contradiction"
        elif answer is None:
            outcome = "unresolved"
        else:
            outcome = "correct" if answer == case else "wrong"
        unseen = [k for k in frozen.SOURCES if k not in dict(result["history"])]
        # Only the evaluator knows what a further read would have shown.
        distinguishing = []
        if answer:
            selected = next(w for w in worlds if w.case == answer)
            distinguishing = [k for k in unseen if row[k] != selected.read(k)]
        original[name] = {**result, "outcome": outcome, "unread_differences": distinguishing}

    direct = _direct(row.__getitem__)
    if direct["finding"] != FINDINGS[case] or direct["status"] != "observed":
        raise ValueError("unexpected direct finding")
    missing = []
    for removed, _ in direct["history"]:
        replay = _direct(lambda k, key=removed: None if key == k else row[k])
        if replay["status"] != "unknown" or replay["finding"] is not None:
            raise ValueError("unsupported decision with missing observation")
        missing.append(removed)
    return {"case": case, "new": case in NEW, "frozen": original, "direct": direct, "missing_checks": missing}


def evaluate(baseline, rows):
    worlds = trial._worlds(baseline)
    controls = verified(rows, baseline)
    comparisons = [_compare(worlds, r) for r in controls if r["case"] in FINDINGS]
    stats = {}
    for policy in POLICIES:
        results = [r["frozen"][policy] for r in comparisons]
        stats[policy] = {
            **{
                k: sum(r["outcome"] == k for r in results)
                for k in ("correct", "wrong", "unresolved", "contradiction")
            },
            "reads": sum(len(r["history"]) for r in results),
        }
    direct = [r["direct"] for r in comparisons]
    stats["direct"] = {
        "verified_findings": len(direct),
        "reads": sum(len(r["history"]) for r in direct),
        "explicit_units": sum(r["units_observed"] is not None for r in direct),
        "missing_abstentions": sum(len(r["missing_checks"]) for r in comparisons),
    }
    return {"summary": stats, "cases": controls, "replays": comparisons}


def run(source, baseline, repeats):
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("invalid run count")
    trial._worlds(baseline)
    result = evaluate(baseline, capture(source))
    for _ in range(repeats - 1):
        if result != evaluate(baseline, capture(source)):
            raise ValueError("inconsistent cart attempts")
    return {
        "version": 1,
        "revision": baseline["revision"],
        "repeats": repeats,
        "note": "旧决策器只知道原有五个条件，新规则在设计时已知两个反例。新规则只描述三项直接观察，不能推出生产根因或重试安全性。所有写入均为模拟计数。",
        **result,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args(argv)
    if args.out.is_symlink() or args.out.exists():
        parser.error("use a new filename")
    try:
        result = run(args.source, holmes_io.read_response(args.baseline), args.repeats)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n")
    except Exception:  # noqa: BLE001 - do not leak compilation logs
        parser.exit(2, "Cannot verify cart challenges or write local evidence.\n")
    print(json.dumps(result["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
