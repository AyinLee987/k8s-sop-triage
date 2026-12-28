"""Audit an isolated quota crossover without access to a cluster or scenario keys."""

import json
from decimal import Decimal, InvalidOperation
from itertools import pairwise
from statistics import median

from experiments.business.quota_pod import ARMS, NAMES, PODS, plan
from scripts import cfs_counters as counters
from scripts import pod_metrics as pm


def parent(namespace, pod, uid, first, last):
    """Only the pod-level cgroup. Never infer parent throttling from a member sum."""
    pair = []
    for text in (first, last):
        row = pm.Metrics()
        for line in text.splitlines():
            if not line.startswith((pm.PERIODS + "{", pm.THROTTLED + "{")):
                continue
            match = pm.LINE.fullmatch(line)
            if not match:
                continue
            labels = dict(pm.LABEL.findall(match[2]))
            if (
                labels.get("namespace") != namespace
                or labels.get("pod") != pod
                or labels.get("container")
            ):
                continue
            end = labels.get("id", "").rsplit("/", 1)[-1].replace("_", "-")
            if end not in {"pod" + uid, "kubepods-burstable-pod" + uid + ".slice"}:
                continue
            try:
                if Decimal(match[3]) != float(match[3]):
                    return {"status": "invalid"}
                row.add(match[1], labels, float(match[3]), int(match[4] or 0))
            except (InvalidOperation, ValueError, OverflowError):
                return {"status": "invalid"}
        pair.append(row)
    try:
        n, d = counters._period_counts(*pair)
        values = counters._pairs(*pair, pm.PERIODS)
        if len(values) != 1:
            return {"status": "ambiguous"}
        p0, p1, t0, t1 = next(iter(values.values()))
        h0, h1, *_ = next(iter(counters._pairs(*pair, pm.THROTTLED).values()))
        if max(p1, h1) >= 2**53:
            return {"status": "unsafe_integer"}
    except counters._Unmeasured as exc:
        return {"status": str(exc)}
    return {
        "first": [t0, int(h0), int(p0)],
        "last": [t1, int(h1), int(p1)],
        "counts": [n, d],
        "status": "ok" if d else "no_periods",
    }


def _require(ok):
    if not ok:
        raise ValueError("invalid crossover record")


def _integer(n):
    return type(n) is int and n >= 0


def _endpoint(row, lo, hi):
    if "counts" not in row:
        _require(row.get("status") not in ("ok", "no_periods", None))
        return False
    t0, h0, p0 = row["first"]
    t1, h1, p1 = row["last"]
    h, p = row["counts"]
    _require(
        all(map(_integer, (t0, t1, h0, h1, p0, p1, h, p)))
        and 0 <= h0 <= p0
        and 0 <= h1 <= p1
        and h <= p
        and h1 - h0 == h
        and p1 - p0 == p
        and row["status"] == ("ok" if p else "no_periods")
    )
    return p > 0 and lo <= t0 < t1 <= hi


def _batch_series(data, role):
    events = data[role]
    ids = [event["i"] for event in events]
    start = data["marks"][role] + 1
    _require(len(ids) >= 30 and ids == list(range(start, start + len(ids))))
    for event in events:
        _require(all(_integer(event[k]) for k in ("i", "mono", "at", "end")))
    ticks = [event["mono"] for event in events]
    _require(all(a < b for a, b in pairwise(ticks)))
    return events


