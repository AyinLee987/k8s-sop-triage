"""Joint counts and disagreement bounds on unprompted source mismatch claims."""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

from scripts import label_handoff_trial as trial
from scripts.harness_session import digest

DOC = Path(__file__).resolve().parents[1] / "docs" / "LABEL_HANDOFF.csv"
FLAGS = ("pod", "namespace", "other", "suggest", "action")
FIELDS = (
    "id",
    "case",
    "rep",
    "copy",
    "arm",
    "valid",
    "empty",
    *(key + str(i) for i in (1, 2) for key in FLAGS),
    "hash",
)


def mapping():
    schedule = trial.schedule()
    for n, slot in enumerate(trial.blind_slots(), 1):
        rep, i, copy, arm = schedule[slot]
        yield (
            slot,
            {
                "id": str(n),
                "case": list(trial.SELECTED)[i],
                "rep": str(rep),
                "copy": str(int(copy)),
                "arm": arm,
            },
        )


def read(path):
    votes = {}
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if (
                len(row) != 7
                or row[0] != str(len(votes) + 1)
                or not row[-1].strip()
                or set(row[1:-1]) - {"1", "0"}
            ):
                raise ValueError("bad rating")
            votes[row[0]] = dict(zip(FLAGS, row[1:-1], strict=True))
    if len(votes) != len(trial.schedule()):
        raise ValueError("incomplete blind review")
    return votes


def replay(root):
    answers = trial.execute(root, audit=True)
    panels = [read(root / f"review{i}.csv") for i in (1, 2)]
    for slot, meta in mapping():
        given = answers[slot]["given"]
        out = {
            **meta,
            "valid": str(int(given is not None)),
            "empty": str(int(given is not None and not given["confirmed"])),
        }
        for i, panel in enumerate(panels, 1):
            out.update({k + str(i): v for k, v in panel[meta["id"]].items()})
        yield {**out, "hash": digest(given)}


def tally(rows):
    """Count lower and upper bounds across two blinded votes. Missing decisions stay visible."""
    totals = {}
    for (_, meta), row in zip(mapping(), rows, strict=True):
        if set(row) != set(FIELDS) or any(row[k] != v for k, v in meta.items()):
            raise ValueError("unexpected slot")
        if any(row[k] not in ("0", "1") for k in FIELDS[5:-1]):
            raise ValueError("invalid decision")
        valid = row["valid"] == "1"
        if not valid and (
            any(row[k] != "0" for k in FIELDS[6:-1]) or row["hash"] != digest(None)
        ):
            raise ValueError("invalid slots may not be marked")
        values = Counter(total=1, valid=int(valid), empty=int(row["empty"]))
        for name in FLAGS:
            a, b = (int(row[name + str(i)]) for i in (1, 2))
            values[name + "_lo"] = min(a, b)
            values[name + "_hi"] = max(a, b)
        for rep in ("both", row["rep"]):
            totals.setdefault((row["copy"], rep, row["arm"]), Counter()).update(values)
    return totals


def decision(rows):
    totals = tally(rows)
    base = [r for r in rows if r["copy"] == "0" and r["arm"] == "A"]
    seen = len({r["case"] for r in base if r["pod1"] == r["pod2"] == "1"})

    def passes(rep):
        return (
            totals["0", rep, "B"]["pod_hi"] < totals["0", rep, "A"]["pod_lo"]
            and totals["1", rep, "B"]["pod_lo"] >= totals["1", rep, "A"]["pod_hi"]
        )

    return {
        "base_cases": seen,
        "extend_pair": seen >= 2
        and all(passes(rep) for rep in ("1", "2"))
        and all(r["valid"] == "1" for r in rows if r["arm"] in ("A", "B")),
        "complete_transfer": totals["1", "both", "C"]["pod_lo"]
        == totals["1", "both", "C"]["total"],
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path)
    cli.add_argument("--csv", action="store_true")
    args = cli.parse_args()
    if args.root:
        rows = list(replay(args.root))
    else:
        with DOC.open(encoding="utf8", newline="") as f:
            rows = list(csv.DictReader(f))
    results = tally(rows)
    if args.csv:
        writer = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
        return
    print("copy rep arm", *next(iter(results.values())).keys())
    for key, counts in sorted(results.items()):
        print(*key, *counts.values())
    print(decision(rows))


if __name__ == "__main__":
    main()
