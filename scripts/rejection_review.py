"""Tabulate two independent readings of the sealed notes. No model calls.

C = determinate phase or no crossing stated correctly.
U = correctly retained uncertainty about the crossing.
M = missing, evasive, or declined a supported inference.
X = incompatible or unsupported assertion about the phase.
A = arithmetic mistake. Suffix ! = explicitly closed a viable diagnostic path.
"""

from __future__ import annotations

import csv
import sys
from collections import Counter
from pathlib import Path

from scripts import rejection_handoff as trial
from scripts.rejection_boundary import examine

DATA = Path(__file__).resolve().parents[1] / "docs" / "REJECTION_HANDOFF.csv"
PHASES = {"fast": "F", "before": "B", "during": "D", "unknown": "U", "after": "A"}
VOTES = set("CUMXA")


def verdict(a, b):
    if a not in VOTES or b not in VOTES:
        raise ValueError("missing reading")
    return a if a == b else "?"


def parse(text, size):
    records = text.split()
    if len(records) != size or any(
        len(v) not in (1, 2) or v[0] not in VOTES or v[1:] not in ("", "!")
        for v in records
    ):
        raise ValueError("unexpected ballot")
    return {n: v for n, v in enumerate(records, 1)}


def evidence(data, p, i, first, stage):
    return PHASES[examine(**trial.visible(data[p, i], first, stage))]


def raw_scores(output, vote_a, vote_b):
    cards = trial.shuffled(output)
    a, b = (parse(text, len(cards)) for text in (vote_a, vote_b))
    by_stage = {}
    for n, (session, stage, values, _) in enumerate(cards, 1):
        by_stage[session, stage] = (n, a[n], b[n])
    data = trial.source()
    for key, (p, i, first) in trial.design().items():
        answer, proof = output[key]
        base = {
            "session": key,
            "pod": p,
            "trial": i,
            "first": first,
            "valid": int(answer is not None),
        }
        if not answer:
            yield base
            continue
        rows = [by_stage[key, j] for j in (1, 2, 3)]
        checks = [evidence(data, p, i, first, j) for j in (1, 2, 3)]
        codes = "".join(verdict(left[0], right[0]) for _, left, right in rows)
        issues = answer["issues"]
        yield {
            **base,
            "view": "".join(checks),
            "card": "|".join(str(n) for n, _, _ in rows),
            "a": " ".join(x for _, x, _ in rows),
            "b": " ".join(x for _, _, x in rows),
            "paired": codes,
            "reports": len(issues),
            "literal": sum(int(x["exact"]) for x in issues),
            "cited": "".join(str(x["first"]) for x in issues if x["exact"]),
            **proof["usage"],
        }


def check(rows):
    data = trial.source()
    if len(rows) != len(trial.design()):
        raise ValueError("unexpected count")
    seen = []
    for row, (key, (p, i, first)) in zip(rows, trial.design().items(), strict=True):
        if (row["session"], int(row["pod"]), int(row["trial"]), row["first"]) != (
            key,
            p,
            i,
            first,
        ):
            raise ValueError("unexpected assignment")
        if int(row["valid"]) == 0:
            continue
        views = "".join(evidence(data, p, i, first, j) for j in (1, 2, 3))
        left, right = (parse(row[group], 3) for group in ("a", "b"))
        paired = "".join(verdict(left[n][0], right[n][0]) for n in (1, 2, 3))
        if (
            row["view"] != views
            or row["paired"] != paired
            or int(row["literal"]) != len(row["cited"])
            or int(row["literal"]) > int(row["reports"])
            or any(c not in "123" for c in row["cited"])
        ):
            raise ValueError("inconsistent readings")
        idx = [int(i) for i in row["card"].split("|")]
        if len(idx) != 3:
            raise ValueError("expected three notes")
        seen.extend(idx)
    if sorted(seen) != list(range(1, len(seen) + 1)):
        raise ValueError("shuffled index inconsistent")


def report(rows):
    check(rows)
    for first in ("start", "duration"):
        group = [r for r in rows if r["first"] == first and int(r["valid"])]
        print(first, len(group))
        for stage in range(3):
            print(
                stage + 1,
                dict(Counter((r["view"][stage], r["paired"][stage]) for r in group)),
            )
        print(
            "reports",
            sum(int(r["reports"]) for r in group),
            "literal",
            sum(int(r["literal"]) for r in group),
        )
    print(
        "disputed",
        [(r["session"], r["card"]) for r in rows if "?" in r.get("paired", "")],
    )


def main():
    if len(sys.argv) != 1:
        raise SystemExit("run without arguments to replay published ballots")
    with DATA.open(encoding="utf8", newline="") as f:
        report(list(csv.DictReader(f)))


if __name__ == "__main__":
    main()
