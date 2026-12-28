"""Assess the GetCart intervention alone, retaining every scheduled call."""

from decimal import Decimal
from statistics import median
from sys import float_info

TIMES = ("start_ms", "elapsed_ms", "wait_ms")
COUNTERS = ("i", "reads", "replies", "extra", "links")
FIELDS = {*TIMES, *COUNTERS, "ok", "empty"}


def _ordered(rows):
    if not isinstance(rows, list) or len(rows) != 150:
        raise ValueError("expected 150 calls")
    for row in rows:
        if not isinstance(row, dict) or row.keys() != FIELDS:
            raise ValueError("invalid call schema")
        if type(row["ok"]) is not bool or type(row["empty"]) is not bool:
            raise ValueError("expected boolean status")
        for key in COUNTERS:
            if type(row[key]) is not int or row[key] < 0:
                raise ValueError(f"invalid {key}")
        for key in TIMES:
            value = row[key]
            if type(value) not in (int, float) or not 0 <= value <= float_info.max:
                raise ValueError(f"invalid {key}")
    ordered = sorted(rows, key=lambda row: row["i"])
    for i, row in enumerate(ordered):
        if row["i"] != i:
            raise ValueError("missing or duplicate call index")
        if i and row["start_ms"] <= ordered[i - 1]["start_ms"]:
            raise ValueError("call starts out of order")
    return ordered


def _counts(rows):
    return {
        "n": len(rows),
        "errors": sum(not row["ok"] for row in rows),
        "nonempty": sum(row["ok"] and not row["empty"] for row in rows),
        "unverified": sum(
            not (row["reads"] == row["replies"] > 0 and row["links"] > 0)
            for row in rows
        ),
        "multiple_reads": sum(row["reads"] > 1 for row in rows),
        "reads": sum(row["reads"] for row in rows),
        "replies": sum(row["replies"] for row in rows),
        "extra": sum(row["extra"] for row in rows),
        "connections": len({row["links"] for row in rows if row["links"]}),
    }


def _bounds(values):
    return [min(values), max(values)]


def _middle(values):
    # Compare thresholds on the decimal observations, before rounding for output.
    return median(Decimal(str(value)) for value in values)


def assess(rows):
    """Return per-phase observations in milliseconds and the business-only verdict.

    The scheduled index fixes membership. Missing evidence is counted per call,
    so an extra reply on another call cannot compensate for a missing reply.
    """
    ordered = _ordered(rows)
    phases, medians, waits = [], [], []
    for offset in (0, 50, 100):
        core = ordered[offset + 10 : offset + 40]
        elapsed = [row["elapsed_ms"] for row in core]
        wait = [row["wait_ms"] for row in core]
        medians.append(_middle(elapsed))
        waits.append(_middle(wait))
        phases.append(
            {
                **_counts(core),
                "median": float(medians[-1]),
                "range": _bounds(elapsed),
                "wait_median": float(waits[-1]),
                "wait_range": _bounds(wait),
                "start_range": [core[0]["start_ms"], core[-1]["start_ms"]],
            }
        )
    before, during, after = medians
    deltas = [during - before, during - after]
    recovery_delta = after - before
    outer = _counts([row for row in ordered if not 10 <= row["i"] % 50 < 40])
    return {
        "supported": (
            all(not (p["errors"] or p["nonempty"] or p["unverified"]) for p in phases)
            and waits[1] >= 150
            and min(deltas) >= 120
            and abs(recovery_delta) <= 30
        ),
        "phases": phases,
        "deltas": [float(value) for value in deltas],
        "recovery_delta": float(recovery_delta),
        "outer_errors": outer["errors"],
        "outer": outer,
    }
