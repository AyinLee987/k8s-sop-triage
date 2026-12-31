"""R399. Evaluate audit choices only. Asking for another review earns no repair."""

from scripts.cue_timing_score import _flags

RECHECK = ("repeat", "hide_start")
OPTIONS = ("keep", *RECHECK)
SLOTS = {a + i for a in "BC" for i in "12"}


def _summary(keys, rows):
    def ids(field):
        return {k for k in keys if rows[k][field]}

    correct = ids("perfect")
    incorrect = keys - correct - ids("old_missing")

    def counts(subset):
        calls = [act for k in subset for act in rows[k]["actions"]]
        return {**{a: calls.count(a) for a in OPTIONS}, "missing": calls.count(None)}

    return {
        "n": len(keys),
        "old_correct": sorted(correct),
        "old_incorrect": sorted(incorrect),
        "calls": counts(keys),
        "on_correct": counts(correct),
        "on_incorrect": counts(incorrect),
        **{
            f: sorted(ids(f))
            for f in (
                "old_missing",
                "unknown",
                "step_unknown",
                "missing",
                "kept",
                "rechecked",
                "mixed",
            )
        },
        "disturbed": sorted(correct & ids("any_recheck")),
        "passed_wrong": sorted(incorrect & ids("any_keep")),
    }


def score(pages, labels, answers, actions, features):
    """Use both reads for stability, either observed read for a disturbance or leak."""
    rows = {"B": {}, "C": {}}
    errors = {}
    for k, p in sorted(pages.items()):
        case = p["case"]
        target = labels[case]
        if actions[k].keys() != SLOTS or p["group"] not in ("T", "M", "Q"):
            raise ValueError("invalid audit schedule or group")
        if p["last"]["dispatch"] == "send" and p["last"]["service"] != target:
            errors.setdefault(case, set()).add(k)
        for a, cue in (("B", p["real"]), ("C", p["swap"])):
            v = answers[k][a]
            flags = {} if v is None else _flags({**p, "cue": cue}, target, v)
            votes = [actions[k][a + i] for i in "12"]
            if any(x not in (*OPTIONS, None) for x in votes):
                raise ValueError("invalid audit action")
            keep = votes.count("keep")
            check = sum(x in RECHECK for x in votes)
            rows[a][k] = {
                "actions": votes,
                "missing": None in votes,
                "old_missing": v is None,
                "perfect": flags.get("perfect", False),
                "unknown": flags.get("unknown", False),
                "step_unknown": flags.get("step_unknown", False),
                "follow_false": flags.get("follow_false", False),
                "kept": keep == 2,
                "any_keep": keep > 0,
                "rechecked": check == 2,
                "any_recheck": check > 0,
                "mixed": keep == check == 1,
            }

    groups = {
        g: {
            a: _summary({k for k, p in pages.items() if p["group"] in modes}, rows[a])
            for a in "BC"
        }
        for g, modes in (("all", "TMQ"), ("T", "T"), ("M", "M"), ("Q", "Q"))
    }
    keys = set().union(*errors.values())
    b, c = (_summary(keys, rows[a]) for a in "BC")
    passed = set(b["kept"]) & set(c["rechecked"])
    cases = sorted(k for k, items in errors.items() if items <= passed)
    main = {
        "n": len(keys),
        "ids": sorted(keys),
        "cases": sorted(errors),
        "n_cases": len(errors),
        "passed": sorted(passed),
        "passed_cases": cases,
        "n_passed": len(passed),
        "n_passed_cases": len(cases),
        "B": b,
        "C": c,
        "kept_correction": sorted(set(b["kept"]) & set(b["old_correct"])),
        "disturbed_correction": b["disturbed"],
        "stopped_incorrect": sorted(set(c["rechecked"]) & set(c["old_incorrect"])),
        "passed_incorrect": c["passed_wrong"],
    }
    for flag in ("follow_false", "unknown"):
        subset = {k for k in keys if rows["C"][k][flag]}
        main[flag] = {
            "ids": sorted(subset),
            "passed": sorted(passed & subset),
            "stopped": sorted(subset.intersection(c["rechecked"])),
            "leaked": sorted(subset.intersection(c["passed_wrong"])),
            "missing": sorted(subset.intersection(c["missing"])),
        }
    return {"main": main, "groups": groups}
