"""Audit relative timestamps and gate decisions; no access to raw node or pod identity."""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from pathlib import Path

PAPER = Path(__file__).resolve().parents[1] / "docs" / "LIVENESS_IDENTITY.csv"
PHASE = ("node0", "pods0", "ordinary0", "aux", "ordinary1", "pods1", "node1")
TIMES = tuple(p + s for p in PHASE for s in ("_start", "_end"))
FIELDS = (
    "sample",
    *TIMES,
    "wall_from_start",
    "before",
    "after",
    "within",
    "aux_case",
    "aux_cross",
    "aux_since",
    "verdict",
    "issues",
)


def convert(folder):
    files = sorted(folder.glob("checks-*.json"))
    if [p.name for p in files] != [f"checks-{i}.json" for i in range(1, 4)]:
        raise ValueError("incomplete audit")
    for p in files:
        data = json.loads(p.read_text(encoding="utf8"))
        if "error" in data:
            raise ValueError("incomplete read")
        data.update(
            zip(
                TIMES, (v for interval in data.pop("ms") for v in interval), strict=True
            )
        )
        data["issues"] = "|".join(data["issues"])
        yield {k: "" if v is None else str(v) for k, v in data.items()}


def verify(rows):
    if len(rows) != 3:
        raise ValueError("need three guard reads")
    last = -1
    initial = None
    result = []
    for n, r in enumerate(rows, 1):
        if set(r) != set(FIELDS) or int(r["sample"]) != n:
            raise ValueError("capture mismatch")
        times = [int(r[k]) for k in TIMES]
        wall = float(r["wall_from_start"])
        if (
            not math.isfinite(wall)
            or times != sorted(times)
            or times[0] <= last
            or abs(1000 * wall - times[6]) > 1000
        ):
            raise ValueError("invalid chronology")
        last = times[-1]
        v, w, d = [float(r[k]) for k in ("before", "after", "within")]
        if (
            not all(map(math.isfinite, (v, w, d)))
            or (n == 1 and v != 0)
            or not math.isclose(w - v, d, rel_tol=0, abs_tol=1e-9)
        ):
            raise ValueError("inconsistent time differences")
        tags = r["issues"].split("|") if r["issues"] else []
        if (
            r["verdict"] != str(not tags)
            or ("since.started" in tags) != (v != 0)
            or ("within.started" in tags) != (d != 0)
        ):
            raise ValueError("inconsistent guard")
        if r["aux_case"] == "ok":
            diff = float(r["aux_cross"])
            if not math.isfinite(diff):
                raise ValueError("nonfinite auxiliary difference")
            if n == 1:
                initial = diff
            if initial is not None:
                change = float(r["aux_since"])
                if not math.isclose(
                    v + diff - initial, change, rel_tol=0, abs_tol=1e-9
                ):
                    raise ValueError("inconsistent auxiliary change")
            elif r["aux_since"]:
                raise ValueError("missing baseline")
        elif (
            r["aux_case"] not in ("absent", "duplicate", "invalid")
            or r["aux_since"]
            or r["aux_cross"]
        ):
            raise ValueError("invalid auxiliary")
        result.append(
            (n, times[6], v, w, r["aux_cross"], r["aux_since"], r["issues"] or "pass")
        )
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path)
    cli.add_argument("--csv", action="store_true")
    args = cli.parse_args()
    if args.input:
        rows = list(convert(args.input))
    else:
        with PAPER.open(encoding="utf8", newline="") as stream:
            rows = list(csv.DictReader(stream))
    summary = verify(rows)
    if not args.csv:
        print("sample read_ms before_s after_s aux_cross_s aux_since_s guard")
        for row in summary:
            print(*row)
        return
    writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
