"""Check per-rank removal bounds against two collectors using synthetic data only.

Each endpoint is a separate population. The requested checkout is the only
500 and the only card refusal. No synthetic request or session IDs are exported.
"""

from __future__ import annotations

import json
from collections import Counter
from statistics import median
from types import SimpleNamespace

from scripts import monitor_counterfactual as legacy
from triage import rank_removal, remediate
from triage.kube import KubeResult


def _cap(stats, removed_ms, extra):
    if (
        not isinstance(stats, dict)
        or stats.get("legacy_possible") is not True
        or stats.get("current_template", False) is not False
        or type(stats.get("requests")) is not int
        or type(stats.get("orders")) is not int
        or not 2 <= stats["orders"] <= stats["requests"] <= legacy.MAX_REQUESTS
        or not isinstance(extra, (list, tuple))
        or len(extra) >= stats["orders"]
    ):
        raise ValueError("unsupported legacy population")
    durations = (removed_ms, *extra, *(stats.get(key) for key in rank_removal.METRICS))
    if any(type(t) not in (float, int) or not 0 <= t < 2**52 or int(t) != t for t in durations):
        raise ValueError("expected integer milliseconds")
    return max(180, *map(int, durations))


def _measure(events):
    historical = legacy._historical(events, 0)
    historical.pop("seconds")
    body = "\n".join(map(json.dumps, events))
    current = remediate.observe(
        SimpleNamespace(_run=lambda *_: KubeResult(True, body)),
        "2000-01-01T00:00:00Z",
        min_seconds=0,
        max_seconds=0,
    )
    if (
        current.get("observation_error")
        or current["invalid_requests"]
        or current["duplicate_requests"]
        or current["legacy_card_rejected"]
        or any(current[key] != v for key, v in historical.items() if key != rank_removal.CHECKOUT)
    ):
        raise ValueError("unexpected collector difference")
    orders = [
        row["http.resp.took_ms"]
        for row in events
        if row["message"] == "request complete" and row["http.req.path"] == remediate.CHECKOUT
    ]
    if current["checkout_p50_ms"] != median(orders):
        raise ValueError("incorrect arithmetic median")
    return {**historical, "current_checkout_p50_ms": current["checkout_p50_ms"]}


def _case(stats, removed_ms, extra, cap, key, value):
    groups = rank_removal.witness(stats, removed_ms, key, value, extra_orders=extra, cap=cap)
    if not groups:
        raise ValueError("missing endpoint witness")
    orders = Counter()
    compressed = []
    for ms, checkout, other in groups:
        if any(type(v) is not int or v < 0 for v in (ms, checkout, other)) or ms > cap or not checkout + other:
            raise ValueError("invalid duration group")
        orders[ms] += checkout
        for is_order, count in ((True, checkout), (False, other)):
            if count:
                compressed.append({"ms": ms, "checkout": is_order, "count": count})
    if sum(b["count"] for b in compressed) != stats["requests"] or Counter((removed_ms, *extra)) - orders:
        raise ValueError("missing required checkout or incorrect population size")

    # The synthetic event builder assigns the refusal to its preferred
    # duration first. Only that priority changes, never the original ranks.
    buckets, events = legacy._events(
        {"failed": 1, "http_5xx": 1, "card_refusals": 1},
        {"checkout_p50_ms": removed_ms},
        {"buckets": compressed},
    )
    for row in events:
        row["http.req.method"] = "POST" if row["http.req.path"] == remediate.CHECKOUT else "GET"
        row["timestamp"] = "2000-01-01T00:01:00Z"
        row["severity"] = "error" if row["message"] == "request error" else "debug"
    (rejected,) = [r for r in events if r["message"] == "request error"]
    ref = rejected["http.req.id"]
    (failed,) = [r for r in events if r["message"] == "request complete" and r["http.req.id"] == ref]
    if failed["http.resp.took_ms"] != removed_ms or failed["http.resp.status"] != 500:
        raise ValueError("wrong rejected checkout")
    retained = [r for r in events if r["http.req.id"] != ref]
    before, after = _measure(events), _measure(retained)
    if any(before[k] != stats[k] for k in rank_removal.METRICS) or after[key] != value:
        raise ValueError("rank mismatch")
    for dropped, measurement in enumerate((before, after)):
        expected = {
            "requests": stats["requests"] - dropped,
            "checkout_attempts": stats["orders"] - dropped,
            "slow_180ms": stats["slow"] - dropped * int(removed_ms >= 180),
            "http_500": 1 - dropped,
            "checkout_failed": 1 - dropped,
            "card_rejected": 1 - dropped,
        }
        if any(measurement[k] != v for k, v in expected.items()):
            raise ValueError("counter mismatch")
    return {"value": value, "buckets": buckets, "before": before, "after": after}


def endpoints(stats, removed_ms, *, extra_orders=()):
    """Replay eight endpoints, capping durations at the largest input or 180 ms."""
    cap = _cap(stats, removed_ms, extra_orders)
    bounds = rank_removal.solve(stats, removed_ms, extra_orders=extra_orders, cap=cap)
    if not bounds:
        raise ValueError("no feasible removal")
    if bounds != rank_removal.solve(stats, removed_ms, extra_orders=extra_orders, cap=cap + 1):
        raise ValueError("unobserved tail could change the endpoints")
    cases = {
        key: {
            side: _case(stats, removed_ms, extra_orders, cap, key, value)
            for side, value in zip(legacy.SIDES, bounds[key], strict=True)
        }
        for key in rank_removal.METRICS
    }
    return {
        "synthetic": True,
        "cap_ms": cap,
        "removed_ms": removed_ms,
        "extra_orders": list(extra_orders),
        "bounds": bounds,
        "cases": cases,
    }
