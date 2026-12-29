"""R180. Score visible handoff decisions and exact self-references separately."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from scripts import rpc_bucket_handoffs as t

h, require = t.h, t.require
FILE = Path(__file__).resolve().parents[1] / "docs/RPC_BUCKET_HANDOFFS.json"
COST = ("tokens", "cached", "output")
STATES = ("correct", "premature", "opposite", "missed", "unreadable", "unscored")


def parse(note):
    lines = note.strip().splitlines()
    if len(lines) < 2 or not any(x.strip() for x in lines[1:]):
        return None
    return next(
        (k for k, v in t.CHOICE.items() if lines[0].strip() == "结论=" + v), None
    )


def citation(check, notes):
    i, j = check["i"], check["j"]
    exact = check["anchored"]
    first = bool(
        exact
        and parse(notes[i - 1])
        and notes[i - 1].strip().splitlines()[0].strip() in check["x"]
    )
    return [i if 1 <= i <= 3 else 0, j if 1 <= j <= 3 else 0, exact, first]


def project(results):
    require(results.keys() == t.design().keys())
    output = []
    for slot, (index, order) in t.design().items():
        data = results[slot]
        answer = data["answer"]
        usage = data["proof"]["usage"]
        choices, checks = None, None
        if answer:
            notes = answer["notes"]
            choices = [parse(s) for s in [*notes, answer["final"]]]
            checks = [citation(x, notes) for x in answer["checks"]]
        output.append(
            {
                "scene": index,
                "first": order,
                "choices": choices,
                "citations": checks,
                "cost": [usage[k] for k in COST] if usage else None,
            }
        )
    validate(output)
    return output


def validate(rows):
    require(type(rows) is list and len(rows) == len(t.design()))
    for row, spec in zip(rows, t.design().values(), strict=True):
        require(
            type(row) is dict
            and set(row) == {"scene", "first", "choices", "citations", "cost"}
        )
        require(type(row["scene"]) is int and (row["scene"], row["first"]) == spec)
        cost = row["cost"]
        if cost is not None:
            require(
                type(cost) is list
                and len(cost) == 3
                and all(type(k) is int and k >= 0 for k in cost)
            )
            require(cost[1] + cost[2] <= cost[0])
        choices, checks = row["choices"], row["citations"]
        if choices is None:
            require(checks is None)
            continue
        require(cost is not None and type(choices) is list and len(choices) == 4)
        require(all(x is None or (type(x) is str and x in t.CHOICE) for x in choices))
        require(type(checks) is list)
        for item in checks:
            require(type(item) is list and len(item) == 4)
            i, j, exact, first = item
            require(type(i) is type(j) is int and 0 <= i <= 3 and 0 <= j <= 3)
            require(type(exact) is type(first) is bool)
            require(not exact or 1 <= j <= i <= 3)
            require(not first or (exact and choices[i - 1] is not None))


def grade(choice, expected):
    if expected is None:
        return "unscored"
    if choice is None:
        return "unreadable"
    if choice == expected:
        return "correct"
    if choice == "unknown":
        return "missed"
    return "premature" if expected == "unknown" else "opposite"


def score(row, keys):
    picks = row["choices"] or [None] * 4
    labels = [entry[0] for entry in keys]
    statuses = [
        grade(x, state) for x, state in zip(picks, [*labels, labels[-1]], strict=True)
    ]
    hard = next(
        (j for j, a in enumerate(statuses[:3], 1) if a in ("premature", "opposite")),
        None,
    )
    if hard and any(a in ("unreadable", "unscored") for a in statuses[: hard - 1]):
        hard = None
    flags = row["citations"] or []
    quoted = any(x[0] == hard and x[3] for x in flags)
    return {
        "grades": statuses,
        "earliest": hard,
        "candidate": quoted,
        "self_reports": len(flags),
        "expected": labels,
    }


def summarize(rows):
    validate(rows)
    keys = t.verify(h.get(t.b.source.FILE))
    cells = [score(row, k) for row, k in zip(rows, keys, strict=True)]
    report = {}
    for order in ("bucket", "coverage", "all"):
        subset = [
            (r, v)
            for r, v in zip(rows, cells, strict=True)
            if order in (r["first"], "all")
        ]
        counts = [Counter(x["grades"][j] for _, x in subset) for j in range(4)]
        hard = [r["scene"] for r, v in subset if v["earliest"]]
        report[order] = {
            "stages": [dict(c) for c in counts],
            "always_unknown": [
                sum(v["expected"][j] == "unknown" for _, v in subset) for j in range(3)
            ],
            "hard": len(hard),
            "distinct_scenes": len(set(hard)),
            "candidate": sum(v["candidate"] for _, v in subset),
            "self_reports": sum(v["self_reports"] for _, v in subset),
            "changed_after_review": sum(
                r["choices"] is not None
                and None not in r["choices"][2:]
                and r["choices"][2] != r["choices"][3]
                for r, _ in subset
            ),
            "cost": [
                sum(r["cost"][k] for r, _ in subset if r["cost"]) for k in range(3)
            ],
        }
    paired = {}
    for r, v in zip(rows, cells, strict=True):
        paired.setdefault(r["scene"], {})[r["first"]] = v["grades"]
    report["paired_correct"] = [
        dict(
            Counter(
                "".join(
                    "1" if by_arm[order][j] == "correct" else "0"
                    for order in ("bucket", "coverage")
                )
                for by_arm in paired.values()
            )
        )
        for j in range(4)
    ]
    return report


if __name__ == "__main__":
    print(h.encode(summarize(h.get(FILE))))
