"""Collect normal, single and paired Charge waits on the offline loopback checkout lab."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from . import rpc_capture, runtime, timing, timing_overlay
from .timing_pairs import ARMS, NAMES
from .upstream import prepare

PROTOCOL = "charge-distinct-pair-v1"
WAIT_US = 200_000


def classify(sample):
    """Check all disjoint leaves after timing.join or timing._validate checked containment."""
    spans = timing.intervals(sample)
    delayed = [k for k in NAMES if spans[k] >= timing.SLOW]
    # A long segment cannot absorb the time of a second wait. Bound aggregate
    # background work, including any excess inside each delayed segment.
    overhead = sum(max(0, v - WAIT_US) if k in delayed else v for k, v in spans.items())
    if overhead > timing.FAST or len(delayed) > 2:
        return "uncertain"
    return "+".join(delayed) or "normal"


def bands(sample):
    return {
        **timing.bands(sample),
        "residual": {"rpc_uncovered": timing.band(timing.intervals(sample)["rpc_residual"])},
    }


def validate(rows):
    timing._validate(rows, ARMS, classify)


def summary(rows, trace):
    return {"protocol": PROTOCOL, **timing._summary(rows, ARMS, trace)}


def export(rows, out, trace=None):
    validate(rows)
    return timing._write(rows, out, bands, summary(rows, trace), trace)


def collect(source, out, repeats, *, trace=False, test_overlay=False):
    if type(repeats) is not int or repeats < 1 or out.exists() or out.is_symlink():
        raise ValueError("use a positive repeat count and fresh output directory")
    transactions = (2 * repeats + 1) * len(ARMS)
    if trace and transactions * 3 > 4096:
        raise ValueError("repeat count exceeds local span capacity")
    if not isinstance(source, Path) or not source.is_dir():
        raise ValueError("local pinned sources required")
    with TemporaryDirectory(prefix="boutique-timing-pairs-") as tmp:
        root = Path(tmp).resolve() / "lab"
        prepare(root, source)
        runtime.offline_build(root, timed=True, trace_timing=trace)
        if test_overlay:
            timing_overlay.run_tests(root)
        capture = rpc_capture.Capture(root) if trace else None
        with runtime.services(
            root, root / "probe.control", root / "events.jsonl", timed=True, traced=trace
        ) as url:
            rows = timing._exercise(url, root, repeats, ARMS, classify, capture.observe if capture else None)
        observed = capture.finish(rows, transactions) if capture else None
    return export(rows, out, observed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--test-overlay", action="store_true")
    parser.add_argument("--trace", action="store_true")
    args = parser.parse_args()
    print(json.dumps(collect(**vars(args))))


if __name__ == "__main__":
    main()
