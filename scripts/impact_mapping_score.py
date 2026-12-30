"""R276. Separate the direct paired actions from coverage of extracted causes."""

from collections import Counter

from scripts import impact_mapping as q
from scripts import impact_split_score as prev

h, need = q.h, q.need
DOC = prev.DOC.with_name("IMPACT_MAPPING.json")
DIGEST = "30ea9191c611c271fcd946ae6e481f6352ac919b0f6381529bda71c566a025e7"


def matched_locations(rows, pay, arm):
    decisions = {
        (j, m, place, r): q.prev.decision(rows[k])
        for k, (j, m, a, place, r) in q.design("place").items()
        if a == arm
    }
    entries = []
    for reps in ((1,), (2,), (1, 2)):
        valid = {
            j
            for j in pay
            if all(
                decisions[j, m, p, r] != "missing"
                for m in q.CASES
                for p in q.WHERE
                for r in reps
            )
        }
        old, new = [
            {
                j
                for j in valid
                if all(
                    prev.paired(decisions[j, "slow", p, r], decisions[j, "both", p, r])
                    == "switch"
                    for r in reps
                )
            }
            for p in q.WHERE
        ]
        entries.append(
            {
                "reps": list(reps),
                "n": len(valid),
                "data": len(old),
                "task": len(new),
                "gain": sorted(new - old),
                "loss": sorted(old - new),
            }
        )
    return entries


def location(rows, pay):
    out = {}
    jobs = q.design("place")
    need(rows.keys() == jobs.keys())
    for a in q.prev.ARMS:
        variants = {}
        for p in q.WHERE:
            entries = []
            for rep in (1, 2):
                decisions = {
                    (j, m): q.prev.decision(rows[k])
                    for k, (j, m, arm, place, r) in jobs.items()
                    if (a, p, rep) == (arm, place, r)
                }
                entries.append(prev.groups(decisions, pay))
            variants[p] = {
                "trials": entries,
                "both": sorted(set(entries[0]["passed"]) & set(entries[1]["passed"])),
            }
        out[a] = variants
    return out


def mapped(rows, names):
    need(rows.keys() == q.design("extract").keys())
    need(all((row["marks"] is None) == bool(row["issue"]) for row in rows.values()))
    actions = {tuple(job): rows[k]["marks"] for k, job in q.design("extract").items()}
    trials = []
    for rep in (1, 2):
        subset = {j: actions[j, rep] for j in names}
        claims = Counter()
        for item in subset.values():
            if item:
                claims["/".join(item[e][0] for e in q.EFFECTS)] += 1
            else:
                claims["missing"] += 1
        decisions = {m: {j: q.route(t, m) for j, t in subset.items()} for m in q.CASES}
        trials.append(
            {
                "claims": dict(claims),
                "slow": dict(Counter(decisions["slow"].values())),
                "both": dict(Counter(decisions["both"].values())),
                "switched": sorted(
                    j
                    for j in names
                    if (decisions["slow"][j], decisions["both"][j]) == ("move", "keep")
                ),
                "held": sorted(j for j in names if decisions["slow"][j] == "keep"),
            }
        )
    return {
        "trials": trials,
        **{
            key: sorted(set(trials[0][key]) & set(trials[1][key]))
            for key in ("switched", "held")
        },
    }


def score(panels):
    keys = q.prev.labels()
    cpu = [k for k, v in keys.items() if v.startswith("FL04")]
    pay = [k for k in keys if k not in cpu]
    need(len(cpu) == 24 and len(pay) == 8)
    return {
        "direct": location(panels["place"], pay),
        "complete": {
            a: matched_locations(panels["place"], pay, a) for a in q.prev.ARMS
        },
        "mapped": {
            k: mapped(panels["extract"], names)
            for k, names in (("cpu", cpu), ("payment", pay))
        },
        "issues": {
            k: dict(Counter(x["issue"] for x in rows.values()))
            for k, rows in panels.items()
        },
    }


def recover(root):
    panels = q.execute(root)
    usage = {
        k: prev.costs(root / "mapping276a" / k, rows) for k, rows in panels.items()
    }
    return {"panels": panels, "score": score(panels), "usage": usage}


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and score(obj["panels"]) == obj["score"])
    return obj
