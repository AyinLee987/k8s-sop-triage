"""Recommend a local review order from completed groups alone. No grading, token estimates or dispatch."""

from __future__ import annotations

POLICIES = ("blind", "uniform", "breadth", "depth", "format_first", "tool_first")
CONTROLLED = (*POLICIES, "blind_depth", "blind_uniform")
_BLIND = ("blind", "blind_depth", "blind_uniform")
_FINAL = frozenset({"none", "tools"})
_SUPPORTED = _FINAL | {"syntax", "nonfinal"}


def _check(history):
    if not (
        type(history) is tuple
        and 1 <= len(history) <= 3
        and all(type(g) is str and g in _SUPPORTED for g in history)
    ):
        raise ValueError("incomplete review history")


def choices(histories, policy):
    """Indices tied for the next investigation. The caller owns the batch budget.

    Blind controls ignore group when assigning the next investigation.
    The other policies retire a case after its first 'none'.
    """
    if policy not in CONTROLLED or type(histories) is not tuple or not histories:
        raise ValueError("unsupported review request")
    priorities = {}
    for i, history in enumerate(histories):
        _check(history)
        n = len(history)
        if n == 3 or (policy not in _BLIND and "none" in history):
            continue
        # Prioritize the remaining gap. Once any final report is available
        # we need not spend another attempt just to get parseable output.
        usable = policy not in _BLIND and any(g in _FINAL for g in history)
        if policy in ("uniform", "blind_uniform"):
            key = (0, 0)
        elif policy == "format_first":
            key = (int(usable), n)
        elif policy == "tool_first":
            key = (int(not usable), n)
        else:
            key = (0, -n if policy in ("depth", "blind_depth") else n)
        priorities[i] = key
    best = min(priorities.values(), default=None)
    return tuple(i for i, p in priorities.items() if p == best)


def selected(history, *, prefer_final=False):
    """Index of a whole original answer. No attempt to merge, edit or validate its claims."""
    _check(history)
    if type(prefer_final) is not bool:
        raise ValueError("invalid fallback")
    if "none" in history:
        return history.index("none")
    if prefer_final:
        return next((i for i, g in enumerate(history) if g in _FINAL), 0)
    return 0
