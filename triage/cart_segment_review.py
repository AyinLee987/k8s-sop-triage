"""Prefix-only timing attribution in a serial AddItem experiment.

The input is one request's total and scalar measurements. The store includes
read, write and any unaccounted interval between them. All durations are
integer protocol milliseconds. No case catalogue, request identity or future
evidence is available here.
"""

from __future__ import annotations

from itertools import combinations
from math import comb

PHASES = ("caller", "read", "gap", "write")
SOURCES = ("store", "caller", "read", "write")


def _phase(op):
    # Knowing total turns "store" into another measurement of caller.
    return "caller" if op == "store" else op


def infer(total, history, *, adjacent=False):
    """All consistent supports, including simultaneous causes and zero.

    Only set adjacent with independent evidence that the cache intervals
    partition the entire store call. The scalar observations cannot establish
    this by themselves when a residual is left.
    """
    if (
        type(total) is not int
        or total < 0
        or type(adjacent) is not bool
        or not isinstance(history, (list, tuple))
        or len(history) > len(SOURCES)
    ):
        raise ValueError("invalid cart measurement")
    known = {"gap": 0} if adjacent else {}
    used = set()
    for item in history:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError("invalid cart observation")
        op, value = item
        if op not in SOURCES or op in used or type(value) is not int or not 0 <= value <= total:
            raise ValueError("invalid or repeated cart source")
        used.add(op)
        key = _phase(op)
        elapsed = total - value if op == "store" else value
        if known.setdefault(key, elapsed) != elapsed:
            raise ValueError("conflicting cart observations")
    residual = total - sum(known.values())
    missing = [p for p in PHASES if p not in known]
    if residual < 0 or (residual and not missing):
        raise ValueError("inconsistent cart total")
    # Stars and bars. Enumerate at most 15 distinct nonempty supports,
    # independent of the duration. Each positive component needs >= 1 tick.
    if residual:
        count = comb(residual + len(missing) - 1, len(missing) - 1)
        choices = (
            selected
            for size in range(1, min(residual, len(missing)) + 1)
            for selected in combinations(missing, size)
        )
    else:
        count, choices = 1, [()]
    possible = [[p for p in PHASES if known.get(p) or p in selected] for selected in choices]
    answer = None if count != 1 else {p: known.get(p, residual) for p in PHASES}
    # One unknown is determined by subtraction. If more than one is left,
    # even one residual tick might belong to either. A worst-case reply can
    # leave all residual ticks in the unmeasured parts until the final read.
    needed = len(missing) - 1 if residual else 0
    return {
        "assignments": count,
        "causes": possible,
        "answer_ms": answer,
        "reads_needed": needed,
        "informative": [s for s in SOURCES if needed and _phase(s) in missing],
    }


def at_dispatch(total, history, op, *, budget, adjacent=False):
    """Flag the first loss of a guarantee, before reading the requested value."""
    state = infer(total, history, adjacent=adjacent)
    if (
        type(budget) is not int
        or not len(history) < budget <= len(SOURCES)
        or op not in SOURCES
        or any(op == used for used, _ in history)
    ):
        raise ValueError("invalid cart query plan")
    left = budget - len(history)
    needed = state["reads_needed"]
    useful = op in state["informative"]
    lost = needed == left and not useful
    return {
        "step": len(history) + 1,
        "planned": op,
        "reads_left": left,
        "reads_needed": needed,
        "informative": useful,
        "already_resolved": not needed,
        "already_short": needed > left,
        "loses_guarantee": lost,
        "replacement": state["informative"][0] if lost else None,
    }
