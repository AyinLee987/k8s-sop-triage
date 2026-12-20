"""Repeat two identical bursts per worker lifetime on an isolated Linux /cart route."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from . import cart_cpu_lab as lab

# 54 nominal quota periods. This does not synchronize cgroup timers.
_GAP_US = 5_400_000


def plan():
    # Each cell occupies every position and follows each other cell once inside blocks.
    for block, order in enumerate(((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1)), 1):
        for index in order:
            yield block, lab._QUOTAS[index]


def measure(bundle):
    with lab._workspace(bundle) as work:
        for block, quotas in plan():
            with lab._workers(work, quotas) as (pool, front, shipper):
                start = time.monotonic() + 0.1
                bursts = [
                    lab._sample(pool, work, "burst", front, shipper, target=start + i * _GAP_US / 1e6)
                    for i in range(2)
                ]
            yield {
                "block": block,
                "frontend_m": quotas[0],
                "shipper_m": quotas[1],
                "planned_gap_us": _GAP_US,
                "bursts": bursts,
            }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundle", type=Path, required=True, help="trusted local cart_cpu_build output")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    with args.out.open("x", encoding="utf8") as file:
        for row in measure(args.bundle):
            print(json.dumps(row, separators=(",", ":")), file=file, flush=True)
            print("completed", row["block"], row["frontend_m"], row["shipper_m"], flush=True)
