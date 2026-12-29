"""Reproduce the stopped R149 trial. This never scores a failed measurement."""

from __future__ import annotations

import itertools
from pathlib import Path

from scripts import checkout_probe_replay as trial
from scripts.checkout_probe_replay import require
from scripts.harness_session import encode, get

SOURCE = Path(__file__).resolve().parents[1] / "docs" / "CHECKOUT_CLOCK_STOP.json"


def inspect_window(item, i):
    payload = item["payload"]
    traffic = trial.client.parse(encode(payload))
    require(traffic["valid"] and traffic["stage"] == i)
    events = item["markers"]
    require(type(events) is list and len(events) == 26)
    errors = []
    offsets = []
    outside = []
    for j, (marks, record) in enumerate(zip(events, payload[-1], strict=True)):
        require(
            type(marks) is list
            and len(marks) == 3
            and all(type(t) is int for t in marks)
        )
        start, paid, sent = marks
        seq, _, late, add, elapsed, _ = record
        require(seq == j)
        if not (start < paid < sent) or sent - start > elapsed + trial.marks.LIMIT:
            errors.append({"seq": seq, "paid_ns": paid - start, "rpc_ns": elapsed})
        outside.append(elapsed - (sent - start))
        if seq >= 2:
            offsets.append(start - (seq - 2) * trial.client.PERIOD_NS - late - add)
    # Retrospective descriptive threshold, not an attribution to a specific clock.
    changes = [
        b - a for a, b in itertools.pairwise(offsets) if abs(b - a) > 100_000_000
    ]
    return {
        "step_ns": changes,
        "anomalies": errors,
        "outside_ns": [min(outside), max(outside)],
    }


def evaluate(data):
    require(set(data) == {"check", "windows", "stopped"} and len(data["windows"]) == 3)
    trial.calls(data["check"], 0)
    last = data["check"]["markers"][-1][2]
    previous = None
    records = []
    for i, row in enumerate(data["windows"], 1):
        result, _ = trial.measure(row, i, previous, last)
        previous = row["after"]
        last = row["markers"][-1][2]
        info = inspect_window(row, i)
        info["median_ms"] = [result[s]["median_ms"] for s in "AB"]
        records.append(info)
    failed = data["stopped"]
    require(set(failed) == {"payload", "markers"})
    final = inspect_window(failed, 4)
    require(bool(final["anomalies"]))
    records.append(final)
    return records


if __name__ == "__main__":
    print(encode(evaluate(get(SOURCE))))
