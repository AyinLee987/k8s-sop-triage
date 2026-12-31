"""R365. Replay preselection and whole-report acceptance on paired V4 grades."""

from scripts import handoff_acceptance as policy
from scripts import priority_review_score as paired
from scripts import skip_live_sessions as trial
from scripts import skip_review_result as prior

CASES, need = trial.CASES, trial.need
AXES = ("position", "mechanism", "credit")
GROUPS = {
    "keep": ("keep", "T"),
    "all": ("full", "all"),
    "T": ("full", "T"),
    "U": ("U", "T"),
    "C": ("C", "T"),
}


def _cost(usages):
    rows = [u for u in usages if u is not None]
    need(
        all(
            len(u) == 3 and all(type(v) is int and v >= 0 for v in u) and u[2] <= u[0]
            for u in rows
        )
    )
    return {
        "calls": len(usages),
        "recorded": len(rows),
        "input": sum(u[0] for u in rows),
        "cache": sum(u[2] for u in rows),
        "output": sum(u[1] for u in rows),
    }


def _join(lock, result):
    cases = lock["cases"]
    need(set(cases) == set(CASES))
    expected = [(k, "G") for k in CASES if cases[k]["eligible"]]
    need(lock["order"] == trial.reorder(expected, trial.SEED))
    need(result["reviews"].keys() == lock["order"].keys())
    reviews = {tuple(v): result["reviews"][j] for j, v in lock["order"].items()}
    roots = {tuple(a["job"]): a["roots"] for a in result["labels"]}
    originals = {
        (k, "original", 1) for k in CASES if cases[k]["observed"]["passed_to_grader"]
    }
    need(
        len(roots) == len(result["labels"])
        and roots.keys()
        == originals | {job for job, row in reviews.items() if not row["issue"]}
    )
    need(result["jobs"] == trial.reorder(roots, trial.SEED + 1))
    need(result["grades"].keys() == result["jobs"].keys())
    votes = {tuple(v): result["grades"][j] for j, v in result["jobs"].items()}
    for row in [*reviews.values(), *result["grades"].values()]:
        need(bool(row["issue"]) == (row["marks"] is None))
    return reviews, roots, votes


def _panel(votes, case, arm, copy):
    entries = [votes.get((case, arm, copy, j)) for j in (1, 2)]
    reads = [v["marks"] if v else None for v in entries]
    panel = paired.paired_verdicts(case, [reads], copies=1)
    for i, cause in enumerate(panel["causes"]):
        cause["undecided"] = paired.verdict(
            [v["causes"][i][1] == "如实未定" if v else None for v in reads]
        )
    return {
        "success": panel["success"],
        "strict": panel["strict"],
        "causes": panel["causes"],
        "extra": panel["extras"],
        "missing": panel["missing"],
        "grade_cost": _cost([v["usage"] for v in entries if v]),
    }


def _case(k, site, reviews, roots, votes):
    old = roots.get((k, "original", 1))
    need(old == site["original"])
    targets, decision = site["choices"]["slow"], site["decision"]
    route = trial.audit.old.route(targets, site["connections"])
    signal = (
        (route[0], {"path": "network", "service": "app"}[route[1]]) if route else None
    )
    need(decision == trial.audit.skip.decide(old, targets, signal))
    need(
        site["eligible"]
        == (
            site["observed"]["passed_to_grader"]
            and all(site["connections"][w] is not None for w in ("healthy", "incident"))
        )
    )
    send = {
        a: bool(site["eligible"] and decision["send"][a]) for a in ("full", "U", "C")
    }
    proposals = [roots.get((k, "G", i)) for i in (1, 2)]
    take = [
        policy.decide(old, p, proposals[1 - i], targets, decision["direction"])
        for i, p in enumerate(proposals)
    ]
    need(send["U"] or not any(t["T"] for t in take))
    options = []
    for i, item in enumerate(take, 1):
        row = reviews.get((k, "G", i))
        options.append(
            {
                "scheduled": row is not None,
                "issue": row["issue"] if row else None,
                "cost": _cost([row["usage"]] if row else []),
                "T": item["T"],
                # A submitted report can be graded even if its structured claim list
                # cannot be parsed. The direct arm takes the text, T still declines it.
                "all": row is not None and not row["issue"],
                "grade": _panel(votes, k, "G", i),
            }
        )
    return {
        "original": _panel(votes, k, "original", 1),
        "reviews": options,
        "send": send,
        "target": decision["target"],
        "direction": decision["direction"],
        "extra_skip": send["U"] and not send["C"],
        "original_cost": _cost([site["observed"]["usage"]]),
    }


