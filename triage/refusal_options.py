"""Observed threshold crossings in controlled checkout comparisons, independent of a root-cause claim."""

from __future__ import annotations

from triage import refusal_review

_REJECTION = {
    "short_refusal": "short",
    "short_other": "long",
    "short_both": "short",
    "release_background": "long",
    "release_and_other": "long",
}


def inspect(base, observed, *, independent_wait):
    """Compare both single changes. Never turn two fast responses into a whole-wave recovery.

    All pages must describe the named change under comparable load. The only
    interventions here are the stored controls in the four-order experiment.
    No order is assumed to be the same individual before and after.
    Validate every supplied page, regardless of arrival order. A mismatched
    treatment invalidates the comparison. Ambiguous timings may still be
    counted, but cannot justify a pattern or a follow-up.
    """
    if type(independent_wait) is not bool:
        raise ValueError("invalid independent wait")
    if type(observed) is not dict or not observed.keys() <= _REJECTION.keys():
        raise ValueError("unexpected comparison")
    result = {"pattern": "unknown", "responses": {}, "next": None}
    waves = {k: refusal_review._wave(observed[k]) for k in _REJECTION if k in observed}
    if base is None or refusal_review._wave(base)[:2] != ("long", "long"):
        return result
    if any(wave[0] != _REJECTION[k] for k, wave in waves.items()):
        return result

    rapid = set()
    uncertain = False
    for action, (_, successful, _) in waves.items():
        counts = [refusal_review._band([ms]) for ms in observed[action]["ok_ms"]]
        fast = counts.count("short")
        if fast >= 2:
            rapid.add(action)
        elif successful != "long":
            # A single fast response or an intermediate slowdown is not
            # strong enough evidence for a negative comparison.
            uncertain = True
        result["responses"][action] = {
            "fast": fast,
            "gray": counts.count("indeterminate"),
            "slow": counts.count("long"),
        }

    first, second = "short_refusal", "short_other"
    if uncertain or first not in observed:
        return result
    if not independent_wait:
        # No other delay was active. Its purported control reuses the baseline.
        # Classify the observed change, without asserting that a rival failed.
        if set(observed) == {first} and first in rapid:
            result["pattern"] = "refusal_without_alternative"
        if set(observed) == {first, "release_background"} and rapid == {"release_background"}:
            result["pattern"] = "background_without_alternative"
        return result
    if second not in observed:
        if first in rapid and set(observed) == {first}:
            result["next"] = second
        return result

    left, right = first in rapid, second in rapid
    if left or right:
        if "short_both" in observed and "short_both" not in rapid:
            return result
        pattern = "either_single" if left and right else "refusal_single" if left else "other_single"
    elif "short_both" in rapid:
        pattern = "joint_only"
    elif "short_both" not in observed:
        return result
    elif "release_background" in rapid:
        if "release_and_other" in observed and "release_and_other" not in rapid:
            return result
        pattern = "background"
    elif "release_background" in observed and "release_and_other" in rapid:
        pattern = "background_joint"
    else:
        return result
    result["pattern"] = pattern
    return result
