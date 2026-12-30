"""R295. Compare log-only decisions with same-order forwarding measurements.

A decision names a set of phases (C, E, R), "N" for no slow phase or None
for an unresolved order. All decisions use integer nanoseconds. Only the
scorer sees the planned arm, never the measured injection duration.
"""

from collections import defaultdict
from statistics import median

ARMS = ("N", "C", "E", "R", "CE", "CR")
SIDES = ("A", "B")
TIMES = ("paid_ns", "tail_ns", "cart_ns", "mail_ns")
FIELDS = {"stage", "seq", "side", "arm", *TIMES}
MS = 1_000_000


def log_only(paid_ns, tail_ns, threshold_ns):
    if min(paid_ns, tail_ns) < 0:
        return None
    if paid_ns < threshold_ns:
        return "N"
    return "R" if tail_ns >= threshold_ns else "C"


def cautious(paid_ns, tail_ns, threshold_ns):
    decision = log_only(paid_ns, tail_ns, threshold_ns)
    return None if decision == "C" else decision


def measured(paid_ns, tail_ns, cart_ns, mail_ns, threshold_ns):
    if min(paid_ns, tail_ns) < 0:
        return None
    phases = "C" if cart_ns >= threshold_ns else ""
    if mail_ns >= threshold_ns:
        phases += "R" if tail_ns >= threshold_ns else "E"
    if phases:
        return phases
    return None if paid_ns >= threshold_ns else "N"


def _validate(rows):
    """Fail closed on missing, duplicate, out-of-design or unbalanced orders."""
    if len(rows) != 72:
        raise ValueError("expected 72 scored orders")
    slots = set()
    lanes = defaultdict(list)
    for row in rows:
        if type(row) is not dict or row.keys() != FIELDS:
            raise ValueError("unexpected fields")
        if not all(type(row[k]) is int for k in ("stage", "seq", *TIMES)):
            raise ValueError("expected integer identifiers and intervals")
        if any(row[k] < 0 for k in ("cart_ns", "mail_ns")):
            raise ValueError("negative monotonic interval")
        stage, seq = row["stage"], row["seq"]
        if stage not in range(1, 4) or seq not in range(2, 26) or (stage, seq) in slots:
            raise ValueError("invalid or duplicate stage/seq")
        slots.add((stage, seq))
        if row["side"] not in SIDES or row["arm"] not in ARMS:
            raise ValueError("invalid side or arm")
        lanes[stage, row["side"]].append((seq, row["arm"]))
    for stage in range(1, 4):
        for side in SIDES:
            lane = sorted(lanes[stage, side])
            if len(lane) != 12 or any(
                {arm for _, arm in block} != set(ARMS) for block in (lane[:6], lane[6:])
            ):
                raise ValueError("expected each arm once per six orders per side")


def _decide(row, threshold_ns):
    paid, tail, cart, mail = (row[k] for k in TIMES)
    return {
        "A": log_only(paid, tail, threshold_ns),
        "A_prime": cautious(paid, tail, threshold_ns),
        "B": measured(paid, tail, cart, mail, threshold_ns),
    }


def _metrics(cases, method):
    """Wrong and missed orders can overlap. Abstentions are counted separately."""
    exact = unknown = wrong = missed = control_fp = 0
    wrong_points = missed_points = unresolved_points = 0
    for row, decisions in cases:
        truth = row["arm"]
        decision = decisions[method]
        wanted = set() if truth == "N" else set(truth)
        if decision is None:
            unknown += 1
            unresolved_points += len(wanted)
            continue
        found = set() if decision == "N" else set(decision)
        extra, absent = found - wanted, wanted - found
        exact += found == wanted
        wrong += bool(extra)
        missed += bool(absent)
        wrong_points += len(extra)
        missed_points += len(absent)
        control_fp += truth == "N" and bool(extra)
    return {
        "exact": exact,
        "unknown": unknown,
        "wrong": wrong,
        "missed": missed,
        "wrong_points": wrong_points,
        "missed_points": missed_points,
        "missed_points_including_unknown": missed_points + unresolved_points,
        "control_fp": control_fp,
    }


def _distribution(values):
    return {"min": min(values), "median": median(values), "max": max(values)}


def _group(cases, threshold_ns):
    paid = [r["paid_ns"] for r, _ in cases]
    tail = [r["tail_ns"] for r, _ in cases]
    return {
        "n": len(cases),
        "controls": sum(r["arm"] == "N" for r, _ in cases),
        "negative_tail": sum(t < 0 for t in tail),
        "negative_paid": sum(t < 0 for t in paid),
        "paid_ns": _distribution(paid),
        "tail_ns": _distribution(tail),
        "slow_fast": sum(
            p >= threshold_ns and 0 <= t < threshold_ns
            for p, t in zip(paid, tail, strict=True)
        ),
        **{method: _metrics(cases, method) for method in ("A", "A_prime", "B")},
    }


def _groups(cases, threshold_ns):
    return {
        "overall": _group(cases, threshold_ns),
        "arms": {
            arm: _group([c for c in cases if c[0]["arm"] == arm], threshold_ns)
            for arm in ARMS
        },
    }


def _at_threshold(rows, threshold_ms):
    threshold_ns = threshold_ms * MS
    cases = [(r, _decide(r, threshold_ns)) for r in rows]
    sides = {
        s: _groups([c for c in cases if c[0]["side"] == s], threshold_ns) for s in SIDES
    }
    # Two separate counts for each of four cells. Do not pool sides or arms.
    required = 5
    cells = {}
    for side in SIDES:
        cells[side] = {}
        for arm in ("C", "E"):
            group = sides[side]["arms"][arm]
            shape, exact = group["slow_fast"], group["B"]["exact"]
            cells[side][arm] = {
                "n": group["n"],
                "slow_fast": shape,
                "B_exact": exact,
                "passed": shape >= required and exact >= required,
            }
    return {
        "threshold_ms": threshold_ms,
        **_groups(cases, threshold_ns),
        "sides": sides,
        "gate": {
            "required_per_cell": required,
            "cells": cells,
            "passed": all(
                cell["passed"] for side in cells.values() for cell in side.values()
            ),
        },
    }


def summarize(rows):
    """Score the complete experiment. The 100 ms result is sensitivity only."""
    rows = list(rows)
    _validate(rows)
    return {
        "n": len(rows),
        "negative_tail": sum(row["tail_ns"] < 0 for row in rows),
        "negative_paid": sum(row["paid_ns"] < 0 for row in rows),
        "primary_ms": 50,
        "thresholds": {str(ms): _at_threshold(rows, ms) for ms in (50, 100)},
    }
