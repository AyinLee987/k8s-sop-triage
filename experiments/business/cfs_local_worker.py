"""Run only in the fixed temporary container with a verified quota and cgroup."""

import json
import sys
import time
from pathlib import Path


def main(mode):
    root = Path("/sys/fs/cgroup")
    quota = (root / "cpu.max").read_text().split()
    if (
        mode not in ("active", "rest", "light")
        or quota != ["5000", "100000"]
        or Path("/proc/self/cgroup").read_text().strip() != "0::/"
    ):
        raise SystemExit("unexpected cgroup or mode")
    print(json.dumps({"scope": "self", "quota_us": [int(x) for x in quota]}))
    stop = time.monotonic() + 155
    n = 0
    while time.monotonic() < stop:
        stamp = time.time_ns() // 1000000
        values = dict(
            line.split() for line in (root / "cpu.stat").read_text().splitlines()
        )
        end = time.time_ns() // 1000000
        if 0 <= end - stamp <= 200:
            print(
                json.dumps(
                    [
                        (stamp + end) // 2,
                        int(values["nr_throttled"]),
                        int(values["nr_periods"]),
                    ]
                )
            )
        until = time.monotonic() + 0.5
        if mode == "active":
            while time.monotonic() < until:
                for _ in range(4096):
                    n = (n + 1) % 65536
        elif mode == "light":
            # Keep the accounting timer active without burning the CPU budget.
            while (remaining := until - time.monotonic()) > 0:
                time.sleep(min(remaining, 0.05))
        else:
            time.sleep(0.5)


if __name__ == "__main__":
    main(sys.argv[1])
