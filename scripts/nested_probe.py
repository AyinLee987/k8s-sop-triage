"""Compare timing visibility on the same validated, serial, in-cluster calls."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from statistics import median

from experiments.business.nested_probe_hooks import complete, quiet
from experiments.business.nested_probe_pod import schedule
from experiments.business.recommendation_probe_worker import linked
from scripts.nested_timing_views import UNKNOWN, views
from scripts.recommendation_probe import EXPECTED_IMAGE, NS, band, elapsed, measured

PAPER = Path(__file__).resolve().parents[1] / "docs" / "NESTED_PROBE.json"


def read():
    return json.loads(PAPER.read_text(encoding="utf8"))


def check_row(row, plan):
    """Check planned intervals by separate hold timers, not by classifying spans."""
    inside, _local, outside = plan
    if not complete(row, linked) or (row["inside"], row["outside"]) != (
        inside,
        outside,
    ):
        return None
    try:
        a, c = measured(row)
    except ValueError:
        return None
    b = band(row["marks"][0]["sleep"])
    if (a, b, c) != tuple(map(bool, plan)):
        return None
    return elapsed(row)


def replay(receipt, stage):
    meta, rows = receipt["result"], receipt["data"]
    steps = schedule(stage)
    if not (
        receipt["image"] == EXPECTED_IMAGE
        and meta["result"] == "complete"
        and meta["rows"] == len(rows) == len(steps)
    ):
        raise ValueError("wrong batch")
    out = []
    for i, (row, plan) in enumerate(zip(rows, steps, strict=True)):
        if row["i"] != i or any(
            not 1 <= x["batch"] <= meta["batches"] for x in row["spans"]
        ):
            raise ValueError("wrong position or batch")
        times = check_row(row, plan)
        if i < 2:
            if times is None or (i == 1 and not quiet(row, linked)):
                raise ValueError("unconfirmed preparation")
        else:
            out.append((plan, times))
    return out


def preliminary(receipt):
    data = replay(receipt, "contrast")
    seen = []
    for plan, times in data:
        if (
            not times
            or tuple(map(band, times[:2])) != (True, True)
            or views(*times)["both"] != tuple(map(bool, plan))
        ):
            raise ValueError("did not separate the slow controls")
        seen.append(tuple(round(t / NS, 3) for t in times))
    return seen


def verdict(predicted, expected):
    if any(v is not None and v != e for v, e in zip(predicted, expected, strict=True)):
        return "wrong"
    return "unknown" if None in predicted else "matched"


def assess(items):
    stats = {k: Counter() for k in views(0, 0, 0)}
    complete_count = 0
    for plan, timing in items:
        if timing is not None:
            complete_count += 1
            answers = views(*timing)
        else:
            answers = dict.fromkeys(stats, UNKNOWN)
        expected = tuple(map(bool, plan))
        for label, answer in answers.items():
            stats[label]["all_" + verdict(answer, expected)] += 1
            stats[label]["directory_" + verdict(answer[:1], expected[:1])] += 1
            if answer[0] is True and not expected[0]:
                stats[label]["false_positive"] += 1
    return {"valid": complete_count, "planned": len(items), "scores": stats}


def analyze(batch):
    gate = preliminary(batch["contrast"])
    pairs = replay(batch["batch"], "batch")
    report = assess(pairs)
    report["contrast_ms"] = gate
    report["medians"] = {}
    for plan in sorted({p for p, _ in pairs}):
        points = [v for p, v in pairs if v is not None and p == plan]
        report["medians"]["+".join(map(str, plan))] = [
            round(median(v) / NS, 3) for v in zip(*points, strict=True)
        ]
    return report


if __name__ == "__main__":
    print(json.dumps(analyze(read())))
