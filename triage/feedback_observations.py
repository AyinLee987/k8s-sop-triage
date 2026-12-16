"""Stratify complete matched comparisons by what each initial monitor question actually displayed."""

from __future__ import annotations

from collections import Counter

from triage import feedback_observation_bounds, remediate
from triage.feedback_pairs import transitions

_CELLS = {
    (True, True): "both",
    (True, False): "left_only",
    (False, True): "right_only",
    (False, False): "neither",
}


def _visibility(row):
    # The caller has checked the sealed observation, including error enums, clock and route eligibility.
    stats = row["before"]
    usable = remediate.reliable_observation(stats)
    return {
        "state": "usable" if usable else stats.get("observation_error", "empty"),
        "summary": usable,
        "checkout_p50": usable and stats["checkout_p50_ms"] is not None,
        "route_counts": row.get("route_counts_available"),
    }


def _outcomes(pairs, events):
    if not pairs:
        return None
    return {
        "pairs": len(pairs),
        "questions": len({p.sid for p in pairs}),
        "pass": transitions(
            [(p.sid, p.condition, events[p.left]["pass"], events[p.right]["pass"]) for p in pairs]
        ),
    }


def _measure(pairs, visibility, events, field):
    cells = {key: [] for key in _CELLS.values()}
    available = []
    for pair in pairs:
        left, right = visibility[pair.left][field], visibility[pair.right][field]
        available.append((pair.sid, pair.condition, left, right))
        cells[_CELLS[left, right]].append(pair)
    return {
        "available": transitions(available),
        "rematching": feedback_observation_bounds.bounds(
            (sid, group, left, right, events[p.left]["pass"], events[p.right]["pass"])
            for p, (sid, group, left, right) in zip(pairs, available, strict=True)
        ),
        "by_availability": {name: _outcomes(group, events) for name, group in cells.items()},
    }


def report(pairs, events, batches, key):
    """No new pairing, hint filtering, raw answer reads or substitution in the primary analysis."""
    if not all("observation_sha256" in link for link in key.values()):
        raise ValueError("expected observation-bound grading packet")
    visibility = {code: _visibility(row) for batch in batches.values() for code, row in batch.rows.items()}
    routes = {v["route_counts"] is not None for v in visibility.values()}
    if routes not in ({True}, {False}):
        raise ValueError("inconsistent route experiment")
    states = {}
    for side in ("left", "right"):
        counts = Counter(visibility[getattr(p, side)]["state"] for p in pairs)
        states[side] = dict(sorted(counts.items()))
    return {
        "states": states,
        "summary": _measure(pairs, visibility, events, "summary"),
        "checkout_p50": _measure(pairs, visibility, events, "checkout_p50"),
        "route_counts": _measure(pairs, visibility, events, "route_counts") if True in routes else None,
    }
