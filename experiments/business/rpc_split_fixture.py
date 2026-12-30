"""R328. Audit the split RPC fixture separately from the observable handler timings."""

from __future__ import annotations

import json
from collections import Counter
from math import isfinite
from pathlib import Path
from random import Random
from statistics import median

from experiments.business import probe_timing_fixture as base
from experiments.business.jitter_fixture import MAX_SEQ, _population
from triage.redecision import require

NAME, PORTS, RUNTIME = base.NAME, base.PORTS, base.RUNTIME
CASES = {"H01": "network", "H02": "before", "H03": "after", "H04": "shared"}
ENTRY = Path(__file__).with_name("rpc_split_entry.py")
METHODS = ("business", "health")
PARTS = ("total", "before", "catalog", "after")
MS = 1_000_000
NS = 1_000_000_000


def shape(scenario, case):
    require(case in CASES)
    return base.shape(scenario, "H01" if case == "H01" else "H02")


def install(objects, delays=None):
    population = _population(delays)
    config = base.install(objects)
    config["data"] = {
        "entry.py": ENTRY.read_text("utf8"),
        "delays.json": json.dumps(population, separators=(",", ":")),
    }
    return config


def _window(begin, end):
    require(all(type(t) in (int, float) and isfinite(t) for t in (begin, end)))
    require(begin < end)
    return round(begin * NS), round(end * NS)


def _observe(row):
    """Use only the handler and its synchronous catalog RPC, never the schedule."""
    require(type(row) is list and len(row) == 10 and row[0] in METHODS)
    method, stamp, ok, finish, full, spans = (
        row[0],
        row[3],
        row[5],
        row[7],
        row[8],
        row[9],
    )
    require(all(type(t) is int and t >= 0 for t in (stamp, finish, full)))
    require(type(ok) is bool and type(spans) is list)
    for span in spans:
        require(type(span) is list and len(span) == 3)
        require(type(span[0]) is type(span[1]) is int and type(span[2]) is bool)
    if method == "health":
        require(not spans)
    if not ok:
        return "handler_failed", None
    if method == "health":
        return None, None
    if not spans:
        return "no_catalog", None
    if len(spans) != 1:
        return "multiple_catalog", None
    first, last, success = spans[0]
    if not success:
        return "catalog_failed", None
    if not 0 <= first <= last <= full:
        return "unordered", None
    return None, (full, first, last - first, full - last)


def _boundary(row, start, stop):
    # The denominator is completed handlers with *both* endpoints in the window.
    if not start <= row[3] <= stop:
        return "start_outside"
    if row[7] < row[3]:
        return "wall_backwards"
    if row[7] > stop:
        return "end_outside"
    return None


def page(raw, begin, end):
    """All four columns use the same completed business requests. No plan fields."""
    start, stop = _window(begin, end)
    times = {key: [] for key in PARTS}
    for row in raw:
        reason, parts = _observe(row)
        if row[0] != "business" or reason or _boundary(row, start, stop):
            continue
        for key, value in zip(PARTS, parts, strict=True):
            times[key].append(value)
    return {
        key: {
            "n": len(values),
            "median_ms": round(median(values) / MS, 3) if values else None,
            "slow": sum(t > 150 * MS for t in values),
        }
        for key, values in times.items()
    }


def _check_wait(row, mode, parts):
    method, n, ms, _, waited, _, live, _, full, spans = row
    require(all(type(t) is int for t in (n, ms, waited)) and type(live) is bool)
    require(0 <= n <= MAX_SEQ and 0 <= waited <= full)
    if n == 0:
        require(ms == 0 and waited == 0)
        return
    require(mode == "shared" or (method == "business" and mode in ("before", "after")))
    if mode == "after" and not any(span[2] for span in spans):
        # A planned draw is consumed even if the catalog never returns successfully.
        require(waited == 0)
        return
    require(waited >= ms * MS)
    if parts is not None:
        require(waited <= parts[3 if mode == "after" else 1])


def _summary(rows, start, stop, mode, method, population, seed):
    active = mode == "shared" or (method == "business" and mode in ("before", "after"))
    draws = {}
    excluded = Counter()
    window = []
    eligible = completed = 0
    for row, reason, parts in rows:
        _check_wait(row, mode, parts)
        n = row[1]
        if n:
            require(n not in draws)
            draws[n] = row[2]
        boundary = _boundary(row, start, stop)
        if boundary != "start_outside":
            require(bool(n) == active)
            window.append(row)
        if boundary is None:
            completed += 1
        if boundary or reason:
            excluded[boundary or reason] += 1
        else:
            eligible += 1

    last = max(draws, default=0)
    rng = Random(seed)
    for n in range(1, last + 1):
        expected = rng.choice(population)
        if n in draws:
            require(draws[n] == expected)
    if active and window:
        numbers = [row[1] for row in window]
        require(max(numbers) - min(numbers) + 1 == len(numbers))
    stamps = [row[3] for row, _, _ in rows]
    return {
        "records": len(rows),
        "pre_window": any(t <= start for t in stamps),
        "post_window": any(t > stop for t in stamps),
        "last_start_to_cut_ms": round((stop - max(x[3] for x in window)) / MS, 3)
        if window
        else None,
        "last_seq": last,
        "gaps": last - len(draws),
        "calls": len(window),
        "completed": completed,
        "returned": sum(x[5] for x in window),
        "inactive": sum(not x[6] for x in window),
        "planned": sum(x[1] > 0 for x in window),
        "delayed": sum(x[4] > 0 for x in window),
        "eligible_n": eligible,
        "eligible_rate": round(eligible / completed, 6) if completed else None,
        "excluded": dict(sorted(excluded.items())),
    }


def activity(raw, begin, end, case, delays=None):
    """Replay every logged draw, including those outside the ticket window."""
    require(case in CASES)
    start, stop = _window(begin, end)
    population = _population(delays)
    by_method = {name: [] for name in METHODS}
    for row in raw:
        reason, parts = _observe(row)
        by_method[row[0]].append((row, reason, parts))
    seed = 20261232800 + 2 * int(case[1:])
    out = {
        method: _summary(
            by_method[method], start, stop, CASES[case], method, population, seed + i
        )
        for i, method in enumerate(METHODS)
    }
    business = out["business"]
    out["eligible"] = (
        all(x["pre_window"] for x in out.values())
        and out["health"]["completed"] > 0
        and business["eligible_n"] >= 30
        and business["eligible_n"] * 10 >= business["completed"] * 9
    )
    return out
