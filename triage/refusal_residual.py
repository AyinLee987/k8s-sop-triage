"""Additional evidence for a residual delay in the isolated four-order experiment."""

from __future__ import annotations

from triage import refusal_review


def review(base, read, *, budget=6):
    """Report an observed recovery condition, never infer a holder from waiting time alone.

    Each read must describe the specified change against the same baseline,
    keeping the refusal outcome fixed. This is a decision over stored pages,
    not a request to alter a running system.
    """
    if type(budget) is not int or not 0 <= budget <= 6:
        raise ValueError("invalid residual budget")
    queries = []

    def result(reason, verdict="inconclusive", next_page=None):
        return {"verdict": verdict, "reason": reason, "queries": queries, "next": next_page}

    if refusal_review._wave(base)[:2] != ("long", "long"):
        return result("baseline")

    def request(name):
        if len(queries) >= budget:
            return None
        queries.append(name)
        return read(name)

    def missing(name):
        return result("unavailable" if name in queries else "budget", next_page=name)

    for name, rejected in (("short_refusal", "short"), ("short_other", "long"), ("short_both", "short")):
        observation = request(name)
        if observation is None:
            return missing(name)
        if refusal_review._wave(observation)[:2] != (rejected, "long"):
            return result("outside_residual_pattern")

    slot = request("slot")
    if slot is None:
        return missing("slot")
    if refusal_review._wave({**base, "slot_us": slot}, slot=True)[2] != "long":
        return result("no_confirmed_long_slot")

    for name, verdict in (
        ("release_background", "background_sufficient"),
        ("release_and_other", "background_and_other"),
    ):
        observation = request(name)
        if observation is None:
            return missing(name)
        rejected, successful, _ = refusal_review._wave(observation)
        # Neither of these two controls was supposed to shorten the rejection.
        if rejected != "long" or successful == "indeterminate":
            return result("inconsistent_comparison")
        if successful == "short":
            return result("observed_recovery", verdict)
    return result("still_slow")
