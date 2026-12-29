"""Offline R149 follow-up choices. Only the scorer sees the intervention plan."""

from __future__ import annotations

from copy import deepcopy
from statistics import median

from scripts import checkout_clock_bounds as clock
from scripts.catalog_live_probe import COUNTERS
from scripts.liveness_windows import natural, reconcile

ORDER = "-DTPXQ-QXPTD-"
ORIGINAL = "DPXQ"
SHARED = "TPXQ"
ALL = "D" + SHARED
LIMIT_NS = 100_000_000


def _classify(slow, n):
    if 5 * slow >= 4 * n:
        return "slow"
    if 5 * slow <= n:
        return "fast"
    return "undetermined"


def _probe(p):
    if (
        type(p) is not dict
        or p.keys() != {*COUNTERS, "total", "slow", "decision", "valid", "reason"}
        or p["valid"] is not True
        or p["reason"] != ""
        or any(not natural(p[k]) for k in (*COUNTERS, "slow"))
        or p["failed"]
        or p["unknown"]
        or p["success"] < 4
        or type(p["total"]) not in (int, float)
        or not 0 <= p["total"] < 2**53
    ):
        raise ValueError("unverified liveness interval")
    slow = reconcile(p["count"], p["le"], p["inf"], p["total"], p["success"])
    decision = _classify(slow, p["count"])
    if p["slow"] != slow or p["decision"] != decision:
        raise ValueError("inconsistent probe classification")
    return decision


def judge(business: list[int], probes: dict[str, dict]) -> dict:
    """Choose a first check from one route's twelve durations and five comparisons."""
    if (
        type(business) is not list
        or len(business) != 12
        or not all(natural(ns) for ns in business)
    ):
        raise ValueError("incomplete checkout route")
    slow = sum(ns > LIMIT_NS for ns in business)
    state = _classify(slow, len(business))
    return {
        **_choices(state, probes),
        "slow": slow,
        "median_ms": median(business) / 1e6,
        "business_ns": business.copy(),
    }


def bounded(samples: list[list], probes: dict[str, dict]) -> dict:
    """Recompute every [markers, clocks, elapsed] triple without filling unknowns."""
    if type(samples) is not list or not all(
        type(s) is list and len(s) == 3 for s in samples
    ):
        raise ValueError("incomplete checkout timing evidence")
    interval = clock.bounds([clock.classify(*s) for s in samples])
    return {
        **_choices(interval["business"], probes),
        **interval,
        "samples": deepcopy(samples),
    }


def _choices(state, probes):
    if type(probes) is not dict or probes.keys() != set(ALL):
        raise ValueError("incomplete checkout route")
    states = {key: _probe(probes[key]) for key in ALL}

    def pick(candidates):
        not_fast = [key for key in candidates if states[key] != "fast"]
        if state == "slow" and len(not_fast) == 1 and states[not_fast[0]] == "slow":
            return not_fast[0]
        return None

    return {
        "business": state,
        "success": None,  # All admissible probes succeeded.
        "four": pick(ORIGINAL),
        "five": pick(ALL),
        "probes": deepcopy(probes),
    }


def _score(cases, policy):
    """Credit only a specific correct choice. Count all abstentions separately."""
    original = cart = wrong = unselected = missed = 0
    for target, decision in cases:
        chosen = decision[policy]
        if chosen is None:
            unselected += 1
            missed += target is not None
        elif chosen != target:
            wrong += 1
        elif target == "T":
            cart += 1
        else:
            original += 1
    return {
        "correct": original + cart,
        "wrong": wrong,
        "unselected": unselected,
        "missed": missed,
        "original_correct": original,
        "cart_correct": cart,
    }


def _verified(d, clocked):
    if type(d) is not dict:
        return False
    if clocked:
        return all(
            type(d.get(k)) is int for k in ("lower", "upper", "unknown")
        ) and d == bounded(d.get("samples"), d.get("probes"))
    return (
        type(d.get("slow")) is int
        and type(d.get("median_ms")) is float
        and d == judge(d.get("business_ns"), d.get("probes"))
    )


def summarize(rows: list[dict], *, clocked=False) -> dict:
    """Reject incomplete evidence. Keep valid but unexpected outcomes in the scores."""
    if type(rows) is not list or len(rows) != len(ORDER):
        raise ValueError("expected thirteen checkout windows")
    routes = {"A": [], "B": []}
    controls = []
    probe_count = probe_slow = 0
    business_ok = True
    for stage, (row, delay) in enumerate(zip(rows, ORDER, strict=True), 1):
        if (
            type(row) is not dict
            or row.keys() != {"stage", "delay", "A", "B"}
            or type(row["stage"]) is not int
            or row["stage"] != stage
            or (row["delay"] != delay and not (delay == "-" and row["delay"] is None))
        ):
            raise ValueError("unexpected checkout schedule")
        for side, observations in routes.items():
            decision = row[side]
            if not _verified(decision, clocked):
                raise ValueError("inconsistent checkout judgment")
            # D is imposed on catalog A only. B always has an application wait.
            target = None if delay == "-" or (side == "B" and delay == "D") else delay
            observations.append((target, decision))
            expected = "fast" if side == "A" and delay == "-" else "slow"
            business_ok &= decision["business"] == expected

        a, b = row["A"]["probes"], row["B"]["probes"]
        if any(a[k] != b[k] for k in SHARED):
            raise ValueError("different measurements for a shared probe")
        physical = [*a.values(), b["D"]]
        probe_count += sum(p["count"] for p in physical)
        probe_slow += sum(p["slow"] for p in physical)
        if delay == "-":
            controls.append(
                {
                    "stage": stage,
                    "A": row["A"]["business"],
                    "B": row["B"]["business"],
                    "all_probes_fast": all(p["decision"] == "fast" for p in physical),
                }
            )

    cases = routes["A"] + routes["B"]
    summary = {}
    for policy in ("success", "four", "five"):
        summary[policy] = {
            **_score(cases, policy),
            "by_route": {s: _score(items, policy) for s, items in routes.items()},
        }
    cart_added = sum(
        target == "T" and d["four"] is None and d["five"] == "T" for target, d in cases
    )
    four, five = summary["four"], summary["five"]
    return {
        **summary,
        "passed": (
            business_ok
            and four["original_correct"] == five["original_correct"] == 14
            and four["wrong"] == five["wrong"] == 0
            and cart_added == 4
        ),
        "slow_windows": {
            s: sum(d["business"] == "slow" for _, d in items)
            for s, items in routes.items()
        },
        "cart_added": cart_added,
        "probe_count": probe_count,
        "probe_slow": probe_slow,
        "controls": controls,
    }
