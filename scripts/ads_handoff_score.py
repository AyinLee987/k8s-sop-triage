"""R185. Score visible claims at registration. Exact quotations need separate review."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from scripts import ads_handoffs as t
from scripts import rpc_bucket_score as prior

h, require = t.h, t.require
FILE = Path(__file__).resolve().parents[1] / "docs/ADS_HANDOFFS.json"
LABELS = {"是": "yes", "否": "no", "未定": "unknown"}
FIELDS = ("target", "extra", "ads")
HEADER = re.compile(
    r"\s*[|｜]\s*".join(
        name + r"\s*[=＝]\s*(是|否|未定)" for name in ("本侧", "额外", "广告")
    )
)


def parse(note):
    """No partial extraction from prose if the mandatory header is malformed."""
    if type(note) is not str:
        return None
    lines = note.splitlines()
    if not any(line.strip() for line in lines[1:]):
        return None
    match = HEADER.fullmatch(lines[0].strip())
    return [LABELS[x] for x in match.groups()] if match else None


def _citation(item):
    i, j = item["i"], item["j"]
    require(type(i) is type(j) is int)
    return [i if 1 <= i <= 3 else 0, j if 1 <= j <= 3 else 0, item["anchored"]]


def project(results):
    """Only registered decisions, citation positions and token counts can leave here."""
    plan = t.design()
    require(type(results) is dict and results.keys() == plan.keys())
    rows = []
    for slot, (index, first, complete) in plan.items():
        record = results[slot]
        answer, usage = record["answer"], record["proof"]["usage"]
        choices = checks = None
        if answer is not None:
            choices = [parse(n) for n in [*answer["notes"], answer["final"]]]
            checks = [_citation(item) for item in answer["checks"]]
        rows.append(
            {
                "window": index,
                "first": first,
                "complete": complete,
                "choices": choices,
                "citations": checks,
                "cost": [usage[k] for k in prior.COST] if usage else None,
            }
        )
    validate(rows)
    return rows


def _triple(values):
    return type(values) is list and len(values) == 3


def _choice(picks):
    return _triple(picks) and all(
        type(p) is str and p in LABELS.values() for p in picks
    )


def validate(rows):
    plan = t.design()
    require(type(rows) is list and len(rows) == len(plan))
    for row, case in zip(rows, plan.values(), strict=True):
        require(
            type(row) is dict
            and row.keys()
            == {"window", "first", "complete", "choices", "citations", "cost"}
        )
        require(
            type(row["window"]) is int
            and type(row["first"]) is str
            and type(row["complete"]) is bool
            and (row["window"], row["first"], row["complete"]) == case
        )
        picks, checks, cost = row["choices"], row["citations"], row["cost"]
        if cost is not None:
            require(
                _triple(cost) and all(type(n) is int and 0 <= n < 2**53 for n in cost)
            )
            require(cost[1] + cost[2] <= cost[0])
        if picks is None:
            require(checks is None)
            continue
        require(cost is not None and type(picks) is list and len(picks) == 4)
        require(all(p is None or _choice(p) for p in picks))
        require(type(checks) is list)
        for check in checks:
            require(_triple(check))
            i, j, anchored = check
            require(type(i) is type(j) is int and 0 <= i <= 3 and 0 <= j <= 3)
            require(type(anchored) is bool and (not anchored or 1 <= j <= i <= 3))


def score(row, keys):
    """Find the earliest explicit wrong assertion in the three registered headers.

    An abstention on available evidence loses accuracy but asserts nothing.
    A missing earlier header prevents claiming any later one was the first error.
    """
    require(len(keys) == 3 and all(_choice(k) for k in keys))
    expected = [*keys, keys[-1]]
    choices = row["choices"] or [None] * 4
    grades = [
        [
            prior.grade(value, key)
            for value, key in zip(pick or [None] * 3, truth, strict=True)
        ]
        for pick, truth in zip(choices, expected, strict=True)
    ]
    correct = [
        None if "unreadable" in group else group == ["correct"] * 3 for group in grades
    ]
    first = next(
        (
            i
            for i, group in enumerate(grades[:3], 1)
            if "premature" in group or "opposite" in group
        ),
        None,
    )
    unresolved = None in correct[: first or 3]
    if unresolved:
        first = None
    return {
        "expected": expected,
        "grades": grades,
        "correct": correct,
        "earliest": first,
        "unresolved": unresolved,
        "anchor_at_earliest": any(
            i == first and exact for i, _, exact in row["citations"] or []
        ),
    }


def _transition(before, after):
    if before is None or after is None:
        return "missing"
    if before == after:
        return "both_correct" if before else "neither_correct"
    return "gained" if after else "lost"


def _group(items):
    stages = []
    for j in range(4):
        claims = Counter(status for _, cell in items for status in cell["grades"][j])
        opportunities = Counter(k for _, cell in items for k in cell["expected"][j])
        stages.append(
            {
                "all_correct": sum(cell["correct"][j] is True for _, cell in items),
                "missing": sum(cell["correct"][j] is None for _, cell in items),
                "claims": dict(claims),
                "opportunities": dict(opportunities),
            }
        )
    return {
        "sessions": len(items),
        "missing_responses": sum(r["choices"] is None for r, _ in items),
        "missing_usage": sum(r["cost"] is None for r, _ in items),
        "stages": stages,
        "earliest": [sum(c["earliest"] == i for _, c in items) for i in (1, 2, 3)],
        "windows_with_located_error": len(
            {r["window"] for r, c in items if c["earliest"]}
        ),
        "unresolved": sum(c["unresolved"] for _, c in items),
        "anchor_at_earliest": sum(c["anchor_at_earliest"] for _, c in items),
        "citations": sum(len(r["citations"] or []) for r, _ in items),
        "review": dict(Counter(_transition(*c["correct"][2:]) for _, c in items)),
        # A fix and a new mistake in the same memo can cancel in the note score.
        "review_claims": dict(
            Counter(
                "missing"
                if "unreadable" in (before, after)
                else _transition(before == "correct", after == "correct")
                for _, c in items
                for before, after in zip(*c["grades"][2:], strict=True)
            )
        ),
        "cost": [sum(r["cost"][j] for r, _ in items if r["cost"]) for j in range(3)],
    }


def _pairs(cells, axis, before, after):
    # Hold the physical window and the other assignment fixed.
    return [
        dict(
            Counter(
                _transition(values[j], cells[(*key[:axis], after, *key[axis + 1 :])][j])
                for key, values in cells.items()
                if key[axis] == before
            )
        )
        for j in range(4)
    ]


def summarize(rows, *, material=None):
    validate(rows)
    if material is None:
        material = t.load_material()
    require(len(material) == 8)
    items = []
    paired = {}
    for row in rows:
        index, first, full = row["window"], row["first"], row["complete"]
        keys = [t.key(material[index - 1], first, full, j) for j in (1, 2, 3)]
        cell = score(row, keys)
        items.append((row, cell))
        paired[index, first, full] = cell["correct"]
    report = {"all": _group(items)}
    for key, value, name in (
        ("first", "content", "content"),
        ("first", "latency", "latency"),
        ("complete", True, "complete"),
        ("complete", False, "withheld"),
    ):
        report[name] = _group([(r, c) for r, c in items if r[key] == value])
    # Keep known negatives and true positives distinct, and omit the review here.
    report["drafts_by_claim"] = {
        field: {
            truth: dict(
                Counter(
                    c["grades"][j][k]
                    for _, c in items
                    for j in range(3)
                    if c["expected"][j][k] == truth
                )
            )
            for truth in LABELS.values()
        }
        for k, field in enumerate(FIELDS)
    }
    report["latency_to_content"] = _pairs(paired, 1, "latency", "content")
    report["withheld_to_complete"] = _pairs(paired, 2, False, True)
    return report


if __name__ == "__main__":
    print(h.encode(summarize(h.get(FILE))))
