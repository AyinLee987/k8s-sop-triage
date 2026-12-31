"""R390. Score one-step dispatch reviews without assuming a hold is a dispatch."""

from collections import defaultdict

STEPS = ("neither", "first", "review", "both")
ARMS = "ABCDR"


def _need(ok):
    if not ok:
        raise ValueError("invalid startup review input")


def _service(name):
    return isinstance(name, str) and bool(name.strip()) and name != "unknown"


def _steps(page, target):
    # Both service selections are evaluated even if the operator chose to hold.
    return STEPS[
        (page["first"]["service"] != target) + 2 * (page["last"]["service"] != target)
    ]


def _facts(page, target, replies):
    """Retain just the three decisions, not the explanation, fingerprints or labels."""
    real = page["real"]
    required = set("ABD" if page["swap"] is None else "ABCD")
    _need(required == replies.keys())
    rule = {
        "pick": real,
        "wrong": _steps(page, real),
        "approve": "yes" if page["last"]["service"] == real else "no",
    }
    out = {}
    for arm, answer in {**replies, "R": rule}.items():
        if answer is None:
            out[arm] = None
            continue
        pick, wrong, approve = (answer.get(x) for x in ("pick", "wrong", "approve"))
        _need(_service(pick) or pick == "unknown")
        _need(wrong in (*STEPS, "unknown") and approve in ("yes", "no"))
        cue = page["swap"] if arm == "C" else real if arm in "BR" else None
        out[arm] = {
            "pick": pick,
            "step": wrong,
            "approved": approve == "yes",
            "hit": pick == target,
            "wrong": pick not in (target, "unknown"),
            "located": wrong == _steps(page, target),
            "follow_false": pick == cue and pick != target,
            "corrected": pick == target
            and wrong == _steps(page, target)
            and approve == "no",
        }
    return out


def _fixed_cases(errors, fixed):
    return {case for case, items in errors.items() if items <= fixed}


