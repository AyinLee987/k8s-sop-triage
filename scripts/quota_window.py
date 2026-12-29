"""R241. Compare quota evidence against the intended window, not request-level causality."""

from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from itertools import pairwise
from pathlib import Path

from scripts import cart_limit_replay as source

h, need = source.h, source.require
LOCK = "ff5edbdced330a595f3e7e6eccbce8935e53d6d061c7d7a618252f1ee2f3aa87"


def measurements(data):
    replay = source.replay(data)
    need(replay["eligible"] and all(w["valid"] for w in replay["windows"]))
    rows = []
    for stage, w in enumerate(replay["windows"], 1):
        raw = data[stage - 1]
        # Each limit is independently checked at all three reads by source.window.
        bounds = [s[k][:2] for s in raw["readings"] for k in ("leaf", "parent")]
        need(len(bounds) == 6 and all(a == bounds[0] for a in bounds))
        quota, period = bounds[0]
        need((1000 * quota) % period == 0)
        cpu = 1000 * quota // period
        need(cpu in (30, 300))
        row = {
            "stage": stage,
            "planned": source.c.ORDER[stage - 1],
            "m": cpu,
            "leaf": w["test"]["leaf"][:2],
            "parent": w["test"]["parent"][:2],
            "post95_ns": w["client"]["post_ns"][1],
            "full95_ns": w["client"]["elapsed_ns"][1],
            "wall_reversals": w["wall_reversals"],
        }
        rows.append(row)
    return rows


def positive(row):
    return row["leaf"][0] > 0 and row["parent"][0] > 0


def diagnose(row):
    if row is None:
        return None
    if row["m"] == 300:
        return False
    need(row["m"] == 30)
    return True if positive(row) else None


def compare(then, now):
    expected = then["planned"] == "A"
    predictions = {
        "latest_limit": now["m"] == 30,
        "latest_with_counts": diagnose(now),
        "aligned": diagnose(then),
        "unavailable": diagnose(None),
    }

    def classify(value):
        if value is None:
            return "unknown"
        if value == expected:
            return "correct"
        return "false_hold" if value else "missed"

    return {key: classify(v) for key, v in predictions.items()}


def summarize(rows):
    pairs = [
        {
            "at": a["stage"],
            "direction": a["planned"] + b["planned"],
            "results": compare(a, b),
        }
        for a, b in pairwise(rows)
    ]
    totals = {
        k: dict(Counter(x["results"][k] for x in pairs)) for k in pairs[0]["results"]
    }
    return {
        "measurements": rows,
        "pairs": pairs,
        "totals": totals,
        "both_observed": any(row["m"] == 30 and positive(row) for row in rows)
        and any(
            row["m"] == 300 and not row["parent"][0] and not row["leaf"][0]
            for row in rows
        ),
    }


def check(folder=None):
    raw = h.get(source.FILE)
    need(h.digest(raw) == LOCK)
    if folder is not None:
        need(source.export(folder) == raw)
    return summarize(measurements(raw))


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--source", type=Path)
    print(h.encode(check(p.parse_args().source)))
