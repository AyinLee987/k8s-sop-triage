"""R217. Compare each externally submitted decision to the prefix then available."""

import argparse
from collections import Counter
from pathlib import Path

from scripts import history_revision_audit as audit
from scripts import readiness_handoff as t

h, require = t.h, t.require
DOC = t.source.PAPER.with_name("READINESS_TRACE.json")
LOCK = {
    "sign": "a5c9a2ff5cfc009070fdb163679b99cd1052edfe0565da163370ca3c64dba410",
    "shape": "88cdf03a250acfb66f38a0de4e4d95b6851659968f18bd623ac50c61a2125e3f",
    "model": "gpt-6.2-sol",
    "effort": "high",
}
STEPS = ("initial", "middle", "last")
FAIL = {"unsupported", "impossible", "wrong"}


def recover(folder):
    data = {}
    for i, name in enumerate(STEPS):
        stage = t.prepare(list(data.values()))
        require(
            stage.model == h.EXECUTOR == "gpt-6.2-sol" and (i or stage.seal() == LOCK)
        )
        data[name] = audit.check(
            folder / str(i),
            stage.model,
            stage.schema,
            stage.jobs,
            stage.prompts,
            stage.seal()["sign"],
            lambda _, v, first=i == 0: t.validate(v, first),
        )
    return data


def ranges(case, order):
    limits = {}
    for j, k in enumerate(t.KEYS[:2]):
        end = case["end"][j + 2]
        actual = end - case["opening"][j + 2]
        require(0 <= actual == case["increments"][j] <= end)
        limits[k] = (actual, actual) if "E" in order else (0, end)
    limits["business"] = (
        0,
        case["n"] - case["after"][2] if "R" in order else case["n"],
    )
    return limits


def assess(case, order, mark, *, initial=None):
    t.validate(mark, not order if initial is None else initial)
    grades = {}
    for key, (lo, hi) in ranges(case, order).items():
        n = mark[key]
        if n == -1:
            code = "open" if lo < hi else "omitted"
        elif lo == hi:
            code = "correct" if n == lo else "wrong"
        else:
            code = "unsupported" if lo <= n <= hi else "impossible"
        grades[key] = code
    return grades


def lineage(chain):
    """Never give a submitted step an order within its simultaneous fields."""
    errors = [{k for k, v in row.items() if v in FAIL} for row in chain]
    first = next((i for i, s in enumerate(errors, 1) if s), None)
    return {
        "first": first,
        "fields": sorted(errors[first - 1]) if first else [],
        "clean_end": not errors[-1],
        "answered": set(chain[-1].values()) == {"correct"},
        "fixed": sorted(k for k in set.union(*errors) if chain[-1][k] == "correct"),
    }


def score(data):
    cases = t.archive()
    require(
        set(data) == set(STEPS)
        and h.digest(cases)
        == "29a5534c155445d30b9cf12869fea7d76907027de90aa1b548f77f7a330bccdf"
    )
    history = []
    book = {}
    seals = []
    usage = Counter()
    for name in STEPS:
        stage = t.prepare(history)
        require(history or stage.seal() == LOCK)
        seals.append(stage.seal()["sign"])
        rows = data[name]
        book.update(t.unpack(stage, rows))
        history.append(rows)
        for item in rows.values():
            usage["attempts"] += 1
            usage["missing"] += bool(item["issue"])
            if item["usage"]:
                ti, to, cached = item["usage"]
                usage.update(input=ti, output=to, cached=cached)
    stages = {k: Counter() for k in ("", "E", "R", "ER", "RE")}
    checked = {}
    for (i, m, p), v in book.items():
        grades = assess(cases[i], p, v)
        checked[i, m, p] = grades
        stat = stages[p]
        stat.update(grades.values())
        stat["count"] += 1
        stat["alerts"] += all(grades[k] == "correct" for k in t.KEYS[:2])
        stat["client"] += grades["business"] == "correct"
        stat["hard"] += any(g in FAIL for g in grades.values())
        stat["missing_known"] += "omitted" in grades.values()
        stat["matches"] += set(grades.values()) <= {"open", "correct"}
        stat["healthy_timeout"] += (
            cases[i]["increments"][0] == 1 and grades["health"] == "correct"
        )
        stat["dial"] += grades["connect"] == "correct"
    totals = {k: Counter() for k in ("requested", "alternative")}
    choices = Counter()
    cross = []
    for i in cases:
        for m in t.MENUS:
            if (i, m, "") not in book:
                continue
            initial = book[i, m, ""]
            selected = m[initial["first"] - 1]
            choices[selected] += 1
            choices[m + "_" + selected] += 1
            for order in t.MENUS:
                if (i, m, order) not in book:
                    continue
                prefix = [order[:j] for j in range(3)]
                chain = [checked[i, m, p] for p in prefix]
                result = lineage(chain)
                role = "requested" if order.startswith(selected) else "alternative"
                stat = totals[role]
                stat["complete"] += 1
                stat["first_" + str(result["first"])] += 1
                stat["client_one"] += chain[1]["business"] == "correct"
                stat["events_one"] += all(chain[1][k] == "correct" for k in t.KEYS[:2])
                stat["final_ok"] += result["answered"]
                cross.append(
                    {
                        "window": i,
                        "menu": m,
                        "order": order,
                        "role": role,
                        "marks": chain,
                        **result,
                    }
                )
    return {
        "stages": stages,
        "choices": choices,
        "paths": totals,
        "usage": usage,
        "seals": seals,
        "traces": cross,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=Path)
    args = parser.parse_args()
    raw = h.get(DOC)
    require(
        h.digest(raw)
        == "0e79284b5bfef42171f13e4665d6be9c2500953ce527aff5e781b5de18a42223"
    )
    if args.runs:
        require(h.digest(recover(args.runs.resolve())) == h.digest(raw))
    print(h.encode(score(raw)))
