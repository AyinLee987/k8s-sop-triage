"""One possible query substitution in serial AddItem, with and without a coverage guarantee."""

from __future__ import annotations

import argparse
import json
from itertools import permutations
from pathlib import Path
from subprocess import SubprocessError

from triage import cart_segment_review as review
from triage import holmes_io

from . import cart_segments_capture as lab
from . import upstream


def _require(condition):
    if not condition:
        raise ValueError("inconsistent AddItem protocol")


def _measure(row):
    """Evaluator only. Reject incomplete operations and malformed or overlapping spans.

    A valid internal gap is measured as unassigned time. No guarantee about
    continuity is supplied to the ordinary planner even when this gap is zero.
    """
    keys = {"outer", "caller", "store", "read", "write"}
    constants = {"sequence": "RW", "reads": 1, "writes": 1, "commits": 1, "before": 2, "after": 4}
    _require(isinstance(row, dict) and row.keys() == (keys | constants.keys() | {"request"}))
    _require(isinstance(row["request"], str) and bool(row["request"].strip()))
    _require(holmes_io._same_json({k: row[k] for k in constants}, constants))
    for key in keys:
        span = row[key]
        _require(
            isinstance(span, list)
            and len(span) == 2
            and all(type(t) is int and t >= 0 for t in span)
            and span[0] <= span[1]
        )
    a, b = row["outer"]
    c, d = row["store"]
    _require(row["caller"] == [a, c] and d == b)
    _require(row["read"][0] == c and row["write"][1] == d)
    gap = row["write"][0] - row["read"][1]
    _require(gap >= 0)
    values = {k: row[k][1] - row[k][0] for k in keys}
    actual = {p: (gap if p == "gap" else values[p]) for p in review.PHASES}
    _require(sum(actual.values()) == b - a)
    return values, actual


def _probe(row):
    # Each arm can read only the one capture bound here. The capability is
    # fresh for each arm and checked before any value reaches the planner.
    values, _ = _measure(row)
    token = object()

    def read(op):
        _require(op in review.SOURCES)
        return token, op, values[op]

    return values["outer"], token, read


def replay(total, token, read, original, *, repair=False, adjacent=False):
    """No condition identifier or complete timing vector crosses this boundary."""
    _require(type(token) is object and callable(read) and isinstance(original, (list, tuple)))
    history, steps = [], []
    budget = len(original)
    _require(1 <= budget <= len(review.SOURCES))
    _require(all(op in review.SOURCES for op in original) and len(set(original)) == budget)
    for op in original:
        plan = review.at_dispatch(total, history, op, budget=budget, adjacent=adjacent)
        taken = plan["replacement"] if repair and plan["loses_guarantee"] else op
        reply = read(taken)
        _require(isinstance(reply, tuple) and len(reply) == 3)
        scope, source, value = reply
        _require(scope is token and source == taken)
        history.append((taken, value))
        result = review.infer(total, history, adjacent=adjacent)
        steps.append({**plan, "taken": taken, "ms": value, "remaining": result["assignments"]})
    return {"steps": steps, "final": result}


def _supports(actual):
    return [k for k in review.PHASES if actual[k] > 0]


def _case(row, *, adjacent):
    values, truth = _measure(row)
    _require(not adjacent or truth["gap"] == 0)
    actions = ("store", "caller") if adjacent else ("store", "caller", "write")
    old = replay(*_probe(row), actions, adjacent=adjacent)
    new = replay(*_probe(row), actions, adjacent=adjacent, repair=True)
    _require(old["steps"][0] == new["steps"][0])
    changed = []
    for step, (left, right) in enumerate(zip(old["steps"], new["steps"], strict=True), 1):
        if left["taken"] != right["taken"]:
            _require(left["loses_guarantee"] and left["replacement"] == right["taken"])
            changed.append(step)
    _require(changed in ([], [2]))
    for result in (old["final"], new["final"]):
        _require(_supports(truth) in result["causes"])
        _require(result["answer_ms"] is None or result["answer_ms"] == truth)
    _require(new["final"]["answer_ms"] == truth)
    # Test prior is deliberately wrong on some conditions. No model produced it.
    initial = ["caller"] if values["outer"] else []
    actual = _supports(truth)
    edit = "keep" if initial == actual else "add" if set(initial) < set(actual) else "replace"
    return {
        "case": row["request"],
        "total_ms": values["outer"],
        "old": old,
        "new": new,
        "guarantee_lost_at": next(iter(changed), None),
        "resolved_by_substitution_at": changed[0] if changed and old["final"]["answer_ms"] is None else None,
        "initial_guess": initial,
        "edit": edit,
    }


