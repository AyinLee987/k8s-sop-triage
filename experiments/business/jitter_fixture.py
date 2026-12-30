"""R318. Install a common entry point and replay scheduled waits offline."""

from __future__ import annotations

import json
from pathlib import Path
from random import Random
from statistics import median

from experiments.business import probe_timing_fixture as base
from triage.redecision import require

NAME, CASES, PORTS, RUNTIME = base.NAME, base.CASES, base.PORTS, base.RUNTIME
ENTRY = Path(__file__).with_name("jitter_entry.py")
SOURCE = ENTRY.parents[2] / "docs" / "JITTER_DELAYS.json"
MAX_SEQ = 100_000


def shape(scenario, case):
    return base.shape(scenario, case)


def _population(delays):
    if delays is None:
        delays = json.loads(SOURCE.read_text("utf8"))["delays"]
    require(isinstance(delays, list) and len(delays) == 487)
    require(all(type(ms) is int and 1 <= ms <= 900 for ms in delays))
    require(delays == sorted(delays))
    return delays


def install(objects, delays=None):
    population = _population(delays)
    config = base.install(objects)
    data = config["data"]
    data["probe_timing_entry.py"] = data["entry.py"]
    data["entry.py"] = ENTRY.read_text("utf8")
    data["delays.json"] = json.dumps(population, separators=(",", ":"))
    return config


def activity(raw, begin, end, case, delays=None):
    """Replay every completed draw by method and sequence, summarize in-window starts."""
    require(begin < end and case in CASES)
    active = CASES[case] == "app"
    population = _population(delays)
    methods = ("business", "health")
    seen = {name: {} for name in methods}
    window = {name: [] for name in methods}
    for row in raw:
        require(isinstance(row, (list, tuple)) and len(row) == 7)
        name, n, ms, stamp, elapsed, ok, live = row
        require(name in methods)
        require(all(type(v) is int for v in (n, ms, stamp, elapsed)))
        require(type(ok) is bool and type(live) is bool)
        require(0 <= n <= MAX_SEQ and elapsed >= ms * 1_000_000)
        if n:
            require(active and n not in seen[name])
            seen[name][n] = ms
        else:
            require(ms == 0)
        if begin <= stamp / 1e9 <= end:
            require((n > 0) == active)
            window[name].append(row)

    out = {}
    for offset, name in enumerate(methods):
        events = window[name]
        require(len(events) >= 4)
        draws = seen[name]
        last = max(draws, default=0)
        if active:
            numbers = [event[1] for event in events]
            require(max(numbers) - min(numbers) + 1 == len(numbers))
            rng = Random(20261231800 + int(case[1:]) * 2 + offset)
            # Handlers finish out of order. Consume draws even for pending calls.
            for n in range(1, last + 1):
                expected = rng.choice(population)
                if n in draws:
                    require(draws[n] == expected)
        out[name] = {
            "calls": len(events),
            "delayed": sum(v[2] > 0 for v in events),
            "above_700": sum(v[2] > 700 for v in events),
            "returned": sum(v[5] for v in events),
            "inactive": sum(not v[6] for v in events),
            "median_wait_ms": round(median(v[4] for v in events) / 1e6, 3),
            "last_seq": last,
            "gaps": last - len(draws),
        }
    return out
