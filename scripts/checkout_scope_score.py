"""R187. Rebuild the two-page handoff from deidentified, menu-relative receipts."""

import re
from collections import Counter
from decimal import Decimal
from itertools import combinations

from scripts import checkout_resource_outcomes as previous
from scripts import checkout_scope as task
from scripts import checkout_scope_loss as loss

h, require = task.h, task.require
ROOT = task.slope.ROOT
FILE = "CHECKOUT_SCOPE.json"
COST = ("tokens", "cached", "output")


def within(claim, truth):
    return 2 * abs(Decimal(claim) - truth) <= Decimal(1).scaleb(
        Decimal(claim).as_tuple().exponent
    )


def inspect_numbers(case, order, values):
    """Descriptive check. A matching pair need not be the pair used by the author."""
    require(type(values) is list and len(values) == 6)
    require(
        all(
            x is None or (type(x) is str and re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,7}", x))
            for x in values
        )
    )
    mistakes = []
    for j, side in enumerate(order):
        evidence = []
        for phase, claim in zip(
            ("before", "now"), values[3 * j : 3 * j + 2], strict=True
        ):
            points = sorted(case["times"][phase][side])

            def average(a, b, points=points):
                return Decimal(points[a - 1] + points[b - 1]) / 2_000_000

            mid = average(6, 7)
            candidates = []
            if claim is not None and not within(claim, mid):
                candidates = [
                    (a, b)
                    for a, b in combinations(range(1, 13), 2)
                    if within(claim, average(a, b))
                ]
                mistakes.append(
                    [side, phase, claim, str(mid), [list(p) for p in candidates]]
                )
            evidence.append(
                (mid, average(*candidates[0]) if len(candidates) == 1 else mid)
            )
        claim = values[3 * j + 2]
        delta = abs(evidence[1][0] - evidence[0][0])
        if claim is not None and not within(claim, delta):
            alternate = abs(evidence[1][1] - evidence[0][1])
            mistakes.append(
                [side, "delta", claim, str(delta), within(claim, alternate)]
            )
    return mistakes


def numerals(answer):
    """R187 only. Transcribe magnitudes in display order, checked against the prose."""
    if not answer:
        return [None] * 6
    values = re.findall(r"[0-9]+\.[0-9]+", answer)
    if len(values) == 2:
        return [None, None, values[0], None, None, values[1]]
    if len(values) == 4:
        return [*values[:2], None, *values[2:], None]
    if len(values) == 5:
        return [*values, None]
    require(len(values) == 6)
    return values


def project(records, folder=ROOT):
    """Keep requested indices, return status, decision codes and usage only."""
    entries = task.entries(folder)
    require(records.keys() == entries.keys())
    rows = {}
    for slot, (_, order, _, menu) in task.design().items():
        r = records[slot]
        prompt, pages = entries[slot]
        require(r["prompt"] == h.digest(prompt) and r["pages"] == h.digest(pages))
        proof = r["proof"]
        previous.check(proof, r["answer"])
        seq = proof["calls"]
        calls = []
        for j, c in enumerate(seq[:2]):
            index = c["issued"]
            if index is None or not 1 <= index <= len(menu):
                index = 0
            joint = j and (c["batch"] == seq[0]["batch"] or c["start"] < seq[0]["end"])
            calls.append([index, c["ok"], 1 if joint else j + 1])
        rows[slot] = {
            "calls": calls,
            "issue": proof["issue"],
            "extra": max(0, len(seq) - 2),
            "answer": task.parse(r["answer"], order),
            "values": numerals(r["answer"]),
            "cost": [proof["usage"][k] for k in COST] if proof["usage"] else None,
        }
    return rows


