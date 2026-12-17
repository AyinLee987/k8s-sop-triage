"""Localize a controlled pause using one monotonic clock, without a network latency claim."""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path
from statistics import median

from . import checkout_context as context

_WAIT_NS = 50_000_000
_CUTOFF_NS = 30_000_000
_STAGES = ("conversion_return", "checkout", "charge_start", "after_entry")
_ARMS = ("control", *_STAGES)


def measure(points):
    """Classify only the offsets, before consulting the controlled intervention."""
    if (
        type(points) is not list
        or len(points) != 5
        or any(type(x) is not int or x < 0 or x >= 5_000_000_000 for x in points)
        or points != sorted(points)
    ):
        raise ValueError("missing or inconsistent order offsets")
    times = {k: b - a for k, a, b in zip(_STAGES, points[:-1], points[1:], strict=True)}
    gap = points[3] - points[0]
    other = gap - times["checkout"]
    flagged = [k for k, d in times.items() if d >= _CUTOFF_NS]
    if len(flagged) == 1 and (flagged[0] != "after_entry" or gap < _CUTOFF_NS):
        signal = flagged[0]
    elif flagged or gap >= _CUTOFF_NS:
        signal = "mixed"
    else:
        signal = "below_cutoff"
    return {
        "signal": signal,
        "ns": {**times, "gap": gap, "gap_outside_checkout": other, "order": points[-1]},
    }


def summarize(rows):
    if type(rows) is not list or len(rows) != 25:
        raise ValueError("expected five rotations of five controlled orders")
    reviewed = [measure(r) for r in rows]
    groups = {key: [] for key in _ARMS}
    for i, result in enumerate(reviewed):
        arm = _ARMS[(i // 5 + i % 5) % 5]
        groups[arm].append(result)
    summary = {}
    for label, measurements in groups.items():
        offsets = [m["ns"] for m in measurements]
        summary[label] = {
            "orders": len(measurements),
            "signals": dict(sorted(Counter(m["signal"] for m in measurements).items())),
            "long_gap": sum(r["gap"] >= _CUTOFF_NS for r in offsets),
            "tied_gap": sum(r["gap"] == 0 for r in offsets),
            "median_ns": {k: median(r[k] for r in offsets) for k in offsets[0]},
        }
    return summary


def run(source):
    rows = context._run(source, True, "TestCheckoutGap")
    return {
        "revision": context.upstream.REVISION,
        "in_memory_dependencies": True,
        "forwarded": True,
        "wait_ns": _WAIT_NS,
        "cutoff_ns": _CUTOFF_NS,
        "warmup": 3,
        "offsets_ns": rows,
        "groups": summarize(rows),
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    args = cli.parse_args(argv)
    try:
        result = run(args.source)
    except (ValueError, OSError, RuntimeError, subprocess.TimeoutExpired):
        cli.exit(2, "Could not verify checkout timing with pinned offline sources.\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
