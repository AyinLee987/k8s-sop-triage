"""Replay the rejected PlaceOrder experiment without access to the lab or traces.

python -B -m scripts.rejected_order_run
python -B -m scripts.rejected_order_run --logs <first-reader.log> <second-reader.log>
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

from experiments.business.rejected_order_pod import plan
from experiments.business.rejected_order_worker import DELAYS
from scripts.rejection_boundary import examine, reference

DATA = Path(__file__).resolve().parents[1] / "docs" / "REJECTED_ORDER.csv"
TIMING = ("total", "start", "duration")
PHASES = ("total_only", "add_duration", "add_start", "both_fields")
BOUNDS = ("upper", "pre_lower", "pre_upper", "end_lower")


def verify(ok):
    if not ok:
        raise ValueError("inconsistent rejected order capture")


def classify(bounds, spans):
    ref = reference(*bounds)
    if spans is None:
        return (ref, *["invalid"] * 4)
    total, start, duration = spans
    return (
        ref,
        examine(total),
        examine(total, duration=duration),
        examine(total, start=start),
        examine(total, start=start, duration=duration),
    )


def convert(rep, index, case, sample):
    valid = "invalid" not in sample
    verify(
        sample["case"] == case
        and sample.keys()
        == {"case", "upper", "points", *(TIMING if valid else ["invalid"])}
    )
    points = sample["points"]
    verify(len(points) == 6 and all(len(p) == 2 for p in points))
    flat = [n for p in points for n in p] + [sample["upper"]]
    verify(
        all(type(n) is int and 0 <= n < 5_000_000_000 for n in flat)
        and sorted(flat) == flat
    )
    # Verify that requested waits were delivered. Do not use their length as the reference.
    verify(
        all(
            points[i][1] - points[i][0] >= ms * 1_000_000
            for i, ms in DELAYS[case].items()
        )
    )
    origin = points[0][0]
    bounds = (
        sample["upper"],
        points[4][1] - origin,
        points[5][0],
        points[5][1] - origin,
    )
    spans = tuple(sample[key] for key in TIMING) if valid else None
    status = sample.get("invalid", "ok")
    verify(valid or status in ("missing_or_duplicate", "clock", "link", "status"))
    return {
        "pod": rep,
        "trial": index,
        "case": case,
        "state": status,
        **dict(zip(BOUNDS, bounds, strict=True)),
        **dict(zip(TIMING, spans or ("", "", ""), strict=True)),
        **dict(zip(("reference", *PHASES), classify(bounds, spans), strict=True)),
    }


def reproduce(logs):
    for rep, path in enumerate(logs, 1):
        records = [json.loads(s) for s in path.read_text(encoding="utf8").splitlines()]
        trailer = records.pop()
        verify(
            trailer["finished"] == 19
            and trailer["grpc"] == "1.59.2"
            and 0 < trailer["batches"] <= 48
        )
        for i, (case, sample) in enumerate(
            zip(["quick", *plan(rep)], records, strict=True)
        ):
            row = convert(rep, i, case, sample)
            if i:
                yield row


def replay(rows):
    sequence = [(rep, i, c) for rep in (1, 2) for i, c in enumerate(plan(rep), 1)]
    for r, (rep, i, c) in zip(rows, sequence, strict=True):
        verify((int(r["pod"]), int(r["trial"]), r["case"]) == (rep, i, c))
        bounds = tuple(int(r[k]) for k in BOUNDS)
        if r["state"] == "ok":
            spans = tuple(int(r[k]) for k in TIMING)
        else:
            verify(
                r["state"] in ("missing_or_duplicate", "clock", "link", "status")
                and all(not r[k] for k in TIMING)
            )
            spans = None
        verify(tuple(r[k] for k in ("reference", *PHASES)) == classify(bounds, spans))
    for case in (*DELAYS, "all"):
        group = [r for r in rows if case == "all" or r["case"] == case]
        known = [r for r in group if r["reference"] != "unknown"]
        result = {
            "case": case,
            "reference": dict(Counter(r["reference"] for r in group)),
        }
        for k in PHASES:
            tallies = Counter(
                r[k]
                if r[k] in ("invalid", "unknown")
                else "correct"
                if r[k] == r["reference"]
                else "wrong"
                for r in known
            )
            result[k] = dict(tallies)
        yield result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", type=Path, nargs=2)
    args = parser.parse_args()
    if args.logs:
        rows = list(reproduce(args.logs))
        writer = csv.DictWriter(
            sys.stdout, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    else:
        with DATA.open(encoding="utf8", newline="") as f:
            rows = list(csv.DictReader(f))
        for row in replay(rows):
            print(json.dumps(row))


if __name__ == "__main__":
    main()
