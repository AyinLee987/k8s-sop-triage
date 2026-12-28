"""Reconcile readiness counters with two independent holds per anonymous pod."""

from __future__ import annotations

import json
import re
from itertools import pairwise
from pathlib import Path

from scripts.liveness_windows import delta
from scripts.recommendation_probe import EXPECTED_IMAGE

PAPER = Path(__file__).resolve().parents[1] / "docs" / "WORKER_READINESS.json"
KEYS = ("success", "failed", "unknown")
EVENTS = ("health", "connect", "other")
STAGES = ("pre", "held1", "held1", "recovered1", "held2", "held2", "recovered2")


def check(ok, detail):
    if not ok:
        raise ValueError(detail)


def nonnegative(n):
    return type(n) is int and n >= 0


def validate(frames):
    check(tuple(r["stage"] for r in frames) == STAGES, "stage order")
    check(len({r["probe"] for r in frames}) == 1, "kubelet marker changed")
    for r in frames:
        check(re.fullmatch("[0-9a-f]{24}", r["probe"]), "missing marker")
        check(
            set(r["counts"]) == set(KEYS) and set(r["event"]) == set(EVENTS),
            "missing counter",
        )
        check(
            all(
                nonnegative(r[k]) for k in ("lo", "hi", "start", "end", "cost", "exact")
            )
            and r["lo"] < r["hi"]
            and r["start"] < r["end"]
            and abs((r["end"] - r["start"]) - (r["hi"] - r["lo"])) <= 1
            and 0 < r["cost"] <= r["end"] - r["start"] + 1,
            "unbounded page time",
        )
        check(
            nonnegative(r["counts"]["success"])
            and r["counts"]["success"] >= 1
            and all(v is None or nonnegative(v) for v in r["counts"].values())
            and all(nonnegative(v) for v in r["event"].values())
            and r["exact"] <= r["event"]["health"],
            "invalid counter values",
        )
    for a, b in pairwise(frames):
        check(a["end"] < b["start"], "overlap")
        for k in KEYS:
            delta(a["counts"][k], b["counts"][k])
        check(
            all(a["event"][k] <= b["event"][k] for k in EVENTS), "event count regressed"
        )


def cpu_delta(before, after):
    if not (before and after):
        return None
    if not all(
        nonnegative(row[key])
        for row in (before, after)
        for key in ("cycles", "limited", "timestamp")
    ):
        return None
    cycles = after["cycles"] - before["cycles"]
    limited = after["limited"] - before["limited"]
    if (
        after["timestamp"] <= before["timestamp"]
        or not 0 <= limited <= cycles
        or not cycles
    ):
        return None
    # This is a wider approximate interval, with no per-request coverage guarantee.
    return {
        "limited": limited,
        "cycles": cycles,
        "gap_ms": after["timestamp"] - before["timestamp"],
    }


def hold(n, release, before, a, b, after):
    check(
        release["stage"] == a["stage"].replace("held", "release")
        and release["drained"] is True
        and release["active"] == release["ok"] == n
        and release["last_arrival_ns"] <= 0
        and 0 <= release["spread_ns"] < 4_000_000_000,
        "unverified concurrency",
    )
    check(
        release["earliest_release_ns"] >= release["held_ns"] >= 8_000_000_000,
        "early release",
    )
    check(
        1000 <= a["lo"] < a["hi"] < b["lo"] < b["hi"]
        and (b["hi"] + 1) * 1_000_000 < release["held_ns"]
        and b["lo"] - a["hi"] >= 5000
        and after["lo"] >= 12000,
        "uncertain boundary",
    )
    changes = {k: delta(a["counts"][k], b["counts"][k]) for k in KEYS}
    ev = {k: b["event"][k] - a["event"][k] for k in EVENTS}
    recovery = delta(b["counts"]["success"], after["counts"]["success"])
    observed = (
        changes["success"] > 0 and not changes["failed"] and not ev["health"]
        if n == 9
        else changes["failed"] > 0
        and not changes["success"]
        and ev["health"] > 0
        and b["exact"] > 0
    )
    return {
        "workers": n,
        "min_gap_ms": b["lo"] - a["hi"] - 1,
        **changes,
        "events": ev,
        "later_success": recovery,
        "cpu": cpu_delta(before.get("cpu"), after.get("cpu")),
        "supports": bool(
            observed
            and not changes["unknown"]
            and recovery > 0
            and not ev["connect"]
            and not ev["other"]
        ),
    }


def assess(record):
    check(
        record["image"] == EXPECTED_IMAGE and record["order"] in ("9,10", "10,9"),
        "wrong treatment",
    )
    for key in ("node", "pod", "containers"):
        check(re.fullmatch("[0-9a-f]{24}", record[key]), "missing identity")
    frames = record["samples"]
    validate(frames)
    return [
        hold(n, r, *frames[i : i + 4])
        for n, r, i in zip(
            map(int, record["order"].split(",")),
            record["releases"],
            (0, 3),
            strict=True,
        )
    ]


def read():
    return json.loads(PAPER.read_text(encoding="utf8"))


def summarize(rows):
    check(
        [r["order"] for r in rows] == ["9,10", "10,9"]
        and rows[0]["pod"] != rows[1]["pod"],
        "need both batches",
    )
    return [window for r in rows for window in assess(r)]


if __name__ == "__main__":
    print(json.dumps(summarize(read()), indent=2))
