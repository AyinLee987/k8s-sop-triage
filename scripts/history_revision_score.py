"""R200. Compare independent blind regrades with the same reference reading."""

from collections import Counter
from pathlib import Path

from scripts import history_edits as t
from scripts import history_links as links
from scripts import history_projection as projection
from scripts import history_regrade as grader
from scripts import history_variants as variants

h, require = t.h, t.require
ROOT = Path(__file__).resolve().parents[1] / "docs"
TARGET = {(s, i) for s, (_, i) in links.REVEAL.items()}
ARMS = ("O", "A1", "B1", "C1", "D1", "A2", "B2", "C2", "D2", "E")


def assignment(folder=ROOT):
    labels, old = projection.load(folder)
    eligible = {s: sorted(i for slot, i in labels if slot == s) for s in sorted(old)}
    prior = h.get(folder / "HISTORY_SPECIFIC.json")
    cues = {}
    for k, (s, a, r) in t.prior.design().items():
        if a != "open" or r != 1:
            continue
        require(not prior[k]["issue"])
        cues[s] = [
            {"section": part, "index": i}
            for part, i, loc, *_ in prior[k]["alerts"]
            if loc is not None and (part == "body" or i in eligible[s])
        ]
    require(len(TARGET) == 7 and TARGET <= labels.keys())
    return labels, old, eligible, cues


def cost(rows):
    usage = Counter()
    for row in rows.values():
        require(type(row) is dict and row.keys() == {"issue", "usage", "marks"})
        why = row["issue"]
        require(
            why in ("", "exit", "events", "content")
            and (row["marks"] is None) == bool(why)
        )
        usage["valid" if not why else why] += 1
        u = row["usage"]
        if u is None:
            require(bool(why))
            usage["unknown"] += 1
            continue
        require(
            type(u) is list
            and len(u) == 3
            and all(type(x) is int and x >= 0 for x in u)
            and u[2] <= u[0]
        )
        usage.update(dict(zip(("input", "output", "cache"), u, strict=True)))
    return dict(usage)


def judge(case, x):
    if x is None:
        return None
    require(type(x) is dict and x.keys() == {"causes", "extra", "success", "strict"})
    require(
        type(x["extra"]) is int
        and x["extra"] >= 0
        and type(x["success"]) is type(x["strict"]) is bool
    )
    truth = grader._truth(case)
    require(type(x["causes"]) is list and len(x["causes"]) == len(truth))
    match = strict = x["extra"] == 0
    for pair, c in zip(x["causes"], truth, strict=True):
        require(type(pair) is list and len(pair) == 2)
        p, m = pair
        require(
            p in ("对", "没定", "错")
            and m in ("对", "如实未定", "没定", "错", "-")
            and (p == "对") == (m != "-")
        )
        match = (
            match
            and p == "对"
            and (m == "对" or (not c["decidable"] and m == "如实未定"))
        )
        strict = strict and p == m == "对"
    require(x["success"] == match and x["strict"] == strict)
    return x


def decode(rows, folder=ROOT):
    require(type(rows) is dict and rows.keys() == {"edit", "grade"})
    labels, old, eligible, cues = assignment(folder)
    costs = {stage: cost(group) for stage, group in rows.items()}
    actions = {k: x["marks"] if not x["issue"] else [] for k, x in rows["edit"].items()}
    routes = variants.plan(eligible, cues, actions)
    jobs = variants.design(routes)
    require(rows["grade"].keys() == jobs.keys())
    scores = {}
    for k, (s, m, r) in jobs.items():
        scores[s, tuple(m), r] = judge(old[s][0], rows["grade"][k]["marks"])
    return labels, old, routes, scores, costs


def compare(before, after, metric="success"):
    require(before.keys() == after.keys() and metric in ("success", "strict"))
    pairs = [s for s in before if before[s] is not None and after[s] is not None]
    a = {s for s in pairs if before[s][metric]}
    b = {s for s in pairs if after[s][metric]}
    return {
        "n": len(pairs),
        "base": len(a),
        "now": len(b),
        "gain": sorted(b - a),
        "loss": sorted(a - b),
        "missing": sorted(before.keys() - set(pairs)),
        "extra": sum(after[s]["extra"] for s in pairs),
    }


def changes(routes, labels, arm):
    moved = {(s, i) for s, row in routes.items() for i in row[arm]}
    require(moved <= labels.keys())
    return {
        "papers": len({s for s, _ in moved}),
        "moved": len(moved),
        "history": len(moved & TARGET),
        "true": sorted([s, i] for s, i in moved if labels[s, i][0] == "0"),
        "known_extra": sum(labels[k][0] == "1" for k in moved),
        "wait": sorted([s, i] for s, i in moved if labels[s, i][1] == "wait"),
        "unknown": sum(labels[k][0] == "?" for k in moved),
    }


def group(routes, scores, arm, r):
    return {s: scores[s, tuple(a[arm]), r] for s, a in routes.items()}


def summarize(rows, folder=ROOT):
    labels, old, routes, scores, costs = decode(rows, folder)
    original = {s: {"success": g[-1]} for s, g in old.items()}
    result = {
        "cost": costs,
        "edits": {a: changes(routes, labels, a) for a in ARMS},
        "reads": [],
    }
    for r in [1, 2]:
        groups = {a: group(routes, scores, a, r) for a in ARMS}
        result["reads"].append(
            {
                "drift": compare(original, groups["O"]),
                "vs_original": {a: compare(groups["O"], g) for a, g in groups.items()},
                "strict": {
                    a: compare(groups["O"], g, "strict") for a, g in groups.items()
                },
                "contrasts": {
                    a + str(i) + "-" + b + str(i): compare(
                        groups[b + str(i)], groups[a + str(i)]
                    )
                    for i in (1, 2)
                    for a, b in ("DA", "BA", "CB", "DC")
                },
            }
        )
    return result


def read(folder=ROOT):
    return summarize(h.get(folder / "HISTORY_REVISIONS.json"), folder)


if __name__ == "__main__":
    print(h.encode(read()))
