"""R374. Only an explicit wrong dispatch, retraction and correct replacement count."""

from scripts import early_owner_review as review

h, need, t = review.h, review.need, review.t
DOC = t.DOC.with_name("EARLY_OWNER_REVIEW.json")
DIGEST = "f434cf9b69de426e7b336964783093eaec08964e29fb4a5bc65b21f1f0f4b783"
ARMS = ("same", "hold", "switch", "A", "B")


def simple(before, route, arm):
    need(arm in ARMS[:3])
    rows = []
    retract = []
    for j, row in enumerate(before, 1):
        obs = dict(row)
        if (
            route
            and arm != "same"
            and row["action"] == "dispatch"
            and row["service"] == route[0]
            and row["mechanism"] in ("app", "network")
            and row["mechanism"] != route[1]
        ):
            retract.append(j)
            if arm == "hold":
                obs.update(action="watch")
            else:
                obs.update(mechanism=route[1])
        rows.append(obs)
    return {"entries": rows, "retract": retract}


def dispatch(rows):
    return {v["service"]: v["mechanism"] for v in rows if v["action"] == "dispatch"}


def compare(before, latest, truth):
    old = dispatch(before)
    new = dispatch(latest["entries"])
    prior = {
        row["service"]: i
        for i, row in enumerate(before, 1)
        if row["action"] == "dispatch"
    }
    retracted = set(latest["retract"])
    changes = {prior[s] for s, m in old.items() if new.get(s) != m}
    correct = {s for s in new if new[s] == truth.get(s)}
    previous = {s for s in old if old[s] == truth.get(s)}
    wrong = set(new) - correct
    before_wrong = set(old) - previous
    fixed = correct & before_wrong
    explicit = {s for s in fixed if prior[s] in retracted}
    return {
        "exact": int(new == truth),
        "correct": sorted(correct),
        "misrouted": sorted(wrong),
        "wrong_target": sorted(set(new) - set(truth)),
        "new_wrong": sorted(s for s in wrong if old.get(s) != new[s]),
        "retracted": sorted(explicit),
        "changed_only": sorted(fixed - explicit),
        "withdrawn": sorted(before_wrong - set(new)),
        "filled": sorted(correct - set(old)),
        "lost": sorted(previous - correct),
        "wrong_after_right": sorted(previous & wrong),
        "cpu_lost": sorted(s for s in previous - correct if truth[s] == "cpu"),
        "failed_to_mark": sorted(changes - retracted),
        "false_mark": sorted(retracted - changes),
    }


def align(data):
    first = review.verified()
    lock = t.verified()
    need(
        data["first"] == review.DIGEST
        and data["reviews"].keys() == first["jobs"].keys()
    )
    initial = {}
    rows = {}
    cost = [0, 0, 0]
    for records, jobs in (
        (first["first"], lock["jobs"]),
        (data["reviews"], first["jobs"]),
    ):
        for key, res in records.items():
            scene, arm, i = jobs[key]
            if res["usage"]:
                cost = [x + y for x, y in zip(cost, res["usage"], strict=True)]
            obj = res["marks"]
            if res["issue"]:
                need(obj is None)
            if arm == "F":
                initial[scene, i] = None if obj is None else obj["entries"]
            else:
                if obj is not None:
                    pages = lock["meta"][scene]["usable"]
                    t.mark(
                        obj,
                        pages + (list(range(301, 310)) if arm == "B" else []),
                        initial[scene, i],
                    )
                rows[scene, i, arm] = obj
    return initial, rows, cost


def score(data):
    initial, rows, cost = align(data)
    references = t.archive.references()
    cases = []
    by_arm = {a: [] for a in ARMS}
    for (s, i), before in sorted(initial.items()):
        truth = references[s]["expected"]
        route = references[s]["afterwards"]
        comparisons = {}
        for a in ARMS:
            latest = rows.get((s, i, a))
            if a in ARMS[:3] and before is not None:
                latest = simple(before, route, a)
            row = (
                compare(before, latest, truth)
                if before is not None and latest
                else None
            )
            comparisons[a] = row
            by_arm[a].append(row)
        cases.append({"scene": s, "rep": i, "states": comparisons})
    fields = (
        "correct",
        "misrouted",
        "wrong_target",
        "new_wrong",
        "retracted",
        "changed_only",
        "withdrawn",
        "filled",
        "lost",
        "wrong_after_right",
        "cpu_lost",
        "failed_to_mark",
        "false_mark",
    )
    counts = {}
    stable = {}
    for a, items in by_arm.items():
        valid = [v for v in items if v is not None]
        counts[a] = {k: sum(len(v[k]) for v in valid) for k in fields}
        counts[a].update(n=len(valid), exact=sum(v["exact"] for v in valid))
        stable[a] = {}
        for s in t.CASES:
            x, y = [c["states"][a] for c in cases if c["scene"] == s]
            common = set(x["retracted"]) & set(y["retracted"]) if x and y else set()
            stable[a][s] = sorted(
                name
                for name in common
                if dispatch(initial[s, 1])[name] == dispatch(initial[s, 2])[name]
            )
    repeat = {
        a: sum(bool(names) for names in items.values()) for a, items in stable.items()
    }
    eligible = (
        repeat["B"] >= 2
        and repeat["B"] > max(repeat["A"], repeat["switch"])
        and all(x["n"] == len(t.CASES) * 2 for x in counts.values())
        and not counts["B"]["new_wrong"]
        and not counts["B"]["cpu_lost"]
    )
    paired = [v["states"] for v in cases if all(v["states"].values())]
    compare_n = {
        a: {
            "dispatches": sum(len(row[a]["correct"]) for row in paired),
            "exact": sum(row[a]["exact"] for row in paired),
            "misrouted": sum(len(row[a]["misrouted"]) for row in paired),
        }
        for a in ARMS
    }
    return {
        "counts": counts,
        "both": stable,
        "cases": cases,
        "usage": cost,
        "advance": eligible,
        "complete_pairs": len(paired),
        "on_complete_pairs": compare_n,
    }


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST)
    return score(data)


if __name__ == "__main__":
    s = verified()
    print(h.encode(s["counts"]))
    print(s["usage"], s["advance"])
