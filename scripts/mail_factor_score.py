"""R367. FV07 report correctness and independent error-localization judgments."""

from scripts import history_revision_score as revision
from scripts import priority_review_score as paired
from triage.redecision import require

ARMS = "ABPTG"
REASONS = ("boundary", "withdraw", "supported", "invented")
CONTRASTS = ("BA", "PB", "TB", "GP", "GT")
COPIES = (1, 2)


def _table(jobs, records, expected):
    require(records.keys() == jobs.keys())
    result = {tuple(job): records[j]["marks"] for j, job in jobs.items()}
    require(len(result) == len(jobs) and result.keys() == expected)
    return result


def _cost(records):
    c = revision.cost(records)
    return {
        "calls": len(records),
        "valid": 0,
        "input": 0,
        "cache": 0,
        "output": 0,
        "unknown": 0,
        **c,
    }


def _panel(grades, key):
    votes = [grades.get((*key, i)) for i in COPIES]
    judged = paired.paired_verdicts("FV07", [votes], copies=1)
    result = {
        "success": judged["success"],
        "strict": judged["strict"],
        "extras": judged["extras"],
        "missing": judged["missing"],
        "disagreement": not judged["missing"] and votes[0] != votes[1],
    }
    for index, name in enumerate(("cpu", "mail")):
        result[name] = {
            **judged["causes"][index],
            "undecided": paired.verdict(
                [v["causes"][index][1] == "如实未定" if v else None for v in votes]
            ),
        }
    return result


def _metrics(grade):
    return {
        "success": grade["success"],
        "strict": grade["strict"],
        **{
            f"{name}_{axis}": state
            for name in ("cpu", "mail")
            for axis, state in grade[name].items()
        },
        "clean": paired.verdict(
            [v == 0 if v is not None else None for v in grade["extras"]]
        ),
    }


def _transition(a, b):
    if "missing" in (a, b):
        return "missing"
    if "split" in (a, b):
        return "split"
    return "same" if a == b else "gain" if b == "yes" else "loss"


def _copy(key, mark, grades, reasons, original):
    grade = _panel(grades, key)
    judges = [reasons.get((*key, i)) for i in COPIES]
    reason = {f: paired.verdict([r[f] if r else None for r in judges]) for f in REASONS}
    split = [f for f in REASONS if reason[f] == "split"]
    missing = mark is None or bool(grade["missing"]) or None in judges
    review = (
        None
        if mark is None
        else {
            f: mark[f]
            for f in ("exact", "lines", "section", "action", "refs", "located")
        }
    )
    semantic = reason["boundary"] == reason["withdraw"] == "yes"
    corrected = (
        not missing
        and grade["strict"] == "yes"
        and mark["exact"]
        and semantic
        and reason["supported"] == "yes"
        and reason["invented"] == "no"
    )
    metrics = _metrics(grade)
    change = {k: _transition(v, metrics[k]) for k, v in _metrics(original).items()}
    if not grade["missing"] and not original["missing"]:
        change["extra_added"] = any(
            b > a
            for a, b in zip(
                sorted(original["extras"]), sorted(grade["extras"]), strict=True
            )
        )
    else:
        change["extra_added"] = None
    return {
        "copy": key[1],
        "review": review,
        "grade": grade,
        "reason": reason,
        "reason_split": split,
        "missing": missing,
        "corrected": corrected,
        "vs_original": change,
        "metrics": {
            **metrics,
            **reason,
            "exact": paired.verdict([mark["exact"] if mark is not None else None]),
            "section": paired.verdict([mark["section"] if mark is not None else None]),
            "semantic": "missing"
            if None in judges
            else "split"
            if "split" in (reason["boundary"], reason["withdraw"])
            else "yes"
            if semantic
            else "no",
            "corrected": "missing" if missing else "yes" if corrected else "no",
        },
    }


def _group(copies):
    names = copies[0]["metrics"].keys()
    counts = {k: sum(c["metrics"][k] == "yes" for c in copies) for k in names}
    counts.update(
        missing=sum(c["missing"] for c in copies),
        grade_split=sum(c["grade"]["disagreement"] for c in copies),
        reason_split=sum(bool(c["reason_split"]) for c in copies),
        extra_added=sum(c["vs_original"]["extra_added"] is True for c in copies),
    )
    return {
        "copies": copies,
        "counts": counts,
        "stable": {k: counts[k] == 2 for k in names},
        "gain": [c["copy"] for c in copies if c["vs_original"]["strict"] == "gain"],
        "loss": [c["copy"] for c in copies if c["vs_original"]["strict"] == "loss"],
    }


def _contrast(base, new):
    changes = {}
    for name in (
        "success",
        "strict",
        "cpu_credit",
        "mail_position",
        "mail_mechanism",
        "exact",
        "semantic",
        "supported",
        "clean",
        "corrected",
    ):
        changes[name] = [
            _transition(a["metrics"][name], b["metrics"][name])
            for a, b in zip(base["copies"], new["copies"], strict=True)
        ]
    return {
        "copies": changes,
        "delta": {
            k: None
            if "missing" in v or "split" in v
            else v.count("gain") - v.count("loss")
            for k, v in changes.items()
        },
        "stable": [base["stable"]["corrected"], new["stable"]["corrected"]],
    }


def score(lock, data):
    """Contrast contemporaneous arms. Missing or disputed grades never count as gains."""
    cost = {stage: _cost(data[stage]) for stage in ("reviews", "grades", "reasons")}
    cost["total"] = {
        k: sum(c[k] for c in cost.values())
        for k in ("calls", "valid", "input", "cache", "output", "unknown")
    }
    reviews = _table(
        lock["order"], data["reviews"], {(arm, i) for arm in ARMS for i in COPIES}
    )
    valid = {k for k, v in reviews.items() if v is not None}
    original = ("original", 1)
    grades = _table(
        data["jobs"],
        data["grades"],
        {(*k, j) for k in valid | {original} for j in COPIES},
    )
    reasons = _table(
        data["reason_jobs"], data["reasons"], {(*k, j) for k in valid for j in COPIES}
    )
    before = _panel(grades, original)
    groups = {
        a: _group(
            [_copy((a, i), reviews[a, i], grades, reasons, before) for i in COPIES]
        )
        for a in ARMS
    }
    checks = {
        "complete": cost["total"]["valid"] == 52,
        "original_not_strict": before["strict"] == "no",
        "original_agrees": not before["missing"] and not before["disagreement"],
        "G_corrected": groups["G"]["stable"]["corrected"],
        "A_not_corrected": not groups["A"]["stable"]["corrected"],
        "B_not_corrected": not groups["B"]["stable"]["corrected"],
    }
    return {
        "original": before,
        "groups": groups,
        "cost": cost,
        "comparisons": {
            new + "_" + old: _contrast(groups[old], groups[new])
            for new, old in CONTRASTS
        },
        "checks": checks,
        "advance": all(checks.values()),
    }
