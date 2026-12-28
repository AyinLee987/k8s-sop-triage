"""Reconstruct the two-page comparison. These historical annotations are not a production classifier."""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from itertools import combinations
from pathlib import Path

from scripts import handoff_evidence as ev

DOC = Path(__file__).resolve().parents[1] / "docs" / "HANDOFF_EVIDENCE.csv"
TAGS = {
    "FL05": ("pay", {3, 12, 15, 29, 64, 72, 75, 90, 108, 156}, {57, 136, 177}),
    "FL06": ("ship", {16, 48, 119}, {22, 135}),
    "FL09": ("catalog", {47, 53, 68, 101, 142, 172}, {18, 84, 166}),
}
SAME_NAME = {frozenset((47, 84)), frozenset((142, 166))}
# No pair met the deployment/period or direct request-link requirement
# in the blinded assessment. The stricter criterion is separate from recall.
BOUND = set()
FIELDS = (
    "case",
    "arm",
    "first",
    "second",
    "first_call",
    "second_call",
    "first_visible",
    "second_visible",
    "chars",
    "config",
    "runtime",
    "both",
    "named",
    "strict",
    "ceiling",
    "candidate_count",
    "skipped",
)


def verify_reviews(root):
    for name, configs, observations in TAGS.values():
        marks = {}
        with (root / (name + ".csv")).open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.reader(stream):
                key = int(row[0])
                if (
                    key in marks
                    or row[1] not in ("A", "B", "AB", "U")
                    or not row[2].strip()
                ):
                    raise ValueError("invalid review")
                marks[key] = row[1]
        if {k for k, v in marks.items() if "A" in v} != configs or {
            k for k, v in marks.items() if "B" in v
        } != observations:
            raise ValueError("review changed")


def score(case, pair):
    _, configs, outcomes = TAGS[case[:4]]
    keys = frozenset(pair)
    if len(keys) != 2:
        raise ValueError("two distinct pages required")
    x, y = bool(keys & configs), bool(keys & outcomes)
    return tuple(map(int, (x, y, x and y, keys in SAME_NAME, keys in BOUND)))


def rows(root):
    cases = ev.corpus()
    ev.pack(root, cases, True)
    verify_reviews(root)
    ids = ev.shuffled(cases)
    for c, (query, pages, skipped) in cases.items():
        ceiling = max(
            score(c, pair)[2]
            for pair in combinations([ids[c, i] for i in range(len(pages))], 2)
        )
        for arm, (a, b) in ev.select(query, pages).items():
            first, second = pages[a], pages[b]
            pair = (ids[c, a], ids[c, b])
            size = sum(len(s) for page in (first, second) for s in page["parts"])
            values = (
                c,
                arm,
                *pair,
                first["issued"],
                second["issued"],
                first["available"],
                second["available"],
                size,
                *score(c, pair),
                ceiling,
                len(pages),
                skipped,
            )
            yield dict(zip(FIELDS, values, strict=True))


def aggregate(data):
    counts = {arm: Counter() for arm in "ABCD"}
    expected = [(c, arm) for c in ev.CASES for arm in "ABCD"]
    for (c, arm), row in zip(expected, data, strict=True):
        if set(row) != set(FIELDS) or row["case"] != c or row["arm"] != arm:
            raise ValueError("unexpected case or arm")
        pair = int(row["first"]), int(row["second"])
        if (
            tuple(int(row[k]) for k in FIELDS[9:14]) != score(c, pair)
            or not 0 < int(row["chars"]) <= 24000
        ):
            raise ValueError("invalid evidence row")
        counts[arm].update({k: int(row[k]) for k in FIELDS[8:15]})
    return counts


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path)
    cli.add_argument("--csv", action="store_true")
    args = cli.parse_args()
    if args.root:
        data = list(rows(args.root))
    else:
        with DOC.open(encoding="utf8", newline="") as stream:
            data = list(csv.DictReader(stream))
    totals = aggregate(data)
    if args.csv:
        out = csv.DictWriter(sys.stdout, fieldnames=FIELDS, lineterminator="\n")
        out.writeheader()
        out.writerows(data)
    else:
        for arm, ct in totals.items():
            print(arm, dict(ct))


if __name__ == "__main__":
    main()
