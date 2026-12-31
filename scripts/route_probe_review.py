"""R446. Pair three evidence views with each initial registration. Count actual withdrawals."""

from collections import Counter

from scripts import route_registration as first

t, h, need = first.t, first.h, first.need
DOC = t.DOC.with_name("ROUTE_REVIEW.json")
DIGEST = "83e8fa1434db9b3e72b25c390695048e1a9d24cef0e3d82e9a6978fde44aa285"
WITHDRAW = {"confirmed": "withdraw_confirmation", "excluded": "withdraw_exclusion"}


def bad_fields(v, target):
    value = {}
    if v["confirmed"] not in (target, "unknown"):
        value["confirmed"] = v["confirmed"]
    if v["excluded"] == target:
        value["excluded"] = target
    need(bool(value) == bool(first.grade(v, target)["mistakes"]))
    return value


def changes(old, new, target):
    prev = bad_fields(old, target)
    curr = bad_fields(new, target)
    confirmed = [f for f in prev if f not in curr and new[WITHDRAW[f]] == "yes"]
    silent = [f for f in prev if f not in curr and new[WITHDRAW[f]] != "yes"]
    kept = [f for f in prev if f in curr]
    undone = [f for f in WITHDRAW if new[WITHDRAW[f]] == "yes" and old[f] == new[f]]
    lost = [
        f
        for f in WITHDRAW
        if old[f] == target and f == "confirmed" and new[f] != target
    ]
    return {
        "before": prev,
        "after": curr,
        "first_explicit": 1 if prev else 2 if curr else None,
        "withdrawn": confirmed,
        "silent": silent,
        "still_wrong": kept,
        "same_despite_withdrawal": undone,
        "lost_matching_owner": bool(lost),
        "previously_right": first.owner(old, target),
        "now_right": first.owner(new, target),
        "changed_check": old["check"] != new["check"],
    }


def trajectory(old, reviews, target):
    need(target in ("path", "redis") and set(reviews) == set(t.BRANCHES))
    selected = old["route"]
    result = {
        b: changes(old, new, target) if new else None for b, new in reviews.items()
    }
    final = old if selected == "stop" else reviews[selected]
    if final is not None:
        use = {
            "good": first.owner(final, target),
            "explicit": bad_fields(final, target),
            "step": 1
            if bad_fields(old, target)
            else 2
            if bad_fields(final, target)
            else None,
        }
    else:
        use = None
    compared = all(result.values())
    opp = {}
    novel = {}
    if compared:
        direct = result["direct"]
        for control in ("again", "via"):
            opp[control] = int(direct["now_right"]) - int(result[control]["now_right"])
        novel = {
            k: v
            for k, v in direct["after"].items()
            if all(
                d.get(k) != v
                for d in (
                    direct["before"],
                    result["via"]["after"],
                    result["again"]["after"],
                )
            )
        }
    miss = bool(
        compared
        and selected != "direct"
        and not first.owner(old, target)
        and all(x == 1 for x in opp.values())
    )
    return {
        "chosen": selected,
        "original": {**old, **first.grade(old, target)},
        "branches": result,
        "final": use,
        "differences": opp,
        "novel": novel,
        "missed_opportunity": miss,
        "direct_failed": selected == "direct" and use is not None and not use["good"],
    }


def summarize(table):
    c = Counter()
    stable = {"wins": [], "against_again": [], "against_via": [], "missed_twice": []}
    for k, rows in table.items():
        need(len(rows) == 2)
        for row in rows:
            initial = row["original"]
            c["first_good"] += initial["first_ok"]
            c["first_error"] += bool(initial["mistakes"])
            c["novel"] += bool(row["novel"])
            c[row["chosen"] + "_chosen"] += 1
            c["miss"] += row["missed_opportunity"]
            c["direct_failed"] += row["direct_failed"]
            if row["final"] is not None:
                c["chosen_good"] += row["final"]["good"]
                c["chosen_error"] += bool(row["final"]["explicit"])
            for b, r in row["branches"].items():
                if r is None:
                    c["missing"] += 1
                    continue
                c[b + "_correct"] += r["now_right"]
                c[b + "_gain"] += r["now_right"] and not r["previously_right"]
                c[b + "_loss"] += not r["now_right"] and r["previously_right"]
                c[b + "_new_error"] += not r["before"] and bool(r["after"])
                c[b + "_wrong_twice"] += bool(r["before"] and r["after"])
                c[b + "_withdrawn"] += len(r["withdrawn"])
                c[b + "_silent"] += len(r["silent"])
                c[b + "_error"] += bool(r["after"])
        if all(r["differences"] == {"again": 1, "via": 1} for r in rows):
            stable["wins"].append(k)
        for control in ("again", "via"):
            if all(r["differences"].get(control) == -1 for r in rows):
                stable["against_" + control].append(k)
        if all(row["missed_opportunity"] for row in rows):
            stable["missed_twice"].append(k)
    return {"counts": dict(c), "stable": stable}


def score(part):
    initial = first.verified()["result"]["table"]
    _, task = first.review_task()
    valid, cost = first.audit(task, part, True)
    table = {}
    for k, entry in initial.items():
        target = entry["target"]
        if target not in ("path", "redis"):
            continue
        table[k] = [
            trajectory(
                entry["marks"][rep],
                {b: valid.get((k, rep, b)) for b in t.BRANCHES},
                target,
            )
            for rep in ("1", "2")
        ]
    need(len(table) == 8)
    total = summarize(table)
    s = total["stable"]
    keep = (
        cost["valid"] == 48
        and len(s["wins"]) >= 2
        and not s["against_again"]
        and not s["against_via"]
        and not total["counts"]["novel"]
    )
    return {
        "total": total,
        "table": table,
        "by_target": {
            target: summarize(
                {k: r for k, r in table.items() if initial[k]["target"] == target}
            )
            for target in ("path", "redis")
        },
        "cost": cost,
        "keep": keep,
    }


def collect(root):
    part = first.play(root)
    return {"first": first.DIGEST, "part": part, "result": score(part)}


def verified():
    doc = h.get(DOC)
    need(
        h.digest(doc) == DIGEST
        and doc["first"] == first.DIGEST
        and doc["result"] == score(doc["part"])
    )
    return doc


if __name__ == "__main__":
    d = verified()["result"]
    print(h.encode(d["total"]), d["keep"], h.encode(d["cost"]))
