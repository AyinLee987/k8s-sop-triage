"""Challenge elapsed-time bounds with clock shifts on a local checkout fixture."""

from __future__ import annotations

import argparse
import json
import subprocess
from collections import Counter
from pathlib import Path
from statistics import median

from triage.checkout_bounds import bound_gap

from . import checkout_context as context
from .checkout_gap import _ARMS, _CUTOFF_NS, _WAIT_NS

_SHIFTS_MS = (-200, -20, 0, 20, 200)
_TOLERANCE_NS = 2_000_000


def intervals(points):
    """Project local observations only. Do not use D minus A as an input."""
    if (
        type(points) is not list
        or len(points) != 9
        or any(type(x) is not int or not 0 <= x < 5_000_000_000 for x in points)
        or points != sorted(points)
    ):
        raise ValueError("missing or inconsistent matched order offsets")
    left, start, a, b, c, d, stop, right, _ = points
    client = {"checkout_ns": c - b, "conversion_rpc_ns": b - left, "charge_rpc_ns": right - c}
    conversion = a - start
    charge = stop - d
    return {
        "client": bound_gap(**client),
        "with_conversion": bound_gap(**client, conversion_server_ns=conversion),
        "with_charge": bound_gap(**client, charge_server_ns=charge),
        "both": bound_gap(**client, conversion_server_ns=conversion, charge_server_ns=charge),
    }


def _count(items):
    return dict(sorted(Counter(items).items()))


def _group(pairs):
    return {
        "orders": len(pairs),
        "median_width_ns": median(i.upper_ns - i.lower_ns for i, _ in pairs),
        "cutoff": _count(i.threshold(_CUTOFF_NS) for i, _ in pairs),
        "shifts_ms": {
            str(shift): _count(
                i.compare(gap + shift * 1_000_000, tolerance_ns=_TOLERANCE_NS) for i, gap in pairs
            )
            for shift in _SHIFTS_MS
        },
    }


def summarize(rows):
    if type(rows) is not list or len(rows) != 25:
        raise ValueError("expected five rotations of five matched orders")
    frozen = [intervals(r) for r in rows]
    gaps = [r[5] - r[2] for r in rows]
    result = {}
    for method in frozen[0]:
        groups = {key: [] for key in _ARMS}
        for i, (choices, gap) in enumerate(zip(frozen, gaps, strict=True)):
            bounds = choices[method]
            if bounds.compare(gap, tolerance_ns=0) != "compatible":
                raise ValueError("measured interval outside local bounds")
            groups[_ARMS[(i // 5 + i % 5) % 5]].append((bounds, gap))
        result[method] = {key: _group(items) for key, items in groups.items()}
    return result


def run(source):
    rows = context._run(source, True, "TestCheckoutBrackets")
    return {
        "revision": context.upstream.REVISION,
        "in_memory_dependencies": True,
        "forwarded": True,
        "wait_ns": _WAIT_NS,
        "cutoff_ns": _CUTOFF_NS,
        "tolerance_ns": _TOLERANCE_NS,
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
        cli.exit(2, "Could not verify checkout time bounds with pinned offline sources.\n")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
