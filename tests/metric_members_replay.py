"""Synthetic CPU samples with extra or ambiguous series and a separate limited-container set."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))

from scripts import pod_metrics as m

POD = {"name": "p", "cpu_limit_m": 500, "mem_limit_mi": None, "containers": ["worker"], "limited": ["worker"]}
VALID = ("single", "unlimited", "both", "per_core", "legacy", "reverse")
EXTRA = ("ghost", "ghost_usage", "ghost_cfs", "empty", "duplicate", "blank_id", "shared_id", "crossed_id")
PARTIAL = ("missing_usage", "missing_cfs", "missing_first", "missing_second")


def render(metric, container, value, ts, group=None, core=""):
    group = ("/" + container) if group is None else group
    return (
        f'{metric}{{namespace="lab",pod="p",container="{container}",id="{group}",cpu="{core}"}} {value} {ts}\n'
    )


def sample(mode, i):
    pod = dict(POD)
    if mode in ("unlimited", "both", "reverse", "shared_id", "missing_cfs", "missing_usage"):
        pod["containers"] = ["worker", "proxy"]
        if mode != "unlimited":
            pod["limited"] = ["worker", "proxy"]
    if mode == "legacy":
        del pod["containers"]
    if mode == "empty":
        pod["containers"] = []
    if mode == "duplicate":
        pod["containers"] = ["worker", "worker"]
    group = "" if mode == "blank_id" else "/worker"
    cfs = "/other" if mode == "crossed_id" else group
    ts = 1000000 + i * 15000
    if mode == "per_core":
        usage = render(m.USAGE, "worker", 1 + i, ts, group, "cpu0") + render(
            m.USAGE, "worker", 1 + 2 * i, ts, group, "cpu1"
        )
    else:
        usage = render(m.USAGE, "worker", 2 + 3 * i, ts, group)
    limits = render(m.PERIODS, "worker", 100 + 100 * i, ts, cfs) + render(
        m.THROTTLED, "worker", 10 + 5 * i, ts, cfs
    )
    other = ""
    proxy = "/worker" if mode == "shared_id" else "/proxy"
    if (
        mode in ("ghost", "ghost_usage", "both", "unlimited", "reverse", "shared_id", "missing_cfs")
        or (mode == "missing_first" and i)
        or (mode == "missing_second" and not i)
    ):
        other += render(m.USAGE, "proxy", 1 + 12 * i, ts, proxy)
    if mode in ("ghost", "ghost_cfs", "both", "reverse", "shared_id", "missing_usage"):
        other += render(m.PERIODS, "proxy", 200 + 100 * i, ts, proxy) + render(
            m.THROTTLED, "proxy", 50 + 95 * i, ts, proxy
        )
    raw = other + usage + limits if mode == "reverse" else usage + limits + other
    return pod, m.parse(raw, "lab")


def cells(mode):
    pod, a = sample(mode, 0)
    _, b = sample(mode, 1)
    row = m.table([pod], a, b, 15).splitlines()[2]
    return [value.strip() for value in row.strip("|").split("|")][2:6]


def report():
    return {
        group: {mode: cells(mode) for mode in modes}
        for group, modes in (("valid", VALID), ("extra", EXTRA), ("partial", PARTIAL))
    }


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
