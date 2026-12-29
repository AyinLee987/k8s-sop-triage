"""R244. Grade explicit revisions separately from blind changes, invalid outputs and unknowns."""

from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from pathlib import Path

from scripts import symptom_disagreement as previous
from scripts import symptom_self_review as trial

h, need = trial.h, trial.need
DOC = trial.hm.prior.ROOT / "SYMPTOM_SELF_REVIEW.json"
DIGEST = "a266dd9e661f57b420b858f2bc82df5c5e449d21d5fd76c75f9e931c73487e5e"


def decision(ix, initial, arm, mark):
    if mark is None:
        return None
    need(type(mark) is dict and mark.keys() == {"move", "quotes", "shifted", "changes"})
    need(type(mark["shifted"]) is bool)
    current = trial.number.review.validate(
        ix, "C", {k: mark[k] for k in ("move", "quotes")}
    )
    expected = sorted(set(initial) ^ set(current)) if arm == "S" else []
    need(mark["changes"] == expected and all(type(i) is int for i in mark["changes"]))
    return current


def classify(ix, truth, initial, revised):
    """Labels omitted from truth are never assigned correctness."""
    valid = revised is not None
    wrong = [i for i in ix if i in truth and (i in initial) != truth[i]]
    changed = sorted(set(initial) ^ set(revised)) if valid else []
    need(set(changed) <= set(ix))
    fixed = [i for i in changed if i in wrong]
    lost = [i for i in changed if i in truth and i not in wrong]
    unknown = [i for i in changed if i not in truth]
    first = None
    if not valid:
        state = "invalid"
    elif not changed:
        state = "missed" if wrong else "no_change"
    else:
        first = changed[0]
        if first in unknown:
            state = "unresolved"
        elif wrong and first == wrong[0]:
            state = "hit"
        else:
            state = "wrong"
    return {
        "valid": valid,
        "errors": wrong,
        "fixed": fixed,
        "lost": lost,
        "unknown": unknown,
        "guarded": len(truth) - len(wrong) - len(lost) if valid else 0,
        "first": first,
        "status": state,
    }


def read(rows):
    slots, groups, plans, labels = previous.archive()
    initial = trial.actions()
    jobs = trial.design()
    need(
        rows.keys() == jobs.keys()
        and initial == {s: v["B1"] for s, v in plans.items() if slots[s]}
    )
    trial.hm.prior.cost(rows)
    results = {}
    for k, (s, a, rep) in jobs.items():
        mark = rows[k]["marks"]
        revised = decision(slots[s], initial[s], a, mark)
        known = {i: labels[s, i] for i in slots[s] if (s, i) in labels}
        results[s, a, rep] = classify(slots[s], known, initial[s], revised)
    need(len(results) == 132)
    return groups, results


def count(group, results, a, rep):
    pool = {
        s: v
        for (s, name, r), v in results.items()
        if s in group and a == name and r == rep
    }
    first = Counter(v["status"] for v in pool.values())
    targets = Counter(v["status"] for v in pool.values() if v["errors"])
    return {
        "n": len(pool),
        "first": dict(first),
        "first_on_errors": dict(targets),
        "counts": {
            tag: sum(len(v[tag]) for v in pool.values())
            for tag in ("errors", "fixed", "lost", "unknown")
        },
        "guarded": sum(v["guarded"] for v in pool.values()),
        "missed": sorted(
            [s, i] for s, v in pool.items() for i in v["errors"] if i not in v["fixed"]
        ),
        "regression": sorted([s, i] for s, v in pool.items() for i in v["lost"]),
        "invalid": sorted(s for s, v in pool.items() if not v["valid"]),
    }


def summarize(data):
    groups, results = read(data)
    groups["all"] = set().union(*groups.values())
    jobs = trial.design()

    def costs(arm):
        parts = {k: v for k, v in data.items() if jobs[k][1] == arm}
        return {
            **trial.hm.prior.cost(parts),
            "shifted": sum(
                1 for row in parts.values() if (row["marks"] or {}).get("shifted")
            ),
        }

    return {
        "cost": {a: costs(a) for a in "IS"},
        "scores": {
            p: {a + str(r): count(group, results, a, r) for a in "IS" for r in (1, 2)}
            for p, group in groups.items()
        },
    }


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return summarize(data)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    args = parser.parse_args()
    if args.root:
        need(trial.execute(args.root.resolve()) == h.get(DOC))
    print(h.encode(check()))
