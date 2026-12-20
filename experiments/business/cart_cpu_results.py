"""Validate a complete CPU experiment and compare within each round and arrival pattern."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from statistics import median

from triage.holmes_io import parse_object

from . import cart_cpu_lab as lab

_MIN_GAIN_US = 20_000
_SLOW_US = 180_000
EXAMPLE = Path(__file__).resolve().parents[2] / "tests/fixtures/cart_cpu_requests.jsonl"


def _check(condition):
    if not condition:
        raise ValueError("inconsistent request panel")


def _integer(n):
    return type(n) is int and 0 <= n < 2**63


def _sample(sample):
    _check(type(sample) is dict and set(sample) == {"requests", "frontend", "shipper"})
    for name in ("frontend", "shipper"):
        cpu = sample[name]
        _check(type(cpu) is dict and set(cpu) == set(lab._KEYS))
        _check(all(_integer(n) for n in cpu.values()) and cpu["usage_usec"] > 0)
    requests = sample["requests"]
    _check(type(requests) is list and len(requests) == lab._COUNT)
    for r in requests:
        _check(type(r) is dict and set(r) == {"late_us", "duration_us"})
        _check(all(_integer(i) for i in r.values()) and r["duration_us"] > 0)
    us = [r["duration_us"] for r in requests]
    return {
        "median_us": median(us),
        "max_us": max(us),
        "slow": sum(t >= _SLOW_US for t in us),
        "late_us": max(r["late_us"] for r in requests),
        "frontend": sample["frontend"]["nr_throttled"],
        "shipper": sample["shipper"]["nr_throttled"],
    }


def _compare(grid):
    cells = [grid[q] for q in lab._QUOTAS]
    both, front_only, shipper_only, neither = [s["median_us"] for s in cells]
    front = [both - shipper_only, front_only - neither]
    side = [both - front_only, shipper_only - neither]
    return {
        "median_us": [s["median_us"] for s in cells],
        "frontend_gain_us": front,
        "shipper_gain_us": side,
        "interaction_us": front[0] - front[1],
        "threshold_met": min(front) >= _MIN_GAIN_US and max(side) < _MIN_GAIN_US,
        "throttles": [[s["frontend"], s["shipper"]] for s in cells],
        "slow": [s["slow"] for s in cells],
        "max_late_us": max(s["late_us"] for s in cells),
        "max_us": max(s["max_us"] for s in cells),
    }


def analyze(rows):
    schedule = list(lab.plan())
    _check(len(rows) == len(schedule))
    samples = {s: {} for s in lab._SHAPES}
    for row, (block, pair, shapes) in zip(rows, schedule, strict=True):
        _check(type(row) is dict and set(row) == {"block", "frontend_m", "shipper_m", "samples"})
        ids = (row["block"], row["frontend_m"], row["shipper_m"])
        _check(all(_integer(i) for i in ids) and ids == (block, *pair))
        _check(type(row["samples"]) is dict and tuple(row["samples"]) == shapes)
        for s in shapes:
            samples[s].setdefault(block, {})[pair] = _sample(row["samples"][s])
    output = {}
    for shape, blocks in samples.items():
        results = [_compare(rows) for rows in blocks.values()]
        output[shape] = {
            "requests": len(rows) * lab._COUNT,
            "all_rounds_met": all(r["threshold_met"] for r in results),
            "slow": sum(sum(r["slow"]) for r in results),
            "rounds": results,
        }
    return output


def load(path):
    return analyze([parse_object(line) for line in path.read_bytes().splitlines()])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path, nargs="?", default=EXAMPLE)
    print(json.dumps(load(parser.parse_args().panel), indent=2))
