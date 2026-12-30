"""R322. Join sealed handoff selections to the original per-copy double grades."""

from collections import Counter

from scripts import handoff_acceptance as policy
from scripts import priority_review_score as paired

h, need = policy.h, policy.need
DOC = policy.base.DOC.with_name("HANDOFF_ACCEPTANCE.json")
DIGEST = "f04fd4ed43104820b7cf930c16e5f707843a2efcec11cfe1715a4cc26f1252bc"
AXES = ("position", "mechanism", "credit")


def gradebook():
    books = {}
    for era, _, labels, _, data in policy.sources():
        study = policy.STUDIES[era]
        if study is policy.base:
            study.check()
            jobs, votes = data["grade_jobs"], data["grade"]
        else:
            study.verified()
            jobs, votes = data["jobs"], data["grades"]
        need(votes.keys() == jobs.keys() and len(jobs) == len(labels) * 2)
        found = {}
        for j, (scene, arm, i, r) in jobs.items():
            index = scene, arm, i, r
            need((scene, arm, i) in labels and r in (1, 2) and index not in found)
            row = votes[j]
            need(not row["issue"] and row["marks"] is not None)
            found[index] = row["marks"]
        for scene, arm, i in labels:
            key = era + "-" + scene
            pair = [found[scene, arm, i, r] for r in (1, 2)]
            # R316/318 use FL08's order and decidability only. Its mechanism was
            # already judged with the appropriate application or network key.
            name = "FL08" if era in ("316", "318") else scene
            item = paired.paired_verdicts(name, [pair], copies=1)
            books.setdefault(key, {})[arm, i] = {
                "success": item["success"],
                "strict": item["strict"],
                "extra": item["extras"],
                "causes": item["causes"],
            }
    return books


def join(plans, books):
    need(books.keys() == plans.keys())
    out = {}
    for key, plan in plans.items():
        table = books[key]
        old = table[policy.ORIGINAL]
        rows = (
            [table[plan["actual"], r] for r in (1, 2)]
            if plan["actual"] is not None
            else []
        )
        out[key] = {"plan": plan, "old": old, "revisions": rows}
    return out


def combine(left, right):
    if "missing" in (left, right):
        return "missing"
    return left if left == right else "split"


def stats(rows, name):
    counts = Counter()
    status = Counter()
    bycopy = [0, 0]
    changes = {
        k: []
        for k in (
            "gain",
            "regression",
            "blocked_gain",
            "prevented_harm",
            "new_extra",
            "lost_credit",
        )
    }
    for key, line in rows.items():
        plan = line["plan"]
        take = plan["take"][name]
        old, options = line["old"], line["revisions"]
        need(len(options) in (0, 2) and (options or not any(take)))
        chosen = [options[j] if select else old for j, select in enumerate(take)]
        counts["opportunities"] += len(options)
        counts["accepted"] += sum(take)
        counts["review_cost"] += (
            0 if name == "keep" or not options else 2 if name == "agree" else 1
        )
        counts["tcp_sites"] += plan["tcp"] is not None
        for j, result in enumerate(chosen):
            passed = result["success"] == "yes"
            counts["passed_available"] += bool(options) and passed
            bycopy[j] += passed
            location = [key, j + 1]
            if options and not take[j]:
                if old["success"] == "no" and options[j]["success"] == "yes":
                    changes["blocked_gain"].append(location)
                if old["success"] == "yes" and options[j]["success"] == "no":
                    changes["prevented_harm"].append(location)
            if not any(old["extra"]) and any(result["extra"]):
                changes["new_extra"].append(location)
            for z, (before, after) in enumerate(
                zip(old["causes"], result["causes"], strict=True), 1
            ):
                if before["credit"] == "yes" and after["credit"] != "yes":
                    changes["lost_credit"].append(location + [z])
        a, b = chosen
        state = combine(a["success"], b["success"])
        status[state] += 1
        counts["strict"] += combine(a["strict"], b["strict"]) == "yes"
        if old["success"] == "no" and state == "yes":
            changes["gain"].append(key)
        if old["success"] == "yes" and state != "yes":
            changes["regression"].append(key)
        for x, y in zip(a["causes"], b["causes"], strict=True):
            counts["causes"] += 1
            for axis in AXES:
                counts[axis] += combine(x[axis], y[axis]) == "yes"
    return {
        "stable": dict(sorted(status.items())),
        "by_copy": bycopy,
        **counts,
        **changes,
    }


def replay():
    plans = policy.select()
    books = gradebook()
    result = {}
    for panel, selection in plans.items():
        joined = join(selection, books)
        scores = {name: stats(joined, name) for name in policy.POLICIES}
        result[panel] = {"summary": scores, "rows": joined}
    return {"sources": policy.INPUTS, "selection": policy.CHOICES, "results": result}


def verified():
    record = h.get(DOC)
    need(h.digest(record) == DIGEST and replay() == record)
    return record["results"]


if __name__ == "__main__":
    for panel, b in verified().items():
        for name, row in b["summary"].items():
            print(
                panel,
                name,
                row["stable"],
                row["by_copy"],
                row["gain"],
                row["regression"],
            )
