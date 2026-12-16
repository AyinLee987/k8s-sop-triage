"""How much do enqueue timing and a separate probe identify in the pinned currency model?"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path

from . import currency_pause

_DELAY = 210
_BASE = (211, 212)


def _check(valid):
    if not valid:
        raise ValueError("invalid currency scheduling control")


def _model(d, w, lag):
    """Independent FIFO oracle, including the possibility that the probe goes first."""
    jobs = sorted([(d, 0, 0), (d, 1, 0), (105 + lag, 2, 105)])
    finish = w
    elapsed = [0] * 3
    for arrival, job, sent in jobs:
        finish = max(finish, arrival) + 1
        elapsed[job] = finish - sent
    return {"elapsed_ms": elapsed[2], "client_elapsed_ms": elapsed[:2]}


def _validate(schedules):
    expected = {(d, _DELAY) for d in range(_DELAY + 1)} | {(_DELAY, w) for w in range(_DELAY)}
    _check(isinstance(schedules, list) and len(schedules) == len(expected))
    for case in schedules:
        _check(
            isinstance(case, dict) and set(case) == {"delivery_ms", "worker_ready_ms", "enqueue_ms", "probes"}
        )
        d, w = case["delivery_ms"], case["worker_ready_ms"]
        _check(type(d) is type(w) is int and (d, w) in expected)
        expected.remove((d, w))
        _check(
            type(case["enqueue_ms"]) is list
            and case["enqueue_ms"] == [d, d]
            and all(type(n) is int for n in case["enqueue_ms"])
        )
        pair = case["probes"]
        _check(type(pair) is list and len(pair) == 2)
        for i, lag in enumerate((0, 105)):
            probe = pair[i]
            _check(probe == _model(d, w, lag))
            _check(type(probe["elapsed_ms"]) is int and all(type(n) is int for n in probe["client_elapsed_ms"]))
    _check(not expected)


def _location(delivery):
    if delivery == 0:
        return "after_queue_entry"
    return "before_queue_entry" if delivery == _DELAY else "both"


def _evidence(matches):
    _check(matches)
    deliveries = {d for d, _ in matches}
    locations = {_location(d) for d in deliveries}
    return {
        "schedules": len(matches),
        "distinct_splits": len(deliveries),
        "before_entry_ms": [min(deliveries), max(deliveries)],
        "after_entry_ms": [_DELAY - max(deliveries), _DELAY - min(deliveries)],
        "location": next(iter(locations)) if len(locations) == 1 else "ambiguous",
    }


def _resolution(groups):
    counts = Counter()
    for matches in groups.values():
        verdict = _evidence(matches)
        counts[verdict["location"]] += len(matches)
    return {"observations": len(groups), "by_schedule": dict(sorted(counts.items()))}


def analyse(schedules):
    """Group by observable data alone. Candidate intervals describe the first request only."""
    _validate(schedules)
    all_cases = set()
    known = defaultdict(set)
    unknown = defaultdict(set)
    arrivals = defaultdict(set)
    changed = [0, 0]
    for case in schedules:
        coords = (case["delivery_ms"], case["worker_ready_ms"])
        all_cases.add(coords)
        arrivals[tuple(case["enqueue_ms"])].add(coords)
        for i, probe in enumerate(case["probes"]):
            clients = tuple(probe["client_elapsed_ms"])
            changed[i] += int(clients != _BASE)
            key = (probe["elapsed_ms"], clients)
            if i == 0:
                known[key].add(coords)
            unknown[key].add(coords)
    return {
        "baseline": _evidence(all_cases),
        "handler_start_only": _evidence(all_cases),
        "same_attempt_enqueue": _resolution(arrivals),
        "enqueue_at_210": _evidence(arrivals[(_DELAY, _DELAY)]),
        "enqueue_at_zero": _evidence(arrivals[(0, 0)]),
        "immediate_probe": {
            **_resolution(known),
            "changed_originals": changed[0],
            "one_ms": _evidence(known[(1, _BASE)]),
            "slow_108_ms": _evidence(known[(108, _BASE)]),
            "shifted_106_ms": _evidence(known[(106, (212, 213))]),
        },
        "late_probe": {
            "delivery_ms": 105,
            "changed_originals": changed[1],
            "observed_108_ms": sum(case["probes"][1]["elapsed_ms"] == 108 for case in schedules),
        },
        "unknown_probe_delivery": {
            "possible_ms": [0, 105],
            "slow_108_ms": _evidence(unknown[(108, _BASE)]),
        },
    }


def run(source):
    result = currency_pause.run(source, sweep=True)
    _check(result["clock"] == "virtual_ms" and result["delay_ms"] == _DELAY and result["lookup_ms"] == 1)
    return {
        "version": 1,
        "synthetic": True,
        "revision": result["revision"],
        "source_sha256": result["source_sha256"],
        "unit": result["clock"],
        "schedules": len(result["schedules"]),
        "sweep_executions": 3 * len(result["schedules"]),
        "first_request": analyse(result["schedules"]),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        print(json.dumps(run(args.source), sort_keys=True, allow_nan=False))
    except (RuntimeError, KeyError, ValueError, TypeError, IndexError, OSError):
        parser.exit(2, "Cannot verify the local currency scheduling experiment.\n")


if __name__ == "__main__":
    main()
