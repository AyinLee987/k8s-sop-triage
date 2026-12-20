"""Check which /cart CPU contrasts survive repeat bursts, with the unchanged cells visible."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from triage.holmes_io import parse_object

from . import cart_cpu_lab as lab
from . import cart_cpu_repeat as repeat
from .cart_cpu_results import _MIN_GAIN_US, _check, _compare, _integer, _sample

EXAMPLE = Path(__file__).resolve().parents[2] / "tests/fixtures/cart_cpu_repeated.jsonl"


def _read_blocks(rows):
    plan = list(repeat.plan())
    _check(len(rows) == len(plan))
    blocks = {}
    for row, (number, quotas) in zip(rows, plan, strict=True):
        keys = ("block", "frontend_m", "shipper_m", "planned_gap_us")
        _check(type(row) is dict and set(row) == {*keys, "bursts"})
        values = tuple(row[k] for k in keys)
        _check(all(_integer(n) for n in values) and values == (number, *quotas, repeat._GAP_US))
        _check(type(row["bursts"]) is list and len(row["bursts"]) == 2)
        blocks.setdefault(number, {})[quotas] = [_sample(b) for b in row["bursts"]]
    return blocks


def _counts(gains):
    return {
        "pairs": len(gains),
        "faster": sum(g >= _MIN_GAIN_US for g in gains),
        "slower": sum(g <= -_MIN_GAIN_US for g in gains),
        "max_abs_us": max(map(abs, gains)),
    }


def analyze(rows):
    blocks = _read_blocks(rows)
    same, restarts, rounds = [], [], []
    for block, grid in blocks.items():
        pairs = [grid[q] for q in lab._QUOTAS]
        gains = [a["median_us"] - b["median_us"] for a, b in pairs]
        same.extend(gains)
        bursts = [_compare({q: values[i] for q, values in grid.items()}) for i in range(2)]
        rounds.append(
            {
                "block": block,
                "bursts": bursts,
                "unchanged_gain_us": gains,
                "stable": all(b["threshold_met"] for b in bursts) and max(map(abs, gains)) < _MIN_GAIN_US,
            }
        )
        if block % 2 == 0:
            # Disjoint adjacent rounds at equal quotas and equal burst positions.
            # This contrast also contains machine and time effects.
            restarts.append(
                {
                    "blocks": [block - 1, block],
                    "unchanged_gain_us": [
                        [
                            a["median_us"] - b["median_us"]
                            for a, b in zip(blocks[block - 1][q], grid[q], strict=True)
                        ]
                        for q in lab._QUOTAS
                    ],
                }
            )
    batches = [b for r in rounds for b in r["bursts"]]
    return {
        "requests": len(rows) * 2 * lab._COUNT,
        "slow": sum(sum(b["slow"]) for b in batches),
        "max_late_us": max(b["max_late_us"] for b in batches),
        "max_us": max(b["max_us"] for b in batches),
        "all_stable": all(r["stable"] for r in rounds),
        "same_workers": _counts(same),
        "same_by_frontend_m": {
            str(f): _counts(
                [
                    gain
                    for r in rounds
                    for (front, _), gain in zip(lab._QUOTAS, r["unchanged_gain_us"], strict=True)
                    if front == f
                ]
            )
            for f in sorted({q[0] for q in lab._QUOTAS})
        },
        "different_workers": _counts([v for r in restarts for p in r["unchanged_gain_us"] for v in p]),
        "frontend": _counts([v for b in batches for v in b["frontend_gain_us"]]),
        "shipper": _counts([v for b in batches for v in b["shipper_gain_us"]]),
        "rounds": rounds,
        "cross_round": restarts,
    }


def load(path):
    return analyze([parse_object(line) for line in path.read_bytes().splitlines()])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path, nargs="?", default=EXAMPLE)
    print(json.dumps(load(parser.parse_args().panel), indent=2))
