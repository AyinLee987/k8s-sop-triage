"""R323. Score paired handoffs and enumerate equal-sized second-read budgets."""

from collections import Counter
from fractions import Fraction
from itertools import combinations

from scripts import handoff_accept_score as first
from scripts import handoff_change_score as votes
from scripts import second_handoff as pick

h, need = pick.h, pick.need
DOC = first.DOC.with_name("SECOND_HANDOFF.json")
DIGEST = "3e43e74dc9a4a4c844a07b75cc0ea099bdc78c1779960a685a0388bd7d5f9101"


def joined(chosen):
    pick.history.holmes.verified()
    verified = votes.verdicts()
    records = {}
    for arm, group in chosen.items():
        ledger = {}
        for case, item in group.items():

            def compact(a, i, case=case):
                v = verified["311", case, a, i]
                need(v["success"] in ("yes", "no") and v["missing"] == 0)
                return {
                    key: v[key] for key in ("success", "strict", "causes", "extras")
                }

            old = compact("original", 1)
            rows = [compact(arm, r) for r in (1, 2)]
            for row in [old, *rows]:
                row["extra"] = row.pop("extras")
            plan = {
                "take": {p: [x["take"][p] for x in item["orders"]] for p in pick.NAMES},
                "tcp": None,
                "orders": item["orders"],
                "readable": item["readable"],
            }
            ledger[case] = {"plan": plan, "old": old, "revisions": rows}
        records[arm] = ledger
    return records


def cost(ledger, j, p):
    n = len(ledger)
    if p == "keep":
        return 0
    if p == "agree":
        return 2 * n
    if p in ("all", "P"):
        return n
    need(p in ("demand", "one"))
    field = "ask" if p == "demand" else "one"
    return n + sum(row["plan"]["orders"][j][field] for row in ledger.values())


def matched(rows, j):
    pool = [k for k, v in rows.items() if v["plan"]["orders"][j]["ask"]]
    chosen = [k for k, v in rows.items() if v["plan"]["orders"][j]["one"]]
    need(set(chosen) <= set(pool))
    fixed = 0
    deltas = {}
    for k, r in rows.items():
        old = r["old"]["success"] == "yes"
        proposed = r["revisions"][j]["success"] == "yes"
        plan = r["plan"]["take"]
        fixed += proposed if plan["P"][j] else old
        if k in pool:
            deltas[k] = int(proposed) - int(old) if plan["agree"][j] else 0

    def total(keys):
        return fixed + sum(deltas[k] for k in keys)

    hist = Counter(total(c) for c in combinations(pool, len(chosen)))
    expected = Fraction(sum(x * n for x, n in hist.items()), hist.total())
    result = total(chosen)
    return {
        "pool": len(pool),
        "picked": chosen,
        "combinations": hist.total(),
        "histogram": [list(x) for x in sorted(hist.items())],
        "mean": str(expected),
        "score": result,
        "higher": result > expected,
        "at_least": sum(n for x, n in hist.items() if x >= result),
    }


def diagnose(rows):
    out = {
        k: []
        for k in (
            "unreadable",
            "same",
            "same_both_fail",
            "agree_eligible",
            "eligible_both_fail",
            "failed_original",
            "repairable",
            "neither",
            "agree_override",
            "override_both_fail",
            "override_lost_original",
            "P_without_agreement",
            "lost_on_P_without_agreement",
        )
    }
    for k, r in rows.items():
        orders = r["plan"]["orders"]
        old = r["old"]["success"] == "yes"
        ys = [x["success"] == "yes" for x in r["revisions"]]
        same = orders[0]["same"]
        eq = orders[0]["take"]["agree"]
        need(eq == orders[1]["take"]["agree"] and same == orders[1]["same"])

        def add(name, yes, k=k):
            if yes:
                out[name].append(k)

        add("unreadable", not r["plan"]["readable"])
        add("same", same)
        add("same_both_fail", same and not any(ys))
        add("agree_eligible", eq)
        add("eligible_both_fail", eq and not any(ys))
        add("failed_original", not old)
        add("repairable", not old and any(ys))
        add("neither", not old and not any(ys))
        override = eq and any(v["ask"] for v in orders)
        add("agree_override", override)
        add("override_both_fail", override and not any(ys))
        add("override_lost_original", override and old and not all(ys))
        direct = [y for v, y in zip(orders, ys, strict=True) if v["pass"] and not eq]
        add("P_without_agreement", bool(direct))
        add("lost_on_P_without_agreement", direct and old and not all(direct))
    return out


def summary(rows):
    result = {}
    for policy in pick.NAMES:
        line = first.stats(rows, policy)
        for k in ("tcp_sites", "review_cost", "passed_available", "opportunities"):
            del line[k]
        line["calls"] = [cost(rows, j, policy) for j in (0, 1)]
        line["by_case"] = {}
        for name in pick.history.holmes.trial.CASES:
            part = {k: v for k, v in rows.items() if k.startswith(name + "-")}
            need(len(part) == 3)
            line["by_case"][name] = first.stats(part, policy)["stable"].get("yes", 0)
        result[policy] = line
    same = [matched(rows, j) for j in (0, 1)]
    need([x["score"] for x in same] == result["one"]["by_copy"])
    return {"results": result, "matching": same, "diagnosis": diagnose(rows)}


def replay():
    choices = pick.checked()
    ledger = joined(choices)
    return {
        "policy": pick.DIGEST,
        "source": pick.history.DIGEST,
        "grades": pick.history.holmes.DIGEST,
        "arms": {arm: {"rows": rows, **summary(rows)} for arm, rows in ledger.items()},
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST and data == replay())
    return data["arms"]


if __name__ == "__main__":
    for arm, v in verified().items():
        for name, x in v["results"].items():
            print(
                arm,
                name,
                x["calls"],
                x["by_copy"],
                x["stable"],
                x["gain"],
                x["regression"],
            )
