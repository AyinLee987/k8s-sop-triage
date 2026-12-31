"""R356. Compare repeated service choices, keeping corrections and losses separate."""

ARMS = ("C", "E", "L")
SLOTS = tuple(a + i for a in ARMS for i in ("1", "2"))


def _choice(value):
    if value is None:
        return None
    if not isinstance(value, list) or any(
        not isinstance(s, str) or not s.strip() for s in value
    ):
        raise ValueError("expected a service list or missing answer")
    return frozenset(value)


def _arm(rows, truth, arm):
    empty, invalid, disagree, exact = [], [], [], []
    for k, row in rows.items():
        a, b = row[arm]
        for i, choice in enumerate((a, b), 1):
            if choice is None:
                invalid.append([k, arm + str(i)])
            elif not choice:
                empty.append([k, arm + str(i)])
        if a is not None and b is not None:
            if a != b:
                disagree.append(k)
            elif a == truth[k].keys():
                exact.append(k)
    return {
        "n": len(rows),
        "answers": 2 * len(rows),
        "empty": len(empty),
        "empty_items": empty,
        "invalid": len(invalid),
        "invalid_items": invalid,
        "disagree": len(disagree),
        "disagree_cases": disagree,
        "exact": len(exact),
        "exact_cases": exact,
    }


def _event(items):
    # Only a stable end reversal counts. A split end is still a valid opportunity.
    changed = [[k, s] for k, s, flips in items if flips == 2]
    return {
        "n": len(items),
        "items": [[k, s] for k, s, _ in items],
        "count": len(changed),
        "changed": changed,
        "cases": sorted({k for k, _ in changed}),
        "split": [[k, s] for k, s, flips in items if flips == 1],
        "rate": len(changed) / len(items) if items else None,
    }


def _pair(rows, truth, start, end):
    """Extra-service universe is the observed union for this case and comparison."""
    events = {
        name: {"lost": [], "found": []}
        for name in ("network", "other", "true", "extra")
    }
    missing = []
    for k, row in rows.items():
        before = [x for arm in start for x in row[arm]]
        after = row[end]
        if None in before or None in after:
            missing.append(k)
            continue
        for s in sorted(set(truth[k]).union(*before, *after)):
            state = s in before[0]
            if any((s in choice) != state for choice in before):
                continue
            direction = "lost" if state else "found"
            flips = sum((s in choice) != state for choice in after)
            if s in truth[k]:
                role = "network" if truth[k][s] == "network" else "other"
                events["true"][direction].append((k, s, flips))
            else:
                role = "extra"
            events[role][direction].append((k, s, flips))
    return {
        "unpaired": missing,
        **{
            name: {key: _event(values) for key, values in directions.items()}
            for name, directions in events.items()
        },
    }


def evaluate(picks, truth):
    """Empty lists are valid abstentions. None excludes that comparison for that case."""
    if picks.keys() != truth.keys() or any(
        row.keys() != set(SLOTS) for row in picks.values()
    ):
        raise ValueError("expected matched cases and six answer slots")
    rows = {
        k: {arm: tuple(_choice(picks[k][arm + i]) for i in ("1", "2")) for arm in ARMS}
        for k in sorted(picks)
    }
    pairs = {
        a + "_" + b: _pair(rows, truth, a, b)
        for a, b in (("E", "L"), ("C", "E"), ("CE", "L"))
    }
    new = pairs["E_L"]["network"]["lost"]
    ref = pairs["C_E"]["network"]["lost"]
    confirmed = pairs["CE_L"]["network"]["lost"]
    gate = {
        "two_cases": len(new["cases"]) >= 2,
        "confirmed": len(confirmed["cases"]) >= 2,
        "above": new["n"] > 0
        and ref["n"] > 0
        and new["count"] * ref["n"] > ref["count"] * new["n"],
    }
    return {
        "arms": {a: _arm(rows, truth, a) for a in ARMS},
        "pairs": pairs,
        "gate": gate,
        "advance": all(gate.values()),
    }
