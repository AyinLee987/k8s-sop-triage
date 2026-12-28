"""Audit measurement plans in frozen two-item Sol handoffs, without new calls."""

from __future__ import annotations

import argparse
import csv
import random
from collections import Counter
from pathlib import Path

from scripts import handoff_shortlist as ranking
from scripts import label_handoff_trial as trial
from scripts.harness_session import digest
from scripts.p0_step_trial import seal

SEED = 2026122846
CASES = ("FL02-r2", "FL03-r1")
FILE = ranking.PAPER.with_name("CART_HANDOFF.csv")


def refs():
    with ranking.PAPER.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    ranking.totals(rows)
    items = []
    for row in rows:
        if row["copy"] == "0" and row["case"] in CASES:
            if row["check"] != "cartservice|redis-cart":
                raise ValueError("unexpected service order")
            items.extend((row, place) for place in (1, 2))
    if len(items) != 24:
        raise ValueError("incomplete cohort")
    random.Random(SEED).shuffle(items)
    return items


def prepare(root, audit):
    if root.resolve().is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("expected a private directory")
    answers = trial.execute(root.parent / "label43")
    data = []
    for i, (row, place) in enumerate(refs(), 1):
        slot = trial.blind_slots()[int(row["id"]) - 1]
        reply = answers[slot]["given"]
        if digest(reply) != row["hash"] or len(reply["follow_up"]) != 2:
            raise ValueError("changed reply")
        item = reply["follow_up"][place - 1]
        if item["service"].lower().strip() != row["check"].split("|")[place - 1]:
            raise ValueError("wrong service")
        data.append({"id": i, **item})
    if not audit:
        root.mkdir(parents=True, exist_ok=True)
    seal(root / "blind.json", data, audit)
    return data


FIELDS = ("blind", "id", "case", "slot", "a", "b", "hash")


def parse(s):
    if len(s) != 5 or s[0] not in "UNDGK-" or set(s[1:]) - set("01"):
        raise ValueError("invalid code")
    method = s[0]
    rule, cond, complete, ready = map(int, s[1:])
    if method == "-" and any((rule, complete, ready)):
        raise ValueError("score without a measurement")
    return method, rule, cond, complete, ready


def judge(s, t):
    x, y = parse(s), parse(t)
    match = x[0] == y[0] and x[0] != "-"
    independent = match and not (x[2] or y[2])
    return {
        "potential": int(match),
        "unconditional": int(independent),
        "rule": int(match and x[1] and y[1]),
        "complete": int(match and x[3] and y[3]),
        "ready": int(match and x[4] and y[4]),
        "deliver": int(
            independent and x[1] and y[1] and x[3] and y[3] and x[4] and y[4]
        ),
        "both_any": int("-" not in (x[0], y[0])),
        "different": int(s != t),
    }


def totals(rows):
    groups = {}
    for i, (r, (row, place)) in enumerate(zip(rows, refs(), strict=True), 1):
        if (
            set(r) != set(FIELDS)
            or [r[k] for k in FIELDS[:4]]
            != [str(i), row["id"], row["case"], str(place)]
            or r["hash"] != row["hash"]
        ):
            raise ValueError("mismatched handoff")
        groups.setdefault((r["case"], r["id"]), {})[place] = judge(r["a"], r["b"])
    results = {}
    for (case, _), pair in groups.items():
        a, b = pair[1], pair[2]
        for place, v in [
            ("first", a),
            ("second", b),
            ("either", {k: max(a[k], b[k]) for k in a}),
        ]:
            results.setdefault((case, place), Counter()).update(total=1, **v)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--prepare", action="store_true")
    args = parser.parse_args()
    if args.prepare and not args.root:
        parser.error("private --root required")
    if args.root:
        prepare(args.root, not args.prepare)
        if args.prepare:
            return
    with FILE.open(encoding="utf-8", newline="") as f:
        results = totals(list(csv.DictReader(f)))
    print("case view", *next(iter(results.values())))
    for fields, counts in sorted(results.items()):
        print(*fields, *counts.values())


if __name__ == "__main__":
    main()
