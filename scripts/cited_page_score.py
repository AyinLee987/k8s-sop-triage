"""R357. Four independent reads per arm, with a separate replication gate."""

from collections import Counter

FIRST = ("E", "L")
FULL = (*FIRST, "A", "B", "C", "D")


def _arm(row, name, target):
    runs = []
    counts = Counter()
    for i in range(1, 5):
        choice = row[f"{name}{i}"]
        if choice is None:
            runs.append(None)
            continue
        if not isinstance(choice, list) or any(
            not isinstance(s, str) or not s.strip() for s in choice
        ):
            raise ValueError("expected a list of service names")
        services = set(choice)
        extras = sorted(services - {target})
        counts.update(extras)
        runs.append(
            {
                "hit": target in services,
                "exact": services == {target},
                "empty": not services,
                "extras": extras,
            }
        )
    return {
        "hit": sum(x["hit"] for x in runs if x is not None),
        "exact": sum(x["exact"] for x in runs if x is not None),
        "empty": sum(x["empty"] for x in runs if x is not None),
        "invalid": runs.count(None),
        "extras": sum(counts.values()),
        "frequency": dict(sorted(counts.items())),
        "stable": sorted(s for s, n in counts.items() if n >= 3),
        "runs": runs,
    }


def _contrast(left, right, *, baseline=False):
    delta = {k: left[k] - right[k] for k in ("hit", "exact", "empty", "extras")}
    added = sorted(set(left["stable"]) - set(right["stable"]))
    valid = left["invalid"] == right["invalid"] == 0
    test = (
        left["exact"] >= 3 and right["exact"] <= 1
        if baseline
        else delta["exact"] >= 2 and not added
    )
    return {
        **delta,
        "new_stable": added,
        "removed_stable": sorted(set(right["stable"]) - set(left["stable"])),
        "passed": valid and test,
    }


def evaluate(picks, targets):
    """Calculate L−E, A−B and D−C. Count extras once per service per read."""
    if picks.keys() != targets.keys() or not picks:
        raise ValueError("expected matching nonempty case sets")
    names = FULL if any("A1" in row for row in picks.values()) else FIRST
    slots = {f"{name}{i}" for name in names for i in range(1, 5)}
    full = names == FULL
    cases = {}
    for key in sorted(picks):
        row, target = picks[key], targets[key]
        if row.keys() != slots or not isinstance(target, str) or not target.strip():
            raise ValueError("expected a target and all slots for the same stage")
        arms = {a: _arm(row, a, target) for a in names}
        cases[key] = {
            "arms": arms,
            "baseline": _contrast(arms["L"], arms["E"], baseline=True),
            "add": _contrast(arms["A"], arms["B"]) if full else None,
            "remove": _contrast(arms["D"], arms["C"]) if full else None,
        }
    proceed = len(cases) == 2 and all(c["baseline"]["passed"] for c in cases.values())
    return {
        "stage": 2 if full else 1,
        "cases": cases,
        "proceed": proceed,
        "advance": proceed
        and full
        and all(c["add"]["passed"] and c["remove"]["passed"] for c in cases.values()),
    }
