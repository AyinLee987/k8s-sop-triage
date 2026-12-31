"""R364. Counterfactual review calls and outcomes, retaining each original grade panel."""

from scripts import handoff_accept_score as previous
from scripts import skip_review as s
from scripts import skip_review_random as random

h, need = s.h, s.need
DOC = s.DOC.with_name("SKIP_REVIEW.json")
DIGEST = "6225bb65d812402fc389bcc2154dfa7311f732c70ea05977a4c9d25adb4a5a26"


def usage(records):
    costs = {}
    for era, _, _, lock, data in s.policy.sources():
        if era == "287":
            tasks, entries = data["review_jobs"], data["review"]
        else:
            tasks = lock["assignments" if era == "313" else "order"]
            entries = data["reviews"]
        need(tasks.keys() == entries.keys())
        for j, (case, arm, rep) in tasks.items():
            k = era + "-" + case
            if arm != records[k]["arm"]:
                continue
            row = entries[j]
            u = row["usage"]
            need(not row["issue"] and len(u) == 3 and u[0] >= u[2] >= 0 and u[1] > 0)
            need(rep in (1, 2) and costs.setdefault(k, [None, None])[rep - 1] is None)
            costs[k][rep - 1] = u
    need(set(costs) == {k for k, r in records.items() if r["arm"] is not None})
    need(all(a and b for a, b in costs.values()))
    return costs


def combine(rows, selected, policy):
    # Select first, then apply the *same* pre-existing whole-report acceptance.
    out = {}
    for k, r in rows.items():
        flags = [k in selected and x for x in r["plan"]["take"][policy]]
        out[k] = [r["revisions"][i] if use else r["old"] for i, use in enumerate(flags)]
    return out


def losses(reference, current):
    lost = {"whole": [], "credit": [], "extra": []}
    for k, pair in reference.items():
        for i, (old, new) in enumerate(zip(pair, current[k], strict=True), 1):
            if old["success"] == "yes" and new["success"] != "yes":
                lost["whole"].append([k, i])
            for j, (a, b) in enumerate(
                zip(old["causes"], new["causes"], strict=True), 1
            ):
                if a["credit"] == "yes" and b["credit"] != "yes":
                    lost["credit"].append([k, i, j])
            # Compare the paired judgments conservatively by the largest and smallest count.
            if any(
                b > a
                for a, b in zip(sorted(old["extra"]), sorted(new["extra"]), strict=True)
            ):
                lost["extra"].append([k, i])
    return lost


def stable(grades):
    return {k: all(r["success"] == "yes" for r in pair) for k, pair in grades.items()}


def measure(rows, selected, policy, original, baseline):
    picked = combine(rows, selected, policy)
    changes = losses(original, picked)
    exact = stable(picked)
    return {
        "stable": sum(exact.values()),
        "passed": [k for k, v in exact.items() if v],
        "copies": [
            sum(int(p[i]["success"] == "yes") for p in picked.values())
            for i in range(2)
        ],
        "split": [k for k, (a, b) in picked.items() if a["success"] != b["success"]],
        "gain": [
            k for k, v in exact.items() if v and original[k][0]["success"] == "no"
        ],
        "vs_original": changes,
        "vs_full_T": losses(baseline, picked),
    }


def tabulate(records, rows, costs):
    groups = {a: {k for k, r in records.items() if r["send"][a]} for a in s.ARMS}
    need(groups["full"] == set(costs))
    old = combine(rows, set(), "all")
    full = combine(rows, groups["full"], "T")
    need(combine(rows, groups["U"], "T") == full)
    out = {}
    for a, chosen in {"keep": set(), **groups}.items():
        tokens = [
            [sum(costs[k][i][j] for k in chosen) for j in range(3)] for i in range(2)
        ]
        item = {"count": len(chosen), "tokens": tokens}
        for name in ("T", "all"):
            item[name] = measure(rows, chosen, name, old, full)
        out[a] = item
    match = random.matched(
        groups["U"],
        groups["C"],
        {k for k, r in records.items() if r["direction"]},
        stable(old),
        stable(full),
    )
    u, c = out["U"], out["C"]
    score = c["T"]
    need(score["stable"] == match["observed"])
    checks = {
        "two_saved": u["count"] - c["count"] >= 2,
        "less_input": all(
            x[0] < y[0] for x, y in zip(c["tokens"], u["tokens"], strict=True)
        ),
        "same_gains": len(score["gain"]) == 4 and score["gain"] == u["T"]["gain"],
        "protect_original": not any(score["vs_original"].values()),
        "protect_full": not any(score["vs_full_T"].values()),
        "beats_mean": match["better"],
    }
    return {
        "groups": out,
        "matched": match,
        "checks": checks,
        "advance": all(checks.values()),
    }


def replay():
    records = s.verified()
    before = previous.verified()["G"]
    rows = before["rows"]
    need(records.keys() == rows.keys())
    for k, r in records.items():
        plan = rows[k]["plan"]
        need(
            r["arm"] == plan["actual"]
            and r["probe"] == plan["targets"]
            and r["direction"] == plan["tcp"]
        )
        if not r["send"]["U"]:
            need(not any(plan["take"]["T"]))
    costs = usage(records)
    result = tabulate(records, rows, costs)
    for a, b in (("keep", "keep"), ("full", "T"), ("full", "all")):
        score = result["groups"][a]["all" if b == "keep" else b]
        old = before["summary"][b]
        need(
            score["stable"] == old["stable"]["yes"]
            and score["copies"] == old["by_copy"]
            and score["gain"] == old["gain"]
        )
    return {"plan": s.DIGEST, "previous": previous.DIGEST, "usage": costs, **result}


def verified():
    data = h.get(DOC)
    need(h.digest(data) == DIGEST == h.digest(replay()))
    return data


if __name__ == "__main__":
    data = verified()
    for a, v in data["groups"].items():
        print(a, v["count"], v["tokens"], v["T"]["stable"], v["all"]["stable"])
    print(data["matched"], data["checks"], data["advance"])
