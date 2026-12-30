"""R325. Compare service inventory with version evidence on original CPU fault items."""

from collections import Counter
from fractions import Fraction
from statistics import median

from scripts import quota_roster as ro
from scripts import quota_signal_score as old

h, require = ro.h, ro.require
DOC = ro.DOC.with_name("QUOTA_ROSTER_SCORE.json")
DIGEST = "2741211949b448019399f2ecf1458383d754e59099eefa8938624bff8186db91"


def result(selected, x):
    if not selected:
        return "none"
    if x["service"] is None:
        return "no_cpu"
    if selected != x["service"]:
        return "wrong"
    return "hit" if x["issue"] == "correct" else "missed_item"


def budget(panel, truth, mode, n):
    leaders = {k: row["choices"][mode] for k, row in panel.items()}
    scores = {k: Fraction(p["high"]) for k, p in leaders.items() if p["selected"]}
    require(1 <= n <= len(scores))
    cut = sorted(scores.values(), reverse=True)[n - 1]
    above = sorted(k for k, s in scores.items() if s > cut)
    tie = sorted(k for k, s in scores.items() if s == cut)
    weight = Fraction(n - len(above), len(tie))
    states = Counter()
    for k in above + tie:
        state = result(leaders[k]["selected"], truth[k])
        states[state] += 1 if k in above else weight
    require(sum(states.values()) == n)
    return {
        "cut": str(cut),
        "above": above,
        "tie": tie,
        "weight": str(weight),
        "correct": str(states["hit"] + states["missed_item"]),
        "new": str(states["missed_item"]),
        "no_cpu": str(states["no_cpu"]),
        "wrong": str(states["wrong"]),
    }


def summary(panel, truth, m):
    counts = Counter()
    draws = Counter()
    totals = {}
    left = []
    found = []
    picked = {}
    for k, item in panel.items():
        facts = truth[k]
        choice = (
            item["reference"] if m == "reference" else item["choices"][m]["selected"]
        )
        status = result(choice, facts)
        picked[k] = status
        counts[status] += 1
        if choice:
            left.append(item["left"])
            if status == "missed_item":
                found.append(k)
        pool = item["choices"]["ratio"]["pool"]
        if facts["service"] in pool:
            draws["n"] += 1
            draws["sum"] += Fraction(1, len(pool))
        unit = totals.setdefault(k[:4], Counter())
        unit[status] += 1
    hits = counts["hit"] + counts["missed_item"]
    return {
        "issued": len(left),
        "spare": [min(left), median(left), max(left)] if left else [],
        "counts": dict(sorted(counts.items())),
        "correct": hits,
        "hit_tasks": sum(c["hit"] + c["missed_item"] > 0 for c in totals.values()),
        "missed_items": sorted(found),
        "items_visible": draws["n"],
        "pool_random": str(draws["sum"]),
        "by_case": {k: dict(sorted(v.items())) for k, v in sorted(totals.items())},
        "status": picked,
    }


def replay():
    plans = ro.verified()
    truth = old.verified()["truth"]
    require(plans["first"].keys() == truth.keys())
    groups = {}
    for phase, rows in plans.items():
        options = ro.POLICIES + (("reference",) if phase != "first" else ())
        groups[phase] = {m: summary(rows, truth, m) for m in options}
    return {
        "sources": [ro.DIGEST, old.DIGEST],
        "tables": groups,
        "budget": {m: budget(plans["first"], truth, m, 14) for m in ("ratio", "count")},
    }


def verified():
    output = h.get(DOC)
    require(h.digest(output) == DIGEST and output == replay())
    return output


if __name__ == "__main__":
    out = verified()
    for panel, x in out["tables"].items():
        print(panel, {m: r["correct"] for m, r in x.items()})
    print("fixed volume", {m: r["correct"] for m, r in out["budget"].items()})