def cell(data):
    """Use the predeclared 24 complete bursts. Track failures even outside this subset."""
    client = _batch_series(data, "reader")
    load = _batch_series(data, "shipper")
    issues = []
    lo = max(events[0]["at"] for events in (client, load))
    hi = min(events[-1]["end"] for events in (client, load))
    if any(
        e["end"] < e["at"] or (i and e["at"] < events[i - 1]["end"])
        for events in (client, load)
        for i, e in enumerate(events)
    ):
        issues.append("clock_reversed")
    if any(not _integer(e["cpu_us"]) or not 12000 <= e["cpu_us"] < 13000 for e in load):
        issues.append("shipper_work")
    if any(
        abs((e["mono"] - load[0]["mono"]) - 930000000 * i) > 100000000
        for i, e in enumerate(load)
    ):
        issues.append("shipper_late")
    for e in client:
        _require(
            all(
                len(e[k]) == 6 and all(map(_integer, e[k]))
                for k in ("late_us", "elapsed_us")
            )
        )
        _require(_integer(e["ok"]) and e["ok"] <= 6 and _integer(e["catalog"]))
    if not all(e["ok"] == e["catalog"] == 6 for e in client):
        issues.append("rpc")
    late = max(max(e["late_us"]) for e in client)
    if late > 100000:
        issues.append("late")
    if any(
        a + b >= 930000
        for e in client
        for a, b in zip(e["elapsed_us"], e["late_us"], strict=True)
    ):
        issues.append("backlog")
    batch = client[6:30]
    values = [median(e["elapsed_us"]) for e in batch]
    half = [median(values[:12]), median(values[12:])]
    if abs(half[0] - half[1]) >= 20000:
        issues.append("drift")
    _require(set(data["members"]) == set(NAMES))
    for role, row in data["members"].items():
        if not _endpoint(row, lo, hi):
            issues.append(role + "_window")
        elif role == "reader" and row["counts"][0]:
            issues.append("reader_throttle")
    if not _endpoint(data["parent"], lo, hi):
        issues.append("parent_window")
    elif data["parent"]["counts"][0]:
        issues.append("parent_throttle")
    return {
        "pod": data["pod"],
        "phase": data["phase"],
        "arm": data["arm"],
        "requests": len(batch) * 6,
        "ok": sum(e["ok"] for e in batch),
        "observed": len(client) * 6,
        "observed_ok": sum(e["ok"] for e in client),
        "median_us": median(values),
        "halves_us": half,
        "late_us": late,
        "issues": issues,
        "counts": {
            k: v.get("counts")
            for k, v in {**data["members"], "parent": data["parent"]}.items()
        },
    }


def _less(new, old, key):
    a, b = new["counts"][key], old["counts"][key]
    return bool(a and b and a[1] and b[1] and a[0] * b[1] < b[0] * a[1])


def _compare(cells, by, keys):
    pairs = []
    for key in keys:
        group = {v["arm"]: v for v in cells if v[by] == key}
        _require(set(group) == set(ARMS))
        a, b, c = group["base"], group["service"], group["side"]
        pairs.append(
            {
                by: key,
                "service_us": a["median_us"] - b["median_us"],
                "side_us": a["median_us"] - c["median_us"],
                "service_fell": _less(b, a, "server"),
                "side_fell": _less(c, a, "shipper"),
            }
        )
    passed = sum(p["service_us"] >= 20000 for p in pairs) >= 2 and all(
        p["service_us"] > -20000
        and abs(p["side_us"]) < 20000
        and p["service_fell"]
        and p["side_fell"]
        for p in pairs
    )
    return {"pairs": pairs, "pass": passed}


def audit(records):
    schedule = plan()
    _require(
        len(records) == 9
        and {(r["phase"], r["pod"]) for r in records}
        == {(i, p) for i in range(3) for p in PODS}
    )
    for row in records:
        _require(row["arm"] == schedule[row["phase"]][row["pod"]])
    for p in PODS:
        order = sorted((r for r in records if r["pod"] == p), key=lambda r: r["phase"])
        for prev, cur in pairwise(order):
            _require(
                all(
                    prev[c][-1]["i"] <= cur["marks"][c]
                    and prev[c][-1]["mono"] < cur[c][0]["mono"]
                    for c in ("reader", "shipper")
                )
            )
    cells = list(map(cell, records))
    pod = _compare(cells, "pod", PODS)
    phase = _compare(cells, "phase", range(3))
    return {
        "cells": cells,
        "by_pod": pod,
        "by_phase": phase,
        "continue": not any(v["issues"] for v in cells)
        and pod["pass"]
        and phase["pass"],
    }


if __name__ == "__main__":
    import sys
    from pathlib import Path

    print(
        json.dumps(
            audit(json.loads(Path(sys.argv[1]).read_text(encoding="utf8"))), indent=2
        )
    )
