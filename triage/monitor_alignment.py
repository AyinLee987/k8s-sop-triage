"""Private retrospective check for delayed FL pilot captures. Never feed these times to a reviewer."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from triage import population, population_ranks, sample_match, symptom_scope
from triage.frontend_failures import _ns
from triage.request_sample import category
from triage.trajectory import observation_events
from triage.window_sensitivity import assess, partition

SLACKS = (0, 1, 5, 15, 30)
_NS = 10**9


@dataclass(frozen=True, repr=False)
class _Observed:
    target: int
    offset: int
    group: str
    ms: float
    call: int
    turn: int

    @property
    def order(self):
        return self.group.startswith("order_")


def _read_window(record):
    # The delayed v4 pilot uses a 150-second lookback plus at least one 15-second
    # poll. Without span_from_since the counter is merely accumulated sleep time.
    before = record.get("before")
    if (
        record.get("prompt_version") != "v4"
        or record.get("frame") != "prod"
        or "observed" in record
        or not isinstance(before, dict)
        or before.get("observation_error")
        or type(before.get("seconds")) is not int
        or before["seconds"] < 165
        or not isinstance(before.get("since"), str)
        or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", before["since"])
    ):
        return None
    start = _ns(before["since"])
    bounds = symptom_scope.monitor_bounds(record)
    ranks = population_ranks.read(record)
    if start is None or not bounds or not ranks:
        return None
    stats, checkout = bounds
    # The before record must reproduce the prompt and its original count fields.
    fields = {
        "requests": "requests",
        "slow": "slow_180ms",
        "http_5xx": "http_500",
        "orders": "checkout_attempts",
        "failed": "checkout_failed",
        "seconds": "seconds",
        "card_refusals": "card_rejected",
    }
    if any(type(before.get(field)) is not int or before[field] != stats[k] for k, field in fields.items()):
        return None
    if stats["orders"] and ranks["checkout_p50_ms"] is None:
        return None
    try:
        if not sample_match._measurement(record):
            return None
    except (KeyError, TypeError, OverflowError, ValueError):
        return None
    return start, stats, checkout, ranks


def _slice(rows, stats, checkout, ranks):
    """Coverage and lower bound for this hypothetical set of visible requests."""
    tally = Counter((r.group, r.ms) for r in rows)
    compared = population._summary(tally, stats, checkout, ranks)
    orders = [r for r in rows if r.order]
    x = sorted(r.ms for r in orders)
    k = len(x)
    median_ok = None
    if k and k == stats["orders"]:
        # These FL captures used a rounded upper median. Do not substitute the
        # current two-center estimator for a historical run.
        median_ok = round(x[k // 2]) == ranks["checkout_p50_ms"]
    failed = sum(r.group == "order_5xx" for r in orders)
    slow = sum(r.ms >= 180 for r in orders)
    counted = k == stats["orders"] and k > 0
    return {
        "seen": len(rows),
        "orders": k,
        "failed_orders": failed,
        "slow_orders": slow,
        "http_5xx": sum(r.group.endswith("5xx") for r in rows),
        "unmatched_min": compared["unmatched_min"],
        "order_upper_median_ms": round(x[k // 2]) if k else None,
        "order_median_agrees": median_ok,
        "order_counts_agree": bool(
            counted and median_ok and failed == stats["failed"] and not compared["unmatched_min"]
        ),
        "first_order_turn": min((row.turn for row in orders), default=None),
    }


def _sensitivity(rows, stats, checkout, ranks, width, slack):
    pairs = [(r.target, r.offset) for r in rows]
    groups = [partition(r.offset, width, slack) for r in rows]
    possible = [r for r, g in zip(rows, groups) if g in ("interior", "boundary")]
    core = [r for r, g in zip(rows, groups) if g == "interior"]
    assignment = assess(pairs, width, slack)
    outer = _slice(possible, stats, checkout, ranks)
    inner = _slice(core, stats, checkout, ranks)
    outside = assignment["early"] + assignment["late"]
    # No double-counting: first remove requests incompatible with the widest
    # allowed time interval, then apply the count/rank checks to the remainder.
    return {
        "slack_s": slack,
        **assignment,
        "orders": assess(((r.target, r.offset) for r in rows if r.order), width, slack),
        "interior_unmatched_min": inner["unmatched_min"],
        "possible_unmatched_min": outer["unmatched_min"],
        "outside_or_excess_min": outside + outer["unmatched_min"],
    }


def analyze(record):
    """Run only on the whitelisted historical learning cohort, separately from trace screening."""
    window = _read_window(record)
    if window is None or (events := observation_events(record)) is None:
        return {"state": "abstain"}
    start, stats, checkout, ranks = window
    seen, pages = sample_match._collect(record, events)
    rows = [
        _Observed(target, item.end - start, group, item.ms, call, pages[call]["visible_from"])
        for target, item, call in seen.values()
        if (group := category(item))
    ]
    width = stats["seconds"]
    inside = [r for r in rows if 0 <= r.offset <= width * _NS]
    calls = []
    for call, page in pages.items():
        current = [r for r in rows if r.call == call]
        if not current:
            continue
        calls.append(
            {
                "call": call,
                "visible_from": page["visible_from"],
                "new": len(current),
                "orders": sum(r.order for r in current),
                "nominal": sum(0 <= r.offset <= width * _NS for r in current),
                "nominal_orders": sum(r.order and 0 <= r.offset <= width * _NS for r in current),
                "earlier_orders": sum(r.order and r.offset < 0 for r in current),
                "later_orders": sum(r.order and r.offset > width * _NS for r in current),
                "earlier": sum(r.offset < 0 for r in current),
                "later": sum(r.offset > width * _NS for r in current),
            }
        )
    return {
        "state": "checked",
        "monitor": {
            **{k: stats[k] for k in ("seconds", "requests", "orders", "slow", "failed", "http_5xx")},
            "order_upper_median_ms": ranks["checkout_p50_ms"],
        },
        "visible": _slice(rows, stats, checkout, ranks),
        "nominal": _slice(inside, stats, checkout, ranks),
        "sensitivity": [_sensitivity(rows, stats, checkout, ranks, width, s) for s in SLACKS],
        "calls": calls,
    }
