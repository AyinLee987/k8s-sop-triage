"""Measure pair interactions and verify node counts from the public archive grids."""

from __future__ import annotations

from collections import Counter
from itertools import combinations
from statistics import median

from scripts import monitor_restore_transfer as transfer

h, need = transfer.h, transfer.require
DOC = transfer.trial.ROOT / "MONITOR_PAIR_CACHE.json"
DIGEST = "03fffbdc53f3f4e6c8715bac324f28541e1973b8c279f0064dd188b585153061"


def interactions(case):
    values = case["states"]
    stats = Counter()
    n = len(case["pages"])
    for i, j in combinations(range(n), 2):
        x, y, xy = values[1 << i], values[1 << j], values[(1 << i) | (1 << j)]
        add = [a + b - c for a, b, c in zip(x, y, values[0], strict=True)]
        high = [max(a, b) for a, b in zip(x, y, strict=True)]
        stats["pairs"] += 1
        stats["sum_records_wrong"] += add[0] != xy[0]
        stats["sum_wrong"] += add[1:] != xy[1:]
        stats["max_wrong"] += high[1:] != xy[1:]
        stats["sum_alert_wrong"] += (max(add[1:]) > 0) != (max(xy[1:]) > 0)
        stats["max_alert_wrong"] += (max(high[1:]) > 0) != (max(xy[1:]) > 0)
        stats["sum_higher"] += any(x > y for x, y in zip(add[1:], xy[1:], strict=True))
        stats["sum_lower"] += any(x < y for x, y in zip(add[1:], xy[1:], strict=True))
        stats["both_miss"] += (
            x[1:] != values[-1][1:]
            and y[1:] != values[-1][1:]
            and xy[1:] == values[-1][1:]
        )
    return stats


def cohort():
    return {**transfer.trial.archive(), **transfer.archive()}


def summary(data):
    cases = cohort()
    total = Counter()
    estimates = Counter()
    need(cases.keys() == data["cases"].keys())
    for name, d in cases.items():
        block = data["cases"][name]
        n = len(d["pages"])
        pairs = n * (n - 1) // 2
        need(block["pages"] == n and block["pairs"] == pairs)
        need(block["replays"] == 1 + n + pairs + int(n > 2))
        need(block["rebuilt"] == 1 + n + int(n > 1) + block["fallback"])
        need(block["fallback"] in (0, pairs if n > 2 else 0))
        total.update(block)
        estimates.update(interactions(d))
    need(total["index"] == 73 and total["pairs"] == estimates["pairs"])
    ms = data["ms"]
    need(len(ms) == 3 and all(len(row) == 2 and all(x > 0 for x in row) for row in ms))
    return {
        "totals": dict(total),
        "approximation": dict(estimates),
        "median_ms": [median(col) for col in zip(*ms, strict=True)],
    }


if __name__ == "__main__":
    report = h.get(DOC)
    need(h.digest(report) == DIGEST)
    print(h.encode(summary(report)))
