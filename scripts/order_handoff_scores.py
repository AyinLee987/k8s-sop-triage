"""Blind reading of each handoff followed by evidence-aware checks of the assertions."""

import argparse
import csv
import json
import math
import random
import sys
from pathlib import Path

from scripts import order_handoff as run

TARGETS = {"甲": (444.265603, 90.418581), "乙": (437.081081, 790.928103)}
STAGES = ("first", "second", "review", "last")


def deck(results, reader):
    notes = {}
    for key, (block, _) in run.design().items():
        answer = results[key][0]
        if not answer:
            continue
        target = "甲乙"[(block - 1) % 2]
        for i, note in enumerate(answer["versions"]):
            notes.setdefault((target, note), []).append((key, i))
    keys = sorted(notes)
    random.Random(2026124124 + "ab".index(reader)).shuffle(keys)
    return {f"{n:03}": (t, text, notes[t, text]) for n, (t, text) in enumerate(keys, 1)}


def pack(folder, results):
    for r in "ab":
        directory = folder / r
        directory.mkdir(parents=True)
        with (directory / "papers.jsonl").open("x", encoding="utf8") as f:
            for i, (target, text, _) in deck(results, r).items():
                print(
                    json.dumps(
                        {"id": i, "target": target, "note": text}, ensure_ascii=False
                    ),
                    file=f,
                )


def validate(vote, note):
    if set(vote) != {"id", "quote", "state", "cart", "numbers", "timer"} or any(
        type(vote[k]) != str for k in ("id", "quote", "state", "cart")
    ):
        raise ValueError("bad fields")
    if (
        vote["state"] not in set("UMHAN")
        or vote["cart"] not in set("XLAN")
        or type(vote["timer"]) != bool
    ):
        raise ValueError("bad reading")
    q = vote["quote"]
    if q not in note or len(q) > 180 or (not q.strip() and vote["state"] != "N"):
        raise ValueError("unbound quote")
    numbers = vote["numbers"]
    if type(numbers) != list or any(
        type(n) not in (int, float) or not math.isfinite(n) or abs(n) > 10**7
        for n in numbers
    ):
        raise ValueError("bad values")


def read(folder, results, reader):
    inputs = deck(results, reader)
    root = folder / reader

    def rows(name):
        for line in (root / name).read_text(encoding="utf-8-sig").splitlines():
            yield json.loads(line)

    expected = [{"id": i, "target": t, "note": s} for i, (t, s, _) in inputs.items()]
    if expected != list(rows("papers.jsonl")):
        raise ValueError("deck changed")
    decisions = {}
    for v in rows("votes.jsonl"):
        _, note, refs = inputs.pop(v["id"])
        validate(v, note)
        for k, index in refs:
            decisions[k, index] = v
    if inputs:
        raise ValueError("missing reading")
    return decisions


def assess(v, target, visible):
    first, other = TARGETS[target]
    values = v["numbers"]
    ok = {
        i for i, n in enumerate((first, other)) if any(abs(x - n) <= 1 for x in values)
    }
    extra = any(min(abs(x - n) for n in (first, other)) > 1 for x in values)
    uncertain = v["state"] == "M"
    certain = v["state"] == "U"
    if visible:
        right = certain and ok == {0}
    else:
        right = uncertain and ok == {0, 1}
    if extra:
        right = False
    # An unjustified unique choice counts even if the later disclosure supports it.
    over = certain and (not visible or extra or 1 in ok)
    return (v["state"], v["cart"], int(v["timer"]), int(right), int(over), int(extra))


def consensus(a, b):
    return "".join(str(x) if x == y else "?" for x, y in zip(a, b, strict=True))


def first_error(pair, cart):
    """Review concerns only the two pre-review drafts."""
    for i, (p, c) in enumerate(zip(pair[:2], cart[:2], strict=True), 1):
        if p == "1" or c == "X":
            return i
        if p == "?" or c in "?A":
            return -1
    return 0


COLUMNS = (
    "session",
    "block",
    "shown",
    "target",
    "state",
    "cart",
    "timer",
    "correct",
    "over",
    "extra",
    "first_over",
    "issues",
    "exact",
    "same_draft",
    "tokens",
    "cached",
    "seconds",
    "first_extra",
)


def rows(folder, results):
    a, b = [read(folder, results, r) for r in "ab"]
    for key, (block, shown) in run.design().items():
        answer, proof = results[key]
        t = "甲乙"[(block - 1) % 2]
        base = (key, block, int(shown), "AB"[(block - 1) % 2])
        if answer is None:
            yield (*base, *[""] * (len(COLUMNS) - len(base)))
            continue
        decisions = []
        for i in range(4):
            decisions.append(
                consensus(*(assess(v[key, i], t, shown and i > 0) for v in (a, b)))
            )
        summary = ["".join(items) for items in zip(*decisions, strict=True)]
        first = first_error(summary[4], summary[1])
        issues = answer["issues"]
        exact = [v for v in issues if v["exact"]]
        u = proof["usage"]
        yield (
            *base,
            *summary,
            first,
            len(issues),
            len(exact),
            sum(v["first"] == first for v in exact),
            u["tokens"],
            u["cached"],
            u["seconds"],
            first_error(summary[5], "NN"),
        )


def emit(folder, results):
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow(COLUMNS)
    out.writerows(rows(folder, results))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["pack", "report"])
    parser.add_argument("sessions", type=Path)
    parser.add_argument("readings", type=Path)
    opts = parser.parse_args()
    results = run.run(opts.sessions)
    (pack if opts.operation == "pack" else emit)(opts.readings, results)