def _orders(rows, budget, adjacent):
    """Compare every fixed order at the same budget, including store/caller aliases."""
    outcomes = []
    for ops in permutations(review.SOURCES, budget):
        exact = 0
        for row in rows:
            _, truth = _measure(row)
            result = replay(*_probe(row), ops, adjacent=adjacent)["final"]
            _require(_supports(truth) in result["causes"])
            _require(result["answer_ms"] is None or result["answer_ms"] == truth)
            exact += result["answer_ms"] == truth
        outcomes.append({"order": list(ops), "resolved": exact})
    return outcomes


def _track(rows, *, adjacent):
    cases = [_case(row, adjacent=adjacent) for row in rows]
    budget = len(cases[0]["old"]["steps"])
    totals = {
        "cases": len(cases),
        "per_arm": budget,
        "changed_queries": sum(r["guarantee_lost_at"] is not None for r in cases),
        "old_resolved": sum(r["old"]["final"]["answer_ms"] is not None for r in cases),
        "new_resolved": sum(r["new"]["final"]["answer_ms"] is not None for r in cases),
        "resolved_after_change": sum(r["resolved_by_substitution_at"] is not None for r in cases),
        "already_resolved_despite_risk": sum(
            r["guarantee_lost_at"] is not None and r["resolved_by_substitution_at"] is None for r in cases
        ),
        **{key: sum(r["edit"] == key for r in cases) for key in ("keep", "add", "replace")},
    }
    return {
        "assume_adjacent": adjacent,
        "summary": totals,
        "orders": _orders(rows, budget, adjacent),
        "replays": cases,
    }


def _hindsight(rows):
    """Post-hoc ceilings on this cohort. Never passed to the planner.

    With an unobserved store gap, two independent measurements resolve a
    case iff all mass is already in the two known components. Group by exactly
    what a decision maker can see before selecting each query. Allow the
    evaluator to pick the best action for a whole group using the answers.
    """
    facts = [_measure(r)[0] for r in rows]

    def maximum(group, left, ops):
        if len(ops) == 2:
            return sum(
                v["outer"]
                == sum(
                    v[k] for k in ("caller", "read", "write") if k in ops or (k == "caller" and "store" in ops)
                )
                for v in group
            )
        # The first read may depend on total, the second on total and
        # the value returned by the first read, never on case id or order.
        key = ops[-1] if ops else "outer"
        return sum(
            max(maximum([v for v in group if v[key] == n], left - {s}, ops + (s,)) for s in left)
            for n in {v[key] for v in group}
        )

    return {
        "best_adaptive_on_these_rows": maximum(facts, set(review.SOURCES), ()),
        "best_with_case_known_before_reads": sum(
            any(maximum([v], set(), ops) for ops in permutations(review.SOURCES, 2)) for v in facts
        ),
    }


def _challenge(rows):
    """Show the cost of a false continuity assumption, separately from usable evidence."""
    comparisons = []
    for anchor_index, gap_index in ((5, 9), (2, 10), (5, 11)):
        anchor, changed = rows[anchor_index], rows[gap_index]
        baseline = replay(*_probe(anchor), ("store", "read"))
        same = replay(*_probe(changed), ("store", "read"))
        _require(baseline == same and same["final"]["answer_ms"] is None)
        naive = replay(*_probe(changed), ("store", "read"), adjacent=True)["final"]["answer_ms"]
        _, known = _measure(anchor)
        values, actual = _measure(changed)
        _require(known == naive and actual != naive and actual["gap"] > 0)
        comparisons.append(
            {
                "reference": anchor["request"],
                "challenge": changed["request"],
                "visible_ms": {key: values[key] for key in ("outer", "store", "read")},
                "possible_splits": same["final"]["assignments"],
                "wrong_if_forced_write_ms": naive["write"],
                "observed_write_ms": actual["write"],
                "unassigned_ms": actual["gap"],
            }
        )
    return comparisons


def evaluate(rows):
    # The protocol fixes cohorts before scoring. Never drop an awkward row
    # or infer continuity from the absence of an observed gap in a prefix.
    rows = lab.validate(b"CART_SEGMENTS=" + json.dumps({"rows": rows}, allow_nan=False).encode("utf8"))
    return {
        "version": 2,
        "revision": upstream.REVISION,
        "units": "protocol_ms",
        "reads": "one duration per query from a frozen synthetic call, outer total given",
        "verified_adjacent": _track(rows[:9], adjacent=True),
        "allow_internal_gap": _track(rows, adjacent=False),
        "two_reads_without_guarantee": _orders(rows, 2, False),
        "two_read_hindsight_bound": _hindsight(rows),
        "indistinguishable": _challenge(rows),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        parser.error("use a new filename")
    try:
        result = evaluate(lab.capture(args.source))
        data = json.dumps(result, allow_nan=False, indent=2) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(data)
    except (OSError, ValueError, TypeError, KeyError, SubprocessError, RuntimeError):
        parser.exit(2, "Cannot verify AddItem timing experiment or write the report.\n")
    print(json.dumps({k: result[k]["summary"] for k in ("verified_adjacent", "allow_internal_gap")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
