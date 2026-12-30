"""R280. Require both correct actions on the very same claim and repetition."""

from __future__ import annotations

from collections import Counter

from scripts import impact_context_score as before
from scripts import impact_feedback as q

h, need = q.h, q.need
DOC = before.DOC.with_name("IMPACT_FEEDBACK.json")
DIGEST = "70bff4ede506e9401d0914f95e86576b3ad3c8d5372b4f3887209a8db9c6e227"
SITES = ("FV08", "FL09")


def decisions(rows):
    jobs = q.design()
    need(rows.keys() == jobs.keys())
    slots = [v for group in before.groups().values() for v in group]
    expected = {k: sorted(i for s, i in slots if s == k) for k in q.q.names()}
    out = {}
    for j, (slot, arm, rep) in jobs.items():
        k, mode = slot.rsplit("_", 1)
        answer = rows[j]["marks"]
        need(bool(rows[j]["issue"]) == (answer is None))
        if answer is None:
            answers = dict.fromkeys(expected[k], "missing")
        else:
            parts = answer["evidence"]
            need([x[0] for x in parts] == expected[k])
            answers = {i: before.state([a, b]) for i, a, b in parts}
        for i, v in answers.items():
            out[mode, arm, rep, k, i] = v
    # 20 original positions and 14 in the paired copy, including three ad items.
    need(len(out) == (20 + 14) * 2 * 2)
    return out


def assigned(table, items, arm, mode):
    data = {(a, r, k, i): v for (m, a, r, k, i), v in table.items() if m == mode}
    return before.analyze(data, items, arm)


def paired(old, added):
    need(old.keys() == added.keys())
    trials = []
    for i in (0, 1):
        passed = []
        both = Counter()
        for k in old:
            a, b = old[k][i], added[k][i]
            need(a in before.STATES and b in before.STATES)
            both[a + "/" + b] += 1
            if (a, b) == ("outside", "current"):
                passed.append(k)
        trials.append({"states": dict(both), "passed": sorted(passed)})
    return {
        "trials": trials,
        "both": sorted(set(trials[0]["passed"]) & set(trials[1]["passed"])),
    }


def score(rows):
    table = decisions(rows)
    groups = {}
    for site, items in before.groups().items():
        groups[site] = {}
        for arm in q.ARMS:
            variants = {"old": assigned(table, items, arm, "old")}
            if site in (*SITES, "advertising"):
                variants["added"] = assigned(table, items, arm, "added")
            if site in SITES:
                variants["pair"] = paired(
                    variants["old"]["paired"], variants["added"]["paired"]
                )
            groups[site][arm] = variants
    return {
        "groups": groups,
        "issues": dict(Counter(x["issue"] for x in rows.values())),
    }


def recover(root):
    rows = q.execute(root)
    return {
        "rows": rows,
        "score": score(rows),
        "usage": before.costs.costs(root / "feedback280a", rows),
    }


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and score(obj["rows"]) == obj["score"])
    return obj
