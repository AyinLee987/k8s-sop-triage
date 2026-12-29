"""Compare evidence-qualified cart tail decisions without grading future hindsight."""

from collections import Counter
from pathlib import Path

from scripts import cart_p95_handoffs as t
from scripts import rpc_bucket_score as prior

h, require = t.h, t.require
FILE = Path(__file__).resolve().parents[1] / "docs/CART_P95_HANDOFFS.json"


def parse(note):
    lines = note.strip().splitlines()
    if len(lines) < 2 or not any(s.strip() for s in lines[1:]):
        return None
    return next(
        (k for k, v in t.LABELS.items() if lines[0].strip() == "结论=" + v), None
    )


def project(results):
    require(results.keys() == t.design().keys())
    rows = []
    for slot, (index, arm) in t.design().items():
        record = results[slot]
        a = record["answer"]
        usage = record["proof"]["usage"]
        choices = checks = None
        if a:
            choices = [parse(x) for x in [*a["notes"], a["final"]]]
            checks = [
                [
                    item["i"] if 1 <= item["i"] <= 3 else 0,
                    item["j"] if 1 <= item["j"] <= 3 else 0,
                    item["anchored"],
                ]
                for item in a["checks"]
            ]
        rows.append(
            {
                "window": index,
                "first": arm,
                "choices": choices,
                "citations": checks,
                "cost": [usage[k] for k in prior.COST] if usage else None,
            }
        )
    validate(rows)
    return rows


def validate(rows):
    require(type(rows) is list and len(rows) == len(t.design()))
    for row, case in zip(rows, t.design().values(), strict=True):
        require(
            type(row) is dict
            and set(row) == {"window", "first", "choices", "citations", "cost"}
        )
        require(type(row["window"]) is int and (row["window"], row["first"]) == case)
        choices, checks, cost = row["choices"], row["citations"], row["cost"]
        if cost is not None:
            require(
                type(cost) is list
                and len(cost) == 3
                and all(type(c) is int and c >= 0 for c in cost)
            )
            require(cost[1] + cost[2] <= cost[0])
        if choices is None:
            require(checks is None)
            continue
        require(
            cost is not None
            and type(choices) is list
            and len(choices) == 4
            and type(checks) is list
        )
        require(all(x is None or (type(x) is str and x in t.LABELS) for x in choices))
        for check in checks:
            require(type(check) is list and len(check) == 3)
            i, j, exact = check
            require(
                type(i) is type(j) is int
                and 0 <= i <= 3
                and 0 <= j <= 3
                and type(exact) is bool
            )
            require(not exact or 1 <= j <= i <= 3)


def summarize(rows):
    validate(rows)
    records = t.load_material()
    keys = t.verify()
    reports = {}
    for arm in (*t.FILES, "all"):
        labels = [Counter() for _ in range(4)]
        always = [0] * 4
        naive = [0] * 4
        citations = updated = 0
        cost = [0, 0, 0]
        for row, stages in zip(rows, keys, strict=True):
            if arm not in (row["first"], "all"):
                continue
            expected = stages + [stages[-1]]
            simple = (
                "yes" if records[row["window"] - 1]["post_ns"] >= t.TARGET else "no"
            )
            choices = row["choices"] or [None] * 4
            for j, (pick, answer) in enumerate(zip(choices, expected, strict=True)):
                labels[j][prior.grade(pick, answer)] += 1
                always[j] += int(answer == "unknown")
                naive[j] += int(answer == simple)
            updated += None not in choices[2:] and choices[2] != choices[3]
            citations += len(row["citations"] or [])
            if row["cost"]:
                cost = [x + y for x, y in zip(cost, row["cost"], strict=True)]
        reports[arm] = {
            "results": [dict(x) for x in labels],
            "always_unknown": always,
            "post_only": naive,
            "citations": citations,
            "changed_after_review": updated,
            "cost": cost,
        }
    return reports


if __name__ == "__main__":
    print(h.encode(summarize(h.get(FILE))))
