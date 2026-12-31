"""R380. Separate a correct replacement from a mere disagreement at handoff."""

from collections import Counter
from fractions import Fraction
from statistics import median

from scripts import dispatch_mask as study
from scripts import queue_score as queue

h, need = study.h, study.need
DOC = study.DOC.with_name("DISPATCH_MASK_RESULT.json")
DIGEST = "8d4f75e5050c7afd8164e98e33037e77ebd65066cb76a49f1da6f1531d0b02f0"
SERIES = "QTM"


def cases():
    rows = study.verified()["dispatches"]
    names, observed = study.packets()
    source = h.get(queue.DOC)
    need(h.digest(source) == queue.DIGEST)
    truth = {**source["truth"], **study.rpc.references.verified()["new_labels"]}
    controls = {}
    for key, row in rows.items():
        obs = observed[key]["observed"]
        goal = truth[row["case"]]["service"]
        need(goal in names)
        if row["series"] == "Q":
            best = queue.s.policy._baro(obs["metrics"])[0]
            leader = best if best in names else None
            operation = leader
        else:
            first = obs["追踪"][0]
            leader = first[0] if first[0] in names else None
            operation = (
                study.lock.r.data.mapping(first[1], names)
                if row["series"] == "T"
                else leader
            )
        controls[key] = {**row, "target": goal, "lead": leader, "interface": operation}
    return controls


def read(packet, plan, rep):
    task = plan["tasks"][rep - 1]
    need(packet["plan"] == study.DIGEST and packet["rep"] == rep)
    records = packet["records"]
    need(records.keys() == task["jobs"].keys())
    names = study.lock.r.data.keys()
    pair = {k: {} for k in plan["dispatches"]}
    for slot, (k, arm) in task["jobs"].items():
        r = records[slot]
        need((r["marks"] is None) == bool(r["issue"]))
        need(arm not in pair[k] and r["time"] >= 0)
        pair[k][arm] = (
            None if r["issue"] else study.decode(names, r["marks"])["service"]
        )
    need(all(set(v) == {"A", "B"} for v in pair.values()))
    use = [v["usage"] for v in records.values() if v["usage"] is not None]
    need(
        all(
            len(u) == 3 and all(type(v) is int and v >= 0 for v in u) and u[2] <= u[0]
            for u in use
        )
    )
    costs = {
        "jobs": len(records),
        "tokens": [sum(u[i] for u in use) for i in range(3)],
        "costed": len(use),
        "issues": dict(Counter(v["issue"] for v in records.values() if v["issue"])),
        "median_seconds": median(v["time"] for v in records.values()),
    }
    return pair, costs


def tag(old, target, new):
    if new is None:
        return "missing"
    if new == study.UNSURE:
        return "unknown"
    if new == old:
        return "agree"
    if target == old:
        return "harm"
    return "fix" if target == new else "changed_wrong"


def tally(rows, answers):
    def unique(ids):
        return sorted({rows[k]["case"] for k in ids})

    bad = sorted(k for k, r in rows.items() if r["target"] != r["service"])
    tags = {k: tag(v["service"], v["target"], answers[k]) for k, v in rows.items()}
    groups = {
        v: sorted(k for k in rows if tags[k] == v)
        for v in ("missing", "unknown", "agree", "harm", "fix", "changed_wrong")
    }
    alerted = sorted(groups["harm"] + groups["fix"] + groups["changed_wrong"])
    flagged = sorted(set(bad) & set(alerted))
    missed = sorted(set(bad) - set(alerted))
    tickets = {k: unique(groups[k]) for k in ("fix", "harm")}
    tickets.update(all=unique(rows), bad=unique(bad), flagged=unique(flagged))
    tickets["net"] = len(tickets["fix"]) - len(tickets["harm"])
    random = Fraction()
    for name in SERIES:
        layer = {k for k, v in rows.items() if v["series"] == name}
        if layer:
            random += Fraction(
                len(set(alerted) & layer) * len(set(bad) & layer), len(layer)
            )
    return {
        "n": len(rows),
        "bad": bad,
        **groups,
        "alerts": alerted,
        "flagged": flagged,
        "missed": missed,
        "tickets": tickets,
        "fixed_services": sorted({rows[k]["target"] for k in groups["fix"]}),
        "random_flagged": [random.numerator, random.denominator],
        "after": len(rows) - len(bad) + len(groups["fix"]) - len(groups["harm"]),
    }


def measure(rows, pair):
    def pick(field):
        return {k: row[field] for k, row in rows.items()}

    candidates = {
        "keep": pick("service"),
        "lead": pick("lead"),
        "interface": pick("interface"),
        **{a: {k: pair[k][a] for k in rows} for a in ("A", "B")},
    }

    def assess(group):
        return {k: tally(group, v) for k, v in candidates.items()}

    complete = {k: r for k, r in rows.items() if None not in pair[k].values()}
    diff = sorted(k for k in complete if pair[k]["A"] != pair[k]["B"])
    opposite = {}
    for arm in "AB":
        opposite[arm] = {
            event: sorted(k for k in diff if pair[k][arm] == rows[k][field])
            for event, field in (("old", "service"), ("right", "target"))
        }
    return {
        "all": assess(rows),
        "complete_pairs": assess(complete),
        "unpaired": sorted(rows.keys() - complete.keys()),
        "by_series": {
            s: assess({k: r for k, r in rows.items() if r["series"] == s})
            for s in SERIES
        },
        "different": diff,
        "paired": opposite,
    }


def repeat(stats):
    return len(stats["all"]["B"]["fixed_services"]) >= 2


def permit(stats, complete):
    base = stats["all"]
    blind = base["B"]
    return (
        complete
        and repeat(stats)
        and not blind["harm"]
        and all(
            blind["tickets"]["net"] > v["tickets"]["net"]
            for k, v in base.items()
            if k != "B"
        )
    )


def stable(pair, other):
    need(pair.keys() == other.keys())
    return {
        k: {
            arm: None
            if None in (v, other[k][arm])
            else (v if v == other[k][arm] else study.UNSURE)
            for arm, v in d.items()
        }
        for k, d in pair.items()
    }


def score(parts):
    need(len(parts) in (1, 2))
    plan = study.verified()
    rows = cases()
    jobs = [read(p, plan, i) for i, p in enumerate(parts, 1)]
    scores = [measure(rows, pair) for pair, _ in jobs]
    again = repeat(scores[0])
    result = {
        "rows": rows,
        "answers": [p for p, _ in jobs],
        "usage": [u for _, u in jobs],
        "passes": scores,
        "repeat": again,
        "advance": False,
    }
    if len(parts) == 2:
        need(again)
        match = stable(jobs[0][0], jobs[1][0])
        result["stable"] = measure(rows, match)
        result["advance"] = permit(
            result["stable"], all(not u["issues"] for _, u in jobs)
        )
    return result


def collect(parts):
    result = score(parts)
    need(result["repeat"] == (len(parts) == 2))
    return {"packets": parts, "result": result}


def verified():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj == collect(obj["packets"]))
    return obj["result"]


if __name__ == "__main__":
    out = verified()
    for info in out["passes"]:
        for key, item in info["all"].items():
            print(
                key,
                len(item["flagged"]),
                len(item["fix"]),
                len(item["harm"]),
                len(item["unknown"]),
            )
    print("repeat", out["repeat"], "advance", out["advance"])
