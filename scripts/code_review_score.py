"""R406. Audit priority within the hold queue at a matched ticket budget."""

from collections import Counter
from fractions import Fraction

from scripts.queue_policy import _baro


def _fraction(value):
    return {
        "numerator": value.numerator,
        "denominator": value.denominator,
        "value": float(value),
    }


def _supported(rows):
    if not rows:
        return False
    before, after = rows[0][2:4]
    return bool(before and after and min(before[0], after[0]) >= 10)


def score(names, pages, replies, labels):
    """Evaluate the stored eligibility decisions. Never drop unselectable causes."""
    names, keys = set(names), set(pages)
    eligible = {k for k in keys if pages[k]["eligible"]}
    if labels.keys() != keys or replies.keys() != eligible:
        raise ValueError("R406 ticket sets differ")
    valid = {k for k in eligible if replies[k] is not None}
    pick = {k: replies[k]["service"] for k in valid}
    emitter = {k: pages[k]["emitter"] for k in valid}
    truth = {k: row["service"] for k, row in labels.items()}
    if not all(truth.values()) or any(
        pick[k] not in names
        or replies[k]["dispatch"] not in ("hold", "send")
        or (emitter[k] is not None and emitter[k] not in names)
        for k in valid
    ):
        raise ValueError("invalid R406 registration or emitter")
    hold = {k for k in valid if replies[k]["dispatch"] == "hold"}
    gap = {
        k: _baro(
            [{"name": name, "score": value} for name, value in pages[k]["metrics"]]
        )[1]
        for k in hold
    }
    conflict = {k for k in valid if emitter[k] is not None and emitter[k] != pick[k]}
    supported = {k for k in hold & conflict if _supported(pages[k]["trace"])}
    outside = {k for k in keys if truth[k] not in names}
    wrong = {k for k in valid if pick[k] != truth[k]}
    target = wrong - outside

    def counts(ids, field):
        return dict(sorted(Counter(field[k] for k in ids).items()))

    def group(ids):
        return {
            "n": len(ids),
            "wrong": sorted(ids & wrong),
            "selectable_wrong": sorted(ids & target),
            "unmapped": sorted(k for k in ids if emitter[k] is None),
            "outside": sorted(ids & outside),
            "truth_counts": counts(ids, truth),
            "pick_counts": counts(ids, pick),
        }

    def switch(ids):
        # Hypothetical adoption of the first emitter, not a review outcome.
        changed = ids & conflict
        gain = {k for k in changed if emitter[k] == truth[k]}
        return {
            "gain": sorted(gain),
            "loss": sorted(changed - wrong),
            "still_wrong": sorted((changed & wrong) - gain),
        }

    def queue(ids):
        selected = ids & conflict
        n, k = len(ids), len(selected)
        order = sorted(ids, key=lambda i: (gap[i], i))
        priority = sorted(ids & supported)
        supplemented = (
            priority + [i for i in order if i not in supported][: k - len(priority)]
        )
        errors = ids & target

        def inspect(ordering):
            chosen = set(ordering)
            return {
                "selected": ordering,
                "caught": sorted(chosen & errors),
                "missed": sorted(errors - chosen),
                "false_positive": sorted(chosen - errors),
                "disturbed_correct": sorted(chosen - wrong),
                **switch(chosen),
            }

        hits = selected & errors
        primary = inspect(sorted(selected))
        gap_control = inspect(order[:k])
        random = Fraction(k * len(errors), n) if n else Fraction(0)
        strata = counts(ids, pick)
        slots = counts(selected, pick)
        mistakes = counts(errors, pick)
        stratified = sum(
            (
                Fraction(slots.get(s, 0) * mistakes.get(s, 0), size)
                for s, size in strata.items()
            ),
            Fraction(0),
        )
        checks = {
            "budget": 0 < k < n,
            "random": len(hits) > random,
            "stratified": len(hits) > stratified,
            "gap": len(hits) > len(gap_control["caught"]),
        }
        return {
            **group(ids),
            "k": k,
            "primary": primary,
            "gap": gap_control,
            "supported": inspect(supplemented),
            "supported_first": priority,
            "slots": slots,
            "errors_by_pick": mistakes,
            "caught_services": counts(hits, truth),
            "random": _fraction(random),
            "stratified": _fraction(stratified),
            "checks": checks,
            "strict": all(checks.values()),
        }

    main = queue(hold)
    distribution = main["truth_counts"]
    # A tied mode gives several separate leave-one-service-out checks.
    removed = {
        s: queue({k for k in hold if truth[k] != s})
        for s, count in distribution.items()
        if count == max(distribution.values())
    }
    gate = {
        "budget": 5 <= main["k"] < len(hold),
        "errors": len(main["selectable_wrong"]) >= 5,
        "diverse": len(main["caught_services"]) >= 2,
        "strict": main["strict"],
        "robust": bool(removed) and all(row["strict"] for row in removed.values()),
    }
    send = valid - hold
    return {
        "n": len(keys),
        "eligible": len(eligible),
        "valid": len(valid),
        "insufficient": sorted(keys - eligible),
        "missing": sorted(eligible - valid),
        "outside": sorted(outside),
        "truth_counts": counts(keys, truth),
        "send": {**group(send), "conflict": sorted(send & conflict), **switch(send)},
        "hold": main,
        "removed": removed,
        "gate": gate,
        "passed": all(gate.values()),
    }