def _changes(reference, picked):
    gains, losses, missing = [], [], []
    lost = {a: [] for a in ("whole", "strict", *AXES, "extra")}
    for k in CASES:
        for i, (a, b) in enumerate(zip(reference[k], picked[k], strict=True), 1):
            loc = [k, i]
            if a["missing"] or b["missing"]:
                missing.append(loc)
                continue
            if (a["success"], b["success"]) == ("no", "yes"):
                gains.append(loc)
            if (a["success"], b["success"]) == ("yes", "no"):
                losses.append(loc)
            for field, label in (("success", "whole"), ("strict", "strict")):
                if a[field] == "yes" and b[field] != "yes":
                    lost[label].append(loc)
            for j, (x, y) in enumerate(zip(a["causes"], b["causes"], strict=True), 1):
                for axis in AXES:
                    if x[axis] == "yes" and y[axis] != "yes":
                        lost[axis].append([*loc, j])
            if any(
                y > x
                for x, y in zip(sorted(a["extra"]), sorted(b["extra"]), strict=True)
            ):
                lost["extra"].append(loc)
    return {"gain": gains, "regression": losses, "lost": lost, "missing": missing}


def _summary(grades, calls, accepted):
    return {
        "cost": _cost(calls),
        "accepted": accepted,
        "passed": sum(g["success"] == "yes" for g in grades),
        "strict": sum(g["strict"] == "yes" for g in grades),
        "missing": sum(bool(g["missing"]) for g in grades),
        "split": sum(g["success"] == "split" for g in grades),
        **{
            axis: sum(c[axis] == "yes" for g in grades for c in g["causes"])
            for axis in AXES
        },
        "secondary": sum(
            len(g["causes"]) > 1 and g["causes"][1]["credit"] == "yes" for g in grades
        ),
        "extra": sum(any(g["extra"]) for g in grades),
    }


def _groups(cases, reviews):
    rows = {
        k: {
            "old": c["original"],
            "revisions": [r["grade"] for r in c["reviews"]],
            "plan": {"take": {p: [r[p] for r in c["reviews"]] for p in ("T", "all")}},
        }
        for k, c in cases.items()
    }
    groups, panels = {}, {}
    for group, (rule, accept) in GROUPS.items():
        sent = [k for k in CASES if cases[k]["send"].get(rule, False)]
        picked = panels[group] = prior.combine(rows, sent, accept)
        take = {
            k: [k in sent and v for v in rows[k]["plan"]["take"][accept]] for k in CASES
        }

        def summary(copies, picked=picked, sent=sent, take=take):
            return _summary(
                [picked[k][i] for i in copies for k in CASES],
                [reviews[k, "G", i + 1]["usage"] for i in copies for k in sent],
                sum(take[k][i] for i in copies for k in CASES),
            )

        groups[group] = {
            "sent": sent,
            "take": take,
            "stable": [k for k, passed in prior.stable(picked).items() if passed],
            "by_copy": [summary([i]) for i in range(2)],
            "total": summary(range(2)),
        }
    need(panels["U"] == panels["T"])
    for group, picked in panels.items():
        groups[group].update(
            vs_original=_changes(panels["keep"], picked),
            vs_full_T=_changes(panels["T"], picked),
        )
    return groups


def score(lock, result):
    reviews, roots, votes = _join(lock, result)
    cases = {k: _case(k, lock["cases"][k], reviews, roots, votes) for k in CASES}
    groups = _groups(cases, reviews)
    lost = groups["C"]["vs_full_T"]["lost"]
    for k, row in cases.items():
        row["lost"] = {
            field: [v[1:] for v in items if v[0] == k] for field, items in lost.items()
        }
    checks = {
        "both_skipped": all(c["extra_skip"] for c in cases.values()),
        "accepted_each": all(any(v) for v in groups["T"]["take"].values()),
        "complete": all(
            not c["original"]["missing"]
            and all(not r["grade"]["missing"] for r in c["reviews"])
            for c in cases.values()
        ),
        "no_loss": not any(lost.values()),
    }
    original = [lock["cases"][k]["observed"]["usage"] for k in CASES]
    rewrites = [v["usage"] for v in reviews.values()]
    grades = [v["usage"] for v in result["grades"].values()]
    cost = {
        "original": _cost(original),
        "reviews": _cost(rewrites),
        "grades": _cost(grades),
        "total": _cost(original + rewrites + grades),
    }
    return {
        "cases": cases,
        "groups": groups,
        "cost": cost,
        "checks": checks,
        "advance": all(checks.values()),
    }
