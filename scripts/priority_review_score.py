"""R311. Preserve every verdict, abstain on missing evidence, and compare aligned cases."""

from __future__ import annotations

import re
from collections import Counter

from scripts import history_revision_score as grade_check
from scripts import priority_review as trial
from triage.redecision import require

h = trial.h
DOC = trial.routing.DOC.with_name("PRIORITY_REVIEW.json")
DIGEST = "d4ea2f025ff63ec7d48c263905a3025a135f2e7ef8ad35ad8164c4e462fa4914"
ARMS = ("O", *trial.ARMS)
METRICS = ("success", "strict")


def roster():
    return [f"{case}-r{i}" for case in trial.CASES for i in (1, 2, 3)]


def keys(arm):
    require(arm in ARMS)
    return (1,) if arm == "O" else (1, 2)


def verdict(values):
    require(values and all(v is None or type(v) is bool for v in values))
    if None in values:
        return "missing"
    if len(set(values)) > 1:
        return "split"
    return "yes" if values[0] else "no"


def aggregate(name, arm, reads):
    return paired_verdicts(name, reads, copies=len(keys(arm)))


def paired_verdicts(name, reads, *, copies):
    require(
        copies in (1, 2)
        and len(reads) == copies
        and all(len(pair) == 2 for pair in reads)
    )
    values = [grade_check.judge(name[:4], grade) for pair in reads for grade in pair]
    result = {m: verdict([g[m] if g else None for g in values]) for m in METRICS}
    result["missing"] = values.count(None)
    result["extras"] = [g["extra"] if g else None for g in values]
    result["judge_disagreements"] = sum(
        a is not None and b is not None and a["success"] != b["success"]
        for a, b in reads
    )
    result["reports"] = [
        verdict([r["success"] if r else None for r in pair]) for pair in reads
    ]
    result["causes"] = []
    for i, target in enumerate(trial.judge._truth(name[:4])):
        pairs = [g["causes"][i] if g else None for g in values]
        result["causes"].append(
            {
                "position": verdict([p[0] == "对" if p else None for p in pairs]),
                "mechanism": verdict([p[1] == "对" if p else None for p in pairs]),
                "credit": verdict(
                    [
                        (
                            p[0] == "对"
                            and (
                                p[1] == "对"
                                or (not target["decidable"] and p[1] == "如实未定")
                            )
                        )
                        if p
                        else None
                        for p in pairs
                    ]
                ),
            }
        )
    return result


def transitions(group, before, after):
    pairs = {s: (v[before], v[after]) for s, v in group.items()}
    changes = Counter(a["success"] + "_" + b["success"] for a, b in pairs.values())
    gain = sorted(
        s
        for s, (a, b) in pairs.items()
        if a["success"] == "no" and b["success"] == "yes"
    )
    loss = sorted(
        s
        for s, (a, b) in pairs.items()
        if a["success"] == "yes" and b["success"] == "no"
    )
    lost = []
    uncertain = []
    gained = []
    for s, (a, b) in sorted(pairs.items()):
        for i, (x, y) in enumerate(zip(a["causes"], b["causes"], strict=True), 1):
            if x["credit"] == "yes" and y["credit"] == "no":
                lost.append([s, i])
            elif x["credit"] == "yes" and y["credit"] != "yes":
                uncertain.append([s, i])
            elif x["credit"] == "no" and y["credit"] == "yes":
                gained.append([s, i])
    return {
        "table": dict(sorted(changes.items())),
        "gain": gain,
        "loss": loss,
        "questions": sorted({s.split("-")[0] for s in gain}),
        "no_longer_stable": sorted(
            s
            for s, (a, b) in pairs.items()
            if a["success"] == "yes" and b["success"] != "yes"
        ),
        "lost_causes": lost,
        "uncertain_causes": uncertain,
        "added_causes": gained,
        "strict_losses": {
            axis: [
                [s, i]
                for s, (a, b) in sorted(pairs.items())
                for i, (x, y) in enumerate(
                    zip(a["causes"], b["causes"], strict=True), 1
                )
                if x[axis] == "yes" and y[axis] == "no"
            ]
            for axis in ("position", "mechanism")
        },
    }


def summary(cases):
    counts = {}
    for arm in ARMS:
        rows = [x[arm] for x in cases.values()]
        counts[arm] = {
            "v4": dict(sorted(Counter(r["success"] for r in rows).items())),
            "strict": dict(sorted(Counter(r["strict"] for r in rows).items())),
            "missing_grades": sum(r["missing"] for r in rows),
            "judge_disagreements": sum(r["judge_disagreements"] for r in rows),
            "disagreeing_copies": sum(set(r["reports"]) == {"yes", "no"} for r in rows),
            "per_copy": [
                dict(sorted(Counter(r["reports"][j - 1] for r in rows).items()))
                for j in keys(arm)
            ],
            "target_total": sum(len(r["causes"]) for r in rows),
            **{
                k: sum(c[k] == "yes" for r in rows for c in r["causes"])
                for k in ("position", "mechanism", "credit")
            },
        }
    return {
        "n": len(cases),
        "counts": counts,
        **{a + b: transitions(cases, a, b) for a, b in ("OA", "OB", "AB")},
    }


def costs(rows):
    used = [v["usage"] for v in rows.values() if v["usage"] is not None]
    return {
        "calls": len(rows),
        "issues": dict(
            sorted(Counter(r["issue"] for r in rows.values() if r["issue"]).items())
        ),
        "recorded": len(used),
        "tokens": [sum(r[i] for r in used) for i in range(3)],
    }