def decode(row, menu):
    require(
        type(row) is dict
        and set(row) == {"calls", "answer", "issue", "extra", "cost", "values"}
    )
    issue = row["issue"]
    require(type(issue) is str and issue in previous.ISSUES)
    require(not issue or row["answer"] is None)
    require(not issue or row["values"] == [None] * 6)
    cost = row["cost"]
    if cost is None:
        require(bool(issue))
    else:
        require(type(cost) is list and len(cost) == 3)
        require(all(type(n) is int and n >= 0 for n in cost))
        require(cost[0] >= cost[1] + cost[2])
    seq = row["calls"]
    extra = row["extra"]
    require(type(seq) is list and len(seq) <= 2)
    require(type(extra) is int and extra >= 0 and (extra > 0) == (issue == "budget"))
    require(not extra or len(seq) == 2)
    calls = []
    for item in seq:
        require(type(item) is list and len(item) == 3)
        i, ok, batch = item
        require(type(i) is int and 0 <= i <= len(menu))
        page = menu[i - 1] if i else "invalid"
        calls.append([page if page in loss.PAGES else "cpu", ok, batch])
    return calls


def totals(group):
    stats = [r["score"] for r in group]
    calls = [r["calls"] for r in group]

    def first(c):
        if not c:
            return "none"
        if len(c) > 1 and c[1][2] == 1:
            return "joint"
        return c[0][0]

    return {
        "n": len(group),
        "ok": sum(s["ok"] for s in stats),
        "enough": sum(s["enough"] for s in stats),
        "control_errors": sum(r["control_errors"] for r in group),
        "grade": dict(Counter(g for s in stats for g in s["grades"])),
        "loss": dict(Counter(s["loss"] for s in stats)),
        "first": dict(Counter(first(c) for c in calls)),
        "pages": dict(Counter(p for c in calls for p, _, _ in c)),
        "failed": sum(not ok for c in calls for _, ok, _ in c),
        "queries": sum(len(c) for c in calls) + sum(r["extra"] for r in group),
        "cost": {
            k: sum(r["cost"][i] for r in group if r["cost"]) for i, k in enumerate(COST)
        },
        "missing_cost": sum(r["cost"] is None for r in group),
    }


def summarize(rows, folder=ROOT):
    plan = task.design()
    require(type(rows) is dict and rows.keys() == plan.keys())
    cases = task.material(task.slope.first.read(folder / task.slope.new.FILE.name))
    traces = {}
    mistakes = {}
    for slot, (stage, order, arm, menu) in plan.items():
        row = rows[slot]
        calls = decode(row, menu)
        mismatch = inspect_numbers(cases[stage], order, row["values"])
        if mismatch:
            mistakes[slot] = mismatch
        expected = task.reference(cases[stage])
        score = loss.evaluate(arm, calls, row["answer"], expected)
        answer = row["answer"]
        control = previous.target(stage) is None
        if control:
            require(expected == ["no", "no", "none"])
        errors = (
            sum(y not in (x, "unknown") for x, y in zip(expected, answer, strict=True))
            if control and answer
            else 0
        )
        traces[stage, order, arm] = {
            "score": score,
            "control_errors": errors,
            "calls": calls,
            "cost": row["cost"],
            "extra": row["extra"],
        }
    paired = {}
    arms = {}
    for arm in task.ARMS:
        arms[arm] = totals([r for (_, _, a), r in traces.items() if a == arm])
    for order in ("AB", "BA"):
        pairs = [[traces[i, order, a] for a in task.ARMS] for i in cases]
        paired[order] = {}
        complete = []
        for k, (left, right) in zip(cases, pairs, strict=True):
            if any(r["score"]["loss"] == "missing" for r in (left, right)):
                paired[order].setdefault("missing", []).append(k)
                continue
            complete.append((left, right))
            a, b = left["score"]["ok"], right["score"]["ok"]
            key = ("both" if b else "lost") if a else ("gain" if b else "neither")
            paired[order].setdefault(key, []).append(k)
        paired[order]["saved"] = [
            len(a["calls"]) + a["extra"] - len(b["calls"]) - b["extra"]
            for a, b in complete
        ]
    complete_arms = {
        arm: totals(
            [
                r
                for (i, o, a), r in traces.items()
                if a == arm and i not in paired[o].get("missing", [])
            ]
        )
        for arm in task.ARMS
    }
    return {
        "arms": arms,
        "paired": paired,
        "complete": complete_arms,
        "mismatch": mistakes,
    }


def read(folder=ROOT):
    return summarize(h.get(folder / FILE), folder)


if __name__ == "__main__":
    print(h.encode(read()))