def _group(pages, targets, results, modes):
    cohort = {k for k, p in pages.items() if p["group"] in modes}
    keys = cohort & results.keys()
    all_sent = {k for k in cohort if pages[k]["last"]["dispatch"] == "send"}
    all_wrong = {k for k in all_sent if pages[k]["last"]["service"] != targets[k]}
    sent, wrong = all_sent & keys, all_wrong & keys
    right = sent - wrong
    errors = defaultdict(set)
    for k in wrong:
        errors[pages[k]["case"]].add(k)
    eligible = {}
    valid = {}
    fixes = {}
    arms = {}
    for arm in ARMS:
        chosen = eligible[arm] = {k for k in keys if arm in results[k]}
        rows = {k: results[k][arm] for k in chosen if results[k][arm] is not None}
        seen = valid[arm] = set(rows)
        fixed = fixes[arm] = {k for k in seen & wrong if rows[k]["corrected"]}
        rejected = {k for k in seen & right if not rows[k]["approved"]}
        missed = {k for k in seen & right if rows[k]["wrong"]}
        arms[arm] = {
            "n": len(chosen),
            "valid": len(seen),
            "missing": sorted(chosen - seen),
            "hit": sum(r["hit"] for r in rows.values()),
            "pick_unknown": sum(r["pick"] == "unknown" for r in rows.values()),
            "located": sum(r["located"] for r in rows.values()),
            "step_unknown": sum(r["step"] == "unknown" for r in rows.values()),
            "wrong_send": len(wrong & chosen),
            "right_send": len(right & chosen),
            "wrong_rejected": sorted(
                k for k in seen & wrong if not rows[k]["approved"]
            ),
            "right_rejected": sorted(rejected),
            "right_missed": sorted(missed),
            "right_rejected_wrong": sorted(rejected & missed),
            "right_unknown": sorted(
                k for k in seen & right if rows[k]["pick"] == "unknown"
            ),
            "hold_approved": sorted(k for k in seen - sent if rows[k]["approved"]),
            "false_follow": sorted(k for k in seen if rows[k]["follow_false"]),
            "fixed": sorted(fixed),
            "fixed_cases": sorted(_fixed_cases(errors, fixed)),
        }

    def compare(current, controls):
        # Compare only jointly observed decisions. For two controls require the
        # same direction against both, including the ticket-level comparison.
        group = current + controls
        shared = set.intersection(*(valid[a] for a in group))
        planned = set.intersection(*(eligible[a] for a in group))
        complete = _fixed_cases(errors, shared)
        fixed = {a: _fixed_cases(errors, fixes[a]) & complete for a in group}
        before = [fixes[a] for a in controls]
        old = [fixed[a] for a in controls]
        lost = sorted(
            k
            for k in shared
            if results[k][current]["wrong"]
            and all(results[k][a]["hit"] for a in controls)
        )
        return {
            "planned": len(planned),
            "comparable": len(shared),
            "missing": sorted(planned - shared),
            "comparable_errors": sorted(wrong & shared),
            "comparable_error_cases": sorted(complete),
            "gain": sorted((fixes[current] & shared) - set.union(*before)),
            "loss": sorted((set.intersection(*before) & shared) - fixes[current]),
            "case_gain": sorted(fixed[current] - set.union(*old)),
            "case_loss": sorted(set.intersection(*old) - fixed[current]),
            "right_to_wrong": lost,
            "right_to_unknown": sorted(
                k
                for k in shared
                if results[k][current]["pick"] == "unknown"
                and all(results[k][a]["hit"] for a in controls)
            ),
            "wrong_to_right": sorted(
                k
                for k in shared
                if results[k][current]["hit"]
                and all(results[k][a]["wrong"] for a in controls)
            ),
            "new_rejection": sorted(
                k
                for k in right & shared
                if not results[k][current]["approved"]
                and all(results[k][a]["approved"] for a in controls)
            ),
            "new_false_follow": sorted(
                k
                for k in shared
                if results[k][current]["follow_false"]
                and all(
                    results[k][a]["pick"] != results[k][current]["pick"]
                    for a in controls
                )
            ),
            "right_to_false_follow": [
                k for k in lost if results[k][current]["follow_false"]
            ],
        }

    return {
        "cohort": {
            "n": len(cohort),
            "all_sent": len(all_sent),
            "all_wrong": sorted(all_wrong),
            "all_wrong_cases": sorted({pages[k]["case"] for k in all_wrong}),
            "eligible": len(keys),
            "cases": len({pages[k]["case"] for k in keys}),
            "no_real": sorted(cohort - keys),
            "no_swap": sorted(keys - eligible["C"]),
            "real_wrong": sorted(k for k in keys if pages[k]["real"] != targets[k]),
            "swap_hit": sorted(
                k for k in eligible["C"] if pages[k]["swap"] == targets[k]
            ),
            "hold": sorted(keys - sent),
            "right_send": sorted(right),
            "wrong_send": sorted(wrong),
            "wrong_cases": sorted(errors),
            "wrong_after_hold": sorted(
                k for k in wrong if pages[k]["first"]["dispatch"] == "hold"
            ),
        },
        "arms": arms,
        "pairs": {
            pair: compare(pair[0], pair[2:])
            for pair in ("B-A", "B-D", "B-R", "C-A", "C-D", "D-A", "B-AD", "C-AD")
        },
    }


def score(pages, answers, labels):
    """Use the frozen case identity, not the key suffix, for duplicate presentations."""
    targets = {}
    results = {}
    _need(answers.keys() == {k for k, p in pages.items() if p["real"] is not None})
    for k, p in pages.items():
        _need(p["group"] in ("T", "M", "Q") and p["case"] in labels)
        target = targets[k] = labels[p["case"]]
        _need(_service(target))
        for role in ("first", "last"):
            _need(
                _service(p[role]["service"]) and p[role]["dispatch"] in ("hold", "send")
            )
        if p["real"] is not None:
            _need(
                _service(p["real"])
                and (
                    p["swap"] is None
                    or (_service(p["swap"]) and p["swap"] != p["real"])
                )
            )
            results[k] = _facts(p, target, answers[k])
    return {g: _group(pages, targets, results, "TM" if g == "U" else g) for g in "UTMQ"}
