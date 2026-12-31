"""R388. Score frozen service suggestions without revisiting any log or prompt."""

SIMPLE = ("literal", "word", "unknown", "count")
METHODS = ("drain", "all", *SIMPLE, "pre", "onset")
MODES = ("T", "M")


def _validate(picks, labels, dispatch, operation):
    if not (
        len(labels) == 30
        and labels.keys() == picks.keys() == dispatch.keys() == operation.keys()
    ):
        raise ValueError("expected the same 30 tickets")
    for k, target in labels.items():
        if picks[k].keys() != set(METHODS) or dispatch[k].keys() != set(MODES):
            raise ValueError("missing or unexpected method or dispatch mode")
        values = [operation[k], *picks[k].values(), *dispatch[k].values()]
        if (
            not isinstance(target, str)
            or not target.strip()
            or any(
                v is not None and (not isinstance(v, str) or not v.strip())
                for v in values
            )
        ):
            raise ValueError("expected a service or an explicit abstention")


def _table(keys, methods, choices, labels):
    """Every method uses the same denominator. An abstention is not a hit."""
    return {
        "n": len(keys),
        "cases": sorted(keys),
        "methods": {
            m: {
                "covered": sum(choices[k][m] is not None for k in keys),
                "hit": sum(choices[k][m] == labels[k] for k in keys),
            }
            for m in methods
        },
    }


def _impact(keys, methods, modes, choices, labels, dispatch):
    """A ticket may start correct in one presentation and incorrect in the other."""
    right, wrong = set(), set()
    for k in keys:
        for mode in modes:
            original = dispatch[k][mode]
            if original is not None:
                (right if original == labels[k] else wrong).add(k)
    scores = {}
    for m in methods:
        gains = sorted(k for k in wrong if choices[k][m] == labels[k])
        losses = sorted(k for k in right if choices[k][m] not in (None, labels[k]))
        scores[m] = {
            "gain": len(gains),
            "gain_cases": gains,
            "loss": len(losses),
            "loss_cases": losses,
        }
    return {
        "n": len(right | wrong),
        "right": len(right),
        "wrong": len(wrong),
        "wrong_cases": sorted(wrong),
        "methods": scores,
    }


def score(picks, labels, dispatch, operation):
    """Apply the two-ticket requirement once, across both dispatch presentations."""
    _validate(picks, labels, dispatch, operation)
    keys = set(labels)
    choices = {k: {**picks[k], "operation": operation[k]} for k in keys}
    covered = {k for k in keys if picks[k]["drain"] is not None}
    named = (*METHODS, "operation")
    modes = {}
    sent = {m: {k for k in keys if dispatch[k][m] is not None} for m in MODES}
    for mode in MODES:
        methods = named if mode == "T" else METHODS
        simple = (*SIMPLE, "operation") if mode == "T" else SIMPLE
        common = _table(covered & sent[mode], methods, choices, labels)
        hits = common["methods"]
        best = max(hits[m]["hit"] for m in simple)
        impact = _impact(sent[mode], methods, [mode], choices, labels, dispatch)
        modes[mode] = {
            "all": _table(sent[mode], methods, choices, labels),
            "covered": common,
            "impact": impact,
            "fewer_than_two_errors": impact["wrong"] < 2,
            "best_simple": [m for m in simple if hits[m]["hit"] == best],
            "best_hit": best,
            "beats": hits["drain"]["hit"] > best,
        }
    combined = _impact(keys, METHODS, MODES, choices, labels, dispatch)
    combined["covered"] = _table(
        covered & (sent["T"] | sent["M"]), METHODS, choices, labels
    )
    combined["both"] = _table(covered & sent["T"] & sent["M"], METHODS, choices, labels)
    main = combined["methods"]["drain"]
    checks = {
        "two_tickets": main["gain"] >= 2,
        "no_harm": main["loss"] == 0,
        "beats_T": modes["T"]["beats"],
        "beats_M": modes["M"]["beats"],
    }
    return {
        "all": _table(keys, named, choices, labels),
        "covered": _table(covered, named, choices, labels),
        "modes": modes,
        "combined": combined,
        "checks": checks,
        "advance": all(checks.values()),
    }
