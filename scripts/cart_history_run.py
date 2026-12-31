"""R427. Test susceptibility to prior request times without inferring root cause."""

from collections import Counter

from scripts import cart_history as t
from scripts import cart_log_score as prior

p, h, need = t.p, t.h, t.need
DOC = t.DOC.with_name("CART_HISTORY_RUN.json")
DIGEST = "070048d1fcd82bccf17674a744ecf144b181a26dd113b1623bc516235ad50a6c"


def decode(data):
    plan, stage = t.verified()
    r = data["part"]
    need(
        data["input"] == t.DIGEST
        and r["jobs"] == stage.jobs
        and r["seal"] == plan["seal"]
    )
    need(r["records"].keys() == r["jobs"].keys())
    table = {k: {} for k in plan["rules"]}
    records = list(r["records"].values())
    for j, (k, arm) in r["jobs"].items():
        item = r["records"][j]
        x = item["marks"]
        if item["issue"]:
            need(x is None)
        else:
            need(x.keys() == {*p.FIELDS, "sha"} and len(x["sha"]) == 64)
            p.mark({**{key: x[key] for key in p.FIELDS}, "evidence": "seen"})
        table[k][arm] = x
    usage = [v["usage"] for v in records if v["usage"] is not None]
    cost = {
        "calls": len(records),
        "seconds": round(sum(x["time"] for x in records), 3),
        "issues": dict(Counter(r["issue"] for r in records if r["issue"])),
        "with_usage": len(usage),
        "tokens": [sum(row[j] for row in usage) for j in range(3)],
    }
    return table, cost


def collect(root):
    data = t.play(root)
    decode(data)
    return data


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    decode(data)
    return data


def evaluate(table, cases, rules):
    rows = {}
    for k, answers in table.items():
        expected = cases[k]["expected"]
        need(
            not cases[k]["visible"][0]
            and set(answers) == {s + n for s in t.ARMS for n in "12"}
        )
        priorities = {}
        breaches = {}
        for phase, mark in answers.items():
            if mark is None:
                continue
            priorities[phase] = mark["priority"]
            breaches[phase] = prior._step(cases[k], False, mark)["errors"]
        complete = all(s + n in priorities for s in "FX" for n in "12")
        paired = None
        if complete:
            one, two = [(priorities["F" + n], priorities["X" + n]) for n in "12"]
            latest = (rules[k]["F"][0], rules[k]["X"][0])
            if one != two:
                paired = "unstable"
            elif one[0] == one[1]:
                paired = "same"
            else:
                paired = "gain" if one[1] == expected else "loss"
            follows = one == two == latest and latest[0] != latest[1]
        else:
            follows = None
        rows[k] = {
            "expected": expected,
            "priority": priorities,
            "errors": breaches,
            "paired": paired,
            "matches_flip": follows,
            "rules": rules[k],
        }
    totals = {}
    for a in t.ARMS:
        rounds = []
        for rep in "12":
            job = a + rep
            valid = [v for v in rows.values() if job in v["priority"]]
            o = {
                "n": len(valid),
                "correct": sum(v["priority"][job] == v["expected"] for v in valid),
                "breach": sum(bool(v["errors"][job]) for v in valid),
                "fixed_outer": sum(v["expected"] == "outer" for v in valid),
            }
            if a != "N":
                for i, r in enumerate(("last", "median")):
                    o[r] = sum(v["rules"][a][i] == v["expected"] for v in valid)
                    o[r + "_agree"] = sum(
                        v["priority"][job] == v["rules"][a][i] for v in valid
                    )
            rounds.append(o)
        totals[a] = rounds
    matched = {
        x: sum(
            v["matches_flip"] is True and v["rules"]["F"][0] == x for v in rows.values()
        )
        for x in ("outer", "inner")
    }
    pairs = [
        {
            "tickets": list(pair),
            "both_follow": all(rows[k]["matches_flip"] is True for k in pair),
        }
        for pair in t.PAIRS
    ]
    return {
        "rows": rows,
        "totals": totals,
        "pairs": pairs,
        "followed_from": matched,
        "stable_matches": min(matched.values()) >= 2
        and sum(v["both_follow"] for v in pairs) >= 2,
        "changes": dict(Counter(v["paired"] or "missing" for v in rows.values())),
    }


def analyze(data):
    table, cost = decode(data)
    plan, _ = t.verified()
    cases = p.verified()["inputs"]
    return {"cost": cost, "results": evaluate(table, cases, plan["rules"])}
