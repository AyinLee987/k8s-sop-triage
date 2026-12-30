"""R279. Keep scope mistakes separate from missing, conflicting and absent claims."""

from __future__ import annotations

from collections import Counter

from scripts import impact_context as q
from scripts import impact_split_score as costs

h, need = q.h, q.need
DOC = costs.DOC.with_name("IMPACT_CONTEXT.json")
DIGEST = "28efc093b4d73a7b33968b017fb35f45a16709ed9a7b7ec461bae0bcc5a43bb3"
STATES = ("current", "outside", "neither", "conflict", "missing")


def groups():
    return {
        "FV08": [(k, 3) for k in q.FV08],
        "FL09": [(k, 2) for k in q.names() if k.startswith("P")],
        "advertising": [(k, 2) for k in q.FV08],
        "keep": [("FL08-r3", 2), ("FV02-r1", 2), ("H27", 2)],
        "move": [("FL08-r1", 2), ("H17", 3)],
        "unrated": [("H17", 2)],
    }


def state(pair):
    a, b = map(bool, pair)
    if a and b:
        return "conflict"
    if a or b:
        return "current" if a else "outside"
    return "neither"


def decisions(rows):
    jobs = q.design()
    need(rows.keys() == jobs.keys())
    slots = [v for group in groups().values() for v in group]
    expected = {k: sorted(i for s, i in slots if s == k) for k in q.names()}
    need(len(set(slots)) == len(slots) == 20)
    out = {}
    for j, (k, arm, r) in jobs.items():
        labels = rows[j]["marks"]
        need(bool(rows[j]["issue"]) == (labels is None))
        if labels is None:
            answers = dict.fromkeys(expected[k], "missing")
        else:
            parts = labels["evidence"]
            need([part[0] for part in parts] == expected[k])
            answers = {i: state([a, b]) for i, a, b in parts}
        for i, v in answers.items():
            out[arm, r, k, i] = v
    need(len(out) == len(slots) * len(q.ARMS) * 2)
    return out


def analyze(table, items, arm):
    trials = []
    fixed = {status: [] for status in STATES}
    paired = {}
    for k, i in items:
        x, y = [table[arm, rep, k, i] for rep in (1, 2)]
        paired[k] = [x, y]
        if x == y:
            fixed[x].append(k)
    need(len(paired) == len(items))
    for r in (0, 1):
        trials.append(dict(Counter(values[r] for values in paired.values())))
    return {"trials": trials, "both": fixed, "paired": paired}


def change(left, right):
    need(left["paired"].keys() == right["paired"].keys())
    # Reclassifying a stable false attribution as uncertainty is not a fix.
    revised = Counter()
    for k, old in left["paired"].items():
        new = right["paired"][k]
        if "missing" in old + new:
            revised["missing"] += 1
        elif old == new == ["current"] * 2:
            revised["still_current"] += 1
        elif old == ["current"] * 2 and new == ["outside"] * 2:
            revised["to_outside"] += 1
        elif old == ["current"] * 2:
            revised["unsettled"] += 1
        elif new == ["current"] * 2:
            revised["new_current"] += 1
        else:
            revised["other"] += 1
    return dict(revised)


def score(rows):
    table = decisions(rows)
    results = {
        g: {a: analyze(table, items, a) for a in q.ARMS}
        for g, items in groups().items()
    }
    changes = {
        name: {
            u + "-" + v: change(data[u], data[v])
            for u, v in (
                ("full", "stats"),
                ("writing", "both"),
                ("full", "writing"),
                ("stats", "both"),
                ("full", "both"),
            )
        }
        for name, data in results.items()
        if name in ("FV08", "FL09")
    }
    return {
        "groups": results,
        "changes": changes,
        "issues": dict(Counter(v["issue"] for v in rows.values())),
    }


def recover(root):
    rows = q.execute(root)
    return {
        "rows": rows,
        "score": score(rows),
        "usage": costs.costs(root / "context279a", rows),
    }


def check():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data["score"] == score(data["rows"]))
    return data
