"""Synthetic cAdvisor working-set gauges. No token, kubelet or cluster required."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))

from scripts import pod_metrics as m

POD = {
    "name": "demo-a",
    "containers": ["worker"],
    "cpu_limit_m": 500,
    "mem_limit_mi": 16,
    "limited": ["worker"],
}
MEM = "container_memory_working_set_bytes"
VALID = ("steady", "lower", "two", "reverse", "zero", "not_declared", "scientific")
INVALID = (
    "extra",
    "both_extra",
    "first_extra",
    "first_missing",
    "other_id",
    "missing_id",
    "backwards",
    "unrefreshed",
    "no_timestamp",
    "fraction",
    "duplicate_spec",
    "empty_spec",
    "first_invalid",
    "other_usage",
    "two_mixed_times",
    "two_missing",
    "duplicate",
    "unknown_container",
    "negative",
    "one_missing_time",
)


def line(container="worker", mi=6, ts=1015000, identity=None, *, raw=None):
    identity = identity if identity is not None else "/" + container
    value = raw if raw is not None else str(mi * 1048576)
    suffix = f" {ts}" if ts != "" else ""
    return f'{MEM}{{namespace="bench",pod="demo-a",container="{container}",id="{identity}"}} {value}{suffix}\n'


def cpu(i):
    return "".join(
        f'{metric}{{namespace="bench",pod="demo-a",container="worker",id="/worker"}} {value} {1000000 + 15000 * i}\n'
        for metric, value in ((m.USAGE, 1 + 3 * i), (m.PERIODS, 40 + 100 * i), (m.THROTTLED, 4 + 5 * i))
    )


def sample(mode):
    p = dict(POD)
    left = line(mi=5, ts=1000000)
    right = line()
    if mode in ("first_extra", "both_extra"):
        left += line("proxy", 70, 1000000)
    if mode in ("extra", "both_extra"):
        right += line("proxy", 72)
    if mode in ("two", "reverse", "two_mixed_times", "two_missing"):
        p.update(containers=["worker", "proxy"], mem_limit_mi=256)
        left += line("proxy", 4, 1005000)
        extra = line("proxy", 5, 1004999 if mode == "two_mixed_times" else 1012000)
        if mode != "two_missing":
            right = extra + right if mode == "reverse" else right + extra
    if mode == "not_declared":
        del p["containers"]
    if mode == "lower":
        right = line(mi=2)
    if mode == "zero":
        right = line(mi=0)
    if mode == "scientific":
        right = line(raw="6.291456e6")
    if mode == "first_missing":
        left = ""
    if mode == "first_invalid":
        left = line(raw="NaN", ts=1000000)
    if mode == "other_id":
        right = line(identity="/old")
    if mode == "other_usage":
        left = line(identity="/old", ts=1000000)
        right = line(identity="/old")
    if mode == "missing_id":
        left = line(identity="", ts=1000000)
        right = line(identity="")
    if mode == "backwards":
        right = line(ts=500000)
    if mode == "unrefreshed":
        right = line(ts=1000000)
    if mode == "no_timestamp":
        left = line(ts="")
        right = line(ts="")
    if mode == "one_missing_time":
        right = line(ts="")
    if mode == "fraction":
        right = line(raw="6291456.5")
    if mode == "negative":
        right = line(mi=-2)
    if mode == "duplicate":
        right += line()
    if mode == "unknown_container":
        right = line("unknown")
    if mode == "duplicate_spec":
        p["containers"] = ["worker", "worker"]
    if mode == "empty_spec":
        p["containers"] = []
    return p, m.parse(cpu(0) + left, "bench"), m.parse(cpu(1) + right, "bench")


def row(mode):
    pod, a, b = sample(mode)
    line = m.table([pod], a, b, 15).splitlines()[2]
    return [s.strip() for s in line.strip("|").split("|")]


def report():
    return {
        group: {mode: row(mode)[2:8] for mode in modes}
        for group, modes in (("valid", VALID), ("invalid", INVALID))
    }


if __name__ == "__main__":
    print(json.dumps(report(), sort_keys=True))
