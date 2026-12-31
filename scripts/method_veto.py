"""R335. Check R334's single-pair parent suggestions against other callers."""

from scripts import path_evidence, path_priority

b = path_evidence.b
VALID = {"gap", "sides", "stable", "other"}
LIMITS = {"low": b.QUIET // 2, "main": b.QUIET, "high": 2 * b.QUIET}


def _match(edge, control, windows):
    """Retain both windows. The per-pair gap has its own independently measured median."""
    parent, child, op, state = control
    key = parent, child, op
    n, left, right, gap = zip(windows[0, key], windows[1, key], strict=True)
    growth = {
        name: (
            left[1] >= 2 * left[0]
            and b.change(left) > limit
            and b.change(gap) > limit
            and b.quiet(right)
        )
        for name, limit in LIMITS.items()
    }
    return {
        "edge": edge,
        "control": list(key),
        "state": state,
        "same": edge[2] == op,
        "n": list(n),
        "parent_us": list(left),
        "child_us": list(right),
        "gap_us": list(gap),
        "growth": growth,
    }


def decide(raw):
    """Evaluate every veto on the same eligible suggestions, before reading labels."""
    edges = path_evidence.panel(raw)["edges"]
    slow = [r[:3] for r in edges if r[3] == "gap"]
    advice = path_priority.suggest(
        {(a, c) for a, c, _ in slow},
        {(a, c) for a, c, _, state in edges if state == "stable"},
    )
    # R334 treats the endpoint pair as undirected. Only the observed direction
    # from the proposed service to a receiver supplies a testable parent claim.
    targets = [
        edge
        for edge in slow
        if advice["basis"] == "opposite" and edge[0] == advice["service"]
    ]
    windows = {
        (w, (a, c, op)): (n, left, right, gap)
        for w, a, c, op, n, left, right, gap, _ in raw["pairs"]
    }
    matched = [
        _match(edge, control, windows)
        for edge in targets
        for control in edges
        if control[3] in VALID and control[1] == edge[1] and control[0] != edge[0]
    ]
    same = [x for x in matched if x["same"]]
    if not targets:
        opportunity = "outside"
    elif not same:
        opportunity = "absent"
    elif all(x["state"] == "stable" for x in same):
        opportunity = "stable_only"
    else:
        opportunity = "other"
    return {
        **advice,
        "pool": bool(targets),
        "opportunity": opportunity,
        "veto": {
            "all": bool(targets),
            "exists": bool(same),
            "any": any(x["growth"]["main"] for x in matched),
            "same": any(x["growth"]["main"] for x in same),
            "low": any(x["growth"]["low"] for x in same),
            "high": any(x["growth"]["high"] for x in same),
        },
        "matched": matched,
    }