def citation(rows):
    good = [r["marks"] for r in rows.values() if not r["issue"]]
    return {
        "usable": len(good),
        "valid_format": sum(r["status"] == "complete" for r in good),
        "quoted": sum(r["quote"] is True for r in good),
        "no_quote": sum(r["quote"] is None for r in good),
        "bad_refs": sum(r["refs"] is None for r in good),
        "cited": sum(bool(r["refs"]) for r in good),
        "reasons": sum(r["reason"] for r in good),
        "cost": costs(rows),
    }


def citations(item, arm, raw):
    keys = item["查询记录"]["记录"] if arm == "B" else {}
    refs = raw["references"]
    quote = raw["quote"]
    start = item["原稿"].find(quote) if quote.strip() else -1
    return {
        "cited": len(refs),
        "found": sum(k in keys for k in refs),
        "duplicates": len(refs) - len(set(refs)),
        "quote_span": [start, start + len(quote)] if start >= 0 else None,
        "quote_repeated": start >= 0 and item["原稿"].count(quote) > 1,
        "code_in_answer": bool(
            re.search(r"(?<![A-Za-z0-9])L\d{3}(?![A-Za-z0-9])", raw["report"])
        ),
        "table_word_in_answer": bool(
            re.search(r"查询记录|附表|查询台账|记录编号|原稿|复核过程", raw["report"])
        ),
    }


def references(root, stage, records):
    folder = root / "priority311" / "reviews"
    reviewed = trial.engine.execute(stage, folder)
    require(trial.engine.project(reviewed) == records)
    content = trial.audit.readback(stage, folder, reviewed)
    items = trial.inputs()
    return {
        k: citations(items[s], arm, content[s, arm, rep])
        for k, (s, arm, rep) in stage.jobs.items()
        if (s, arm, rep) in content
    }


def checks(review, refs):
    require(refs.keys() == {k for k, r in review.items() if not r["issue"]})
    for k, z in refs.items():
        require(0 <= z["found"] <= z["cited"] and 0 <= z["duplicates"] <= z["cited"])
        marks = review[k]["marks"]
        require((z["quote_span"] is not None) == (marks["quote"] is True))
        if marks["refs"] is not None:
            require(
                len(marks["refs"]) == z["found"] == z["cited"] and not z["duplicates"]
            )
        else:
            require(z["duplicates"] or z["found"] < z["cited"])
    return {
        s: sum(z[s] for z in refs.values())
        for s in (
            "cited",
            "found",
            "duplicates",
            "quote_repeated",
            "code_in_answer",
            "table_word_in_answer",
        )
    }


def score(data):
    flags = sorted(trial.routing.verified()["repeated"]["selected"])
    ids = roster()
    require(
        data["flags"] == flags
        and data["review_digest"] == trial.REVIEW
        and data["rule"] == trial.GRADE_RULE
    )
    reviews = data["reviews"]
    grades = data["grades"]
    require(len(reviews) == 60 and reviews.keys() == data["assignments"].keys())
    require(grades.keys() == data["judge_jobs"].keys())
    expected = {(s, a, i) for s in ids for a in trial.ARMS for i in keys(a)}
    require({tuple(v) for v in data["assignments"].values()} == expected)
    require(
        all(
            bool(row["issue"]) == (row["marks"] is None)
            for row in [*reviews.values(), *grades.values()]
        )
    )
    actual = {
        tuple(k) for j, k in data["assignments"].items() if not reviews[j]["issue"]
    }
    actual.update((s, "O", 1) for s in ids)
    table = {tuple(z): grades[j]["marks"] for j, z in data["judge_jobs"].items()}
    require(
        len(table) == len(grades)
        and table.keys() == {(*k, i) for k in actual for i in (1, 2)}
    )
    grouped = {
        s: {
            a: aggregate(
                s, a, [[table.get((s, a, i, j)) for j in (1, 2)] for i in keys(a)]
            )
            for a in ARMS
        }
        for s in ids
    }
    return {
        "all": summary(grouped),
        "flagged": summary({s: v for s, v in grouped.items() if s in flags}),
        "others": summary({s: v for s, v in grouped.items() if s not in flags}),
        "review": {
            arm: citation(
                {j: reviews[j] for j, v in data["assignments"].items() if v[1] == arm}
            )
            for arm in trial.ARMS
        },
        "cost": costs(grades),
        "references": {
            arm: checks(
                {j: r for j, r in reviews.items() if data["assignments"][j][1] == arm},
                {
                    j: r
                    for j, r in data["references"].items()
                    if data["assignments"][j][1] == arm
                },
            )
            for arm in trial.ARMS
        },
        "no_report": 60 - sum(not row["issue"] for row in reviews.values()),
        "judge_unavailable": sum(bool(row["issue"]) for row in grades.values()),
        "cases": grouped,
    }


def recover(root):
    stage, reviews, grading, grades = trial.execute(root)
    data = {
        "references": references(root, stage, reviews),
        "flags": sorted(trial.routing.verified()["repeated"]["selected"]),
        "review_digest": trial.REVIEW,
        "rule": trial.GRADE_RULE,
        "grade_digest": h.digest(grading.seal()),
        "assignments": stage.jobs,
        "judge_jobs": grading.jobs,
        "reviews": reviews,
        "grades": grades,
    }
    return {"data": data, "results": score(data)}


def verified():
    archive = h.get(DOC)
    require(
        h.digest(archive) == DIGEST and score(archive["data"]) == archive["results"]
    )
    return archive["results"]


if __name__ == "__main__":
    print(verified()["all"])
