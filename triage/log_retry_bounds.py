"""Bounds on a changed query applied to the exact same log rows before the display limit.

Treat opaque expressions as Boolean tests, reusing results only for identical
expressions. Never compile or run a user-supplied filter. For simple literal
alternatives, also respect substring containment under case-insensitive search.
"""

from __future__ import annotations

import re
from itertools import product

from triage import log_stages
from triage.log_time import NS, timestamp_ns

_WORD = re.compile(r"[a-zA-Z0-9 _:/=-]{1,64}")
_QUOTED_WORD = re.compile(r'[a-zA-Z0-9 _:/="-]{1,64}')


def _literals(pattern, *, quoted=False):
    parts = pattern.split("|")
    word = _QUOTED_WORD if quoted else _WORD
    if len(parts) <= 16 and all(word.fullmatch(s) for s in parts):
        return tuple(s.lower() for s in parts)
    return None


def _possible(words, hits):
    # A positive disjunction needs at least one witness containing no forbidden
    # substring. Join such witnesses with a character outside the alphabet.
    forbidden = [
        word for choices, hit in zip(words, hits, strict=True) if not hit and choices for word in choices
    ]
    return all(
        any(not any(bad in word for bad in forbidden) for word in choices)
        for choices, hit in zip(words, hits, strict=True)
        if hit and choices
    )


def _clock(previous, current):
    if not current["start_time"]:
        return "unbounded"
    if not previous["start_time"]:
        return "added"
    old = previous["start_time"], previous["end_time"]
    new = current["start_time"], current["end_time"]
    if not old[1] or not new[1]:
        return "moving"
    a, b, c, d = (timestamp_ns(s) for s in (*old, *new))
    # Same tool and precision mode on both sides. Do not infer a strict expansion
    # from fractional endpoints: upstream and fixed-ms-v1 round differently.
    if min(a, c) < NS:
        return "unknown"
    if old == new:
        return "same"
    if any(t % NS for t in (a, b, c, d)):
        return "unknown"
    if a <= c <= d <= b:
        return "contained"
    return "extends"


def assess(previous, current, *, total, matched, excluded):
    """Explain a counterfactual, without predicting the contents of a later snapshot."""
    if not (log_stages._scope(previous) and log_stages._scope(current)) or (
        previous["pod_name"] != current["pod_name"]
        or any(type(n) is not int for n in (total, matched, excluded))
        or not 0 <= excluded <= matched <= total
    ):
        raise ValueError("incomparable log queries or invalid counters")
    inc, exc = previous["filter"], previous["exclude_filter"]
    new_inc, new_exc = current["filter"], current["exclude_filter"]
    clock = _clock(previous, current)
    # Each row belongs to exactly one of these buckets. No timing assumption
    # may exclude a previously untested line: it can have no container timestamp.
    sizes = total - matched, excluded, matched - excluded
    if sizes[2] and not previous["start_time"]:
        raise ValueError("nonempty previous result")
    patterns = tuple(dict.fromkeys(v for v in (inc, exc, new_inc, new_exc) if v))
    words = tuple(map(_literals, patterns))
    outcomes = [set(), set(), set()]
    for hits in product((False, True), repeat=len(patterns)):
        if not _possible(words, hits):
            continue
        state = dict(zip(patterns, hits, strict=True))
        bucket = 0 if not state.get(inc, True) else 1 if state.get(exc, False) else 2
        if not sizes[bucket]:
            continue
        if not state.get(new_inc, True) or state.get(new_exc, False):
            outcomes[bucket].add(0)
        elif clock == "unbounded":
            outcomes[bucket].add(1)
        elif bucket == 2 and clock in ("same", "contained"):
            outcomes[bucket].add(0)
        else:
            outcomes[bucket].update((0, 1))
    lo = hi = 0
    for size, possible in zip(sizes, outcomes, strict=True):
        if size:
            if not possible:
                raise ValueError("unreachable prior counts")
            lo += size * min(possible)
            hi += size * max(possible)
    return {
        "bounds": [lo, hi],
        "clock": clock,
        "opaque": None in words,
    }


def estimate(previous, current, *, total, matched, excluded):
    """Return [min, max] eligible rows, ignoring any limit on displayed rows."""
    return assess(previous, current, total=total, matched=matched, excluded=excluded)["bounds"]
