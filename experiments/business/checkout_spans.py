"""Compare SDK and application time boundaries in the same serial checkout fixture."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from statistics import median

from . import checkout_context as context
from .checkout_gap import _ARMS, _CUTOFF_NS, _WAIT_NS

# In this interceptor order, client spans are inside the markers and
# receiver spans enclose the markers. Times share one lab monotonic clock.
_SEQUENCE = (0, 9, 10, 1, 2, 11, 12, 3, 4, 13, 14, 5, 6, 15, 16, 7, 8)


def compare(points):
    if (
        type(points) is not list
        or len(points) != 17
        or any(type(x) is not int or not 0 <= x < 5_000_000_000 for x in points)
        or [points[i] for i in _SEQUENCE] != sorted(points)
    ):
        raise ValueError("invalid or non-nested observation")

    a, b, c, d = points[2:6]
    sa, sb, sc, sd = points[11:15]
    return {
        "marker_gap_ns": d - a,
        "sdk_gap_ns": sd - sa,
        "marker_client_ns": c - b,
        "sdk_client_ns": sc - sb,
        "conversion_tail_ns": sa - a,
        "charge_lead_ns": d - sd,
        "after_conversion_client_ns": b - sb,
        "before_charge_client_ns": sc - c,
    }


def _summarize(rows):
    return {
        "orders": len(rows),
        "median_ns": {k: median(r[k] for r in rows) for k in rows[0]},
        "different_gap_bucket": sum(
            (r["marker_gap_ns"] >= _CUTOFF_NS) != (r["sdk_gap_ns"] >= _CUTOFF_NS) for r in rows
        ),
        "different_client_bucket": sum(
            (r["marker_client_ns"] >= _CUTOFF_NS) != (r["sdk_client_ns"] >= _CUTOFF_NS) for r in rows
        ),
    }


def summarize(rows):
    if type(rows) is not list or len(rows) != 25:
        raise ValueError("expected five rotations of five paired observations")
    compared = [compare(r) for r in rows]
    groups = {key: [] for key in _ARMS}
    for i, item in enumerate(compared):
        groups[_ARMS[(i // 5 + i % 5) % 5]].append(item)
    return {key: _summarize(items) for key, items in groups.items()}


def run(source):
    rows = context._run(source, True, "TestCheckoutSpans")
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
        cli.exit(2, "Could not verify paired checkout boundaries with pinned offline sources.\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
