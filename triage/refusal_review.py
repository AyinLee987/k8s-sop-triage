"""Evidence boundary for concurrent checkout waves.

Each comparison still has one rejected order and three successful ones.
A threshold crossing can be observed without identifying the mechanism.
Remaining slow does not mean that no time was saved.
"""

from __future__ import annotations


def _band(values, scale=1):
    if any(type(v) is not int or v < 0 for v in values):
        raise ValueError("expected nonnegative integer durations")
    if min(values) >= 180 * scale:
        return "long"
    if max(values) <= 80 * scale:
        return "short"
    return "indeterminate"


def _wave(data, *, slot=False):
    fields = {"rejected_ms", "ok_ms"}
    if slot:
        fields.add("slot_us")
    if type(data) is not dict or data.keys() != fields:
        raise ValueError("expected only anonymous wave measurements")
    for key in fields - {"rejected_ms"}:
        if type(data[key]) is not list or len(data[key]) != 3:
            raise ValueError("expected three aligned measurements")
    rejected = _band([data["rejected_ms"]])
    successful = _band(data["ok_ms"])
    waiting = "unobserved"
    if slot:
        waiting = _band(data["slot_us"], 1000)
        # The enclosing measurement is only available to whole milliseconds.
        if any(us // 1000 > ms for us, ms in zip(data["slot_us"], data["ok_ms"], strict=True)):
            raise ValueError("slot duration exceeds its enclosing request")
    return rejected, successful, waiting


def assess(base, *, short_refusal=None, short_other=None, short_both=None, slot=False) -> dict:
    """Return one conservative finding and at most one next measurement.

    'effect' describes only the comparison against short_refusal. The interventions
    must change only their specified delays, on otherwise comparable traffic.
    'other_only' means that shortening the independent wait alone sufficed and
    no long slot wait was seen. It cannot establish zero contribution in ms.
    'masked_by_parallel_wait' concerns recovery across the slow/fast thresholds.
    'next' requests a comparison or the aligned slot measurements for this baseline.
    """
    if type(slot) is not bool:
        raise ValueError("slot must be a boolean")
    rejected, successful, waiting = _wave(base, slot=slot)
    comparisons = {
        "short_refusal": short_refusal,
        "short_other": short_other,
        "short_both": short_both,
    }
    # Validate every supplied observation, even when an earlier result would suffice.
    seen = {key: _wave(wave)[:2] for key, wave in comparisons.items() if wave is not None}
    effect = "unobserved" if short_refusal is None else "indeterminate"

    def result(reason, *, verdict="inconclusive", need=None):
        return {
            "verdict": verdict,
            "effect": effect,
            "slot": waiting,
            "next": [need] if need else [],
            "reason": reason,
        }

    if "indeterminate" in (rejected, successful):
        return result("baseline_unclear")
    if successful == "short":
        return result("baseline_fast")
    if rejected == "short":
        return result("refusal_already_fast")

    # Keep the measured effect separate from a mechanism contradicted by other evidence.
    if seen.get("short_refusal") == ("short", "short"):
        effect = "recovered"
    elif seen.get("short_refusal") == ("short", "long"):
        effect = "still_slow"

    if waiting == "indeterminate":
        return result("slot_unclear")
    for key, (r, ok) in seen.items():
        if "indeterminate" in (r, ok):
            return result("control_unclear")
        if r != ("long" if key == "short_other" else "short"):
            return result("control_mismatch")
    if seen.get("short_both") == ("short", "long"):
        return result("residual_slow")

    other = seen.get("short_other")
    if effect == "recovered" and other == ("long", "short"):
        return result("both_singles_sufficient")
    if (effect == "recovered" and waiting == "short") or (
        other and waiting != "unobserved" and other[1] != waiting
    ):
        return result("slot_conflict")

    if short_refusal is None:
        return result("need_short_refusal", need="short_refusal")
    if effect == "recovered":
        return result("refusal_sufficient", verdict="direct_recovery")
    if other is None:
        return result("need_short_other", need="short_other")
    if other[1] == "long" and short_both is None:
        return result("need_short_both", need="short_both")
    if waiting == "unobserved":
        return result("need_slot", need="slot")
    if other[1] == "short":
        return result("other_sufficient_short_slot", verdict="other_only")
    return result("joint_recovery_long_slot", verdict="masked_by_parallel_wait")


def review_scope(base, read, *, budget=3):
    """Screen for a separate failure note in the controlled four-checkout experiment only.

    Holding an entry for review is not a positive verdict about its cause.
    The slot page is aligned to this baseline; each comparison must change
    only its named delay. Counts include attempts that returned no evidence.
    """
    if type(budget) is not int or not 0 <= budget <= 3:
        raise ValueError("invalid scope budget")
    result = {"decision": "hold", "queries": []}
    state = assess(base)
    if not state["next"]:
        return result

    options = {}
    for name in ("slot", "short_refusal", "short_other")[:budget]:
        result["queries"].append(name)
        page = read(name)
        if page is None:
            break
        if name == "slot":
            base = {**base, "slot_us": page}
        else:
            options[name] = page
        state = assess(base, slot=True, **options)
        if name == "slot" and state["slot"] != "short":
            break
        if name == "short_refusal" and state["next"] != ["short_other"]:
            break
        if state["verdict"] == "other_only":
            result["decision"] = "separate"
    return result


def mixed_response(base, action, comparison):
    """Describe a checked comparison with some fast responses and others outside the fast band.

    Each page contains fresh orders. The counts describe the page, not a
    change for a particular user, a causal attribution, or a whole-wave fix.
    """
    expected = {
        "short_refusal": "short",
        "short_other": "long",
        "short_both": "short",
        "release_background": "long",
        "release_and_other": "long",
    }
    if action not in expected or comparison is None:
        return None
    if _wave(base)[:2] != ("long", "long") or _wave(comparison)[0] != expected[action]:
        return None
    bands = [_band([value]) for value in comparison["ok_ms"]]
    if bands.count("short") not in (1, 2):
        return None
    return {"fast": bands.count("short"), "gray": bands.count("indeterminate"), "slow": bands.count("long")}
