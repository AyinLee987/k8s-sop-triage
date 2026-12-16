"""Sensitivity of first-attempt waiting bounds to alignment and timestamp uncertainty."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from triage import rpc_boundary

from . import currency_pause, currency_visibility

_MS = 1_000_000
_LEAD = 7
_FIELDS = ("send", "enqueue", "handler_start", "handler_end", "receive")
_POLICIES = {
    "calibrated": (0, 0),
    "uncalibrated": (None, 0),
    "offset_5_ms": (5, 0),
    "offset_25_ms": (25, 0),
    "offset_5_stamp_1_ms": (5, 1),
    "uncalibrated_stamp_1_ms": (None, 1),
}
_SEGMENTS = ("before_enqueue", "queued", "handler", "after_handler")


def _events(d, error):
    # In this fixture only, both clocks have the same rate and the server
    # reads 7 ms ahead. The first handler ends at its immediate callback.
    events = []
    for i, (key, tick) in enumerate(zip(_FIELDS, (0, d, 210, 211, 211), strict=True)):
        server = i in (1, 2, 3)
        events.append(
            {
                "event": key,
                "trace_id": "1" * 32,
                "attempt_id": f"{d + 1:016x}",
                "clock_id": "worker" if server else "client",
                "time_ns": (tick + (_LEAD if server else 0)) * _MS,
                "error_ns": error * _MS,
            }
        )
    return events


def _measure(d, policy):
    radius, error = _POLICIES[policy]
    offset = None if radius is None else [(-_LEAD - radius) * _MS, (-_LEAD + radius) * _MS]
    bounds = rpc_boundary.measure(_events(d, error), offset_ns=offset)
    if bounds is None:
        raise ValueError("rejected a valid synthetic attempt")
    for name, value in zip(_SEGMENTS, (d, 210 - d, 1, 0), strict=True):
        low, high = bounds[name]
        if not 0 <= low <= value * _MS <= high:
            raise ValueError("bounds missed an actual timing")
    return {k: [n / _MS for n in bounds[k]] for k in _SEGMENTS}


def analyse(schedules):
    currency_visibility._validate(schedules)
    # Many schedules have exactly the same enqueue time. Count each split
    # once rather than weighting the 210-ms delivery case 211 times.
    splits = sorted({row["enqueue_ms"][0] for row in schedules})
    policies = {}
    for policy in _POLICIES:
        rows = {d: _measure(d, policy) for d in splits}
        policies[policy] = {
            "exact": {k: sum(r[k][0] == r[k][1] for r in rows.values()) for k in _SEGMENTS},
            "lower_bound_at_least_100_ms": {k: sum(r[k][0] >= 100 for r in rows.values()) for k in _SEGMENTS},
            "at_100_ms_enqueue": rows[100],
            "at_210_ms_enqueue": rows[210],
        }
    return {"unit": "virtual_ms", "splits": len(splits), "policies": policies}


def run(source):
    data = currency_pause.run(source, sweep=True)
    return {
        "version": 1,
        "synthetic": True,
        "revision": data["revision"],
        "source_sha256": data["source_sha256"],
        **analyse(data["schedules"]),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args(argv)
    print(json.dumps(run(args.source), sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
