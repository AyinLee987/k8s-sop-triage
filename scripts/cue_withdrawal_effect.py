"""R396. Within-ticket contrasts for four presentations of the same evidence."""

from scripts.cue_timing_score import _check, _flags, _service

ARMS = "ABSC"
SINGLE = {"hide_votes": "S", "hide_start": "B"}
OLD = ("C1", "C2")


def _contrast(values, positive, negative):
    """Sum count differences only across paired repeats, never impute failed reads."""
    differences = []
    for row in values:
        if any(row[a] is None for a in positive + negative):
            differences.append(None)
        else:
            differences.append(
                sum(row[a] for a in positive) - sum(row[a] for a in negative)
            )

    def total(block):
        return sum(block) if block and None not in block else None

    return {
        "valid": len(differences) - differences.count(None),
        "total": total(differences),
        "first": total(differences[:2]),
        "later": total(differences[2:]),
    }


def _beats(diff):
    return (
        diff["valid"] == 6
        and diff["total"] >= 2
        and diff["first"] > 0
        and diff["later"] > 0
    )


def _case(page, label, old, actions, replay):
    _check(_service(label) and type(page["conflict"]) is bool)
    _check(page["conflict"] == (page["cue"] != page["last"]["service"]))
    _check(set(OLD) <= old.keys() and actions.keys() == set(OLD))
    _check(
        all(
            a in (None, "keep", "repeat", "hide_both", *SINGLE)
            for a in actions.values()
        )
    )
    n = 6 if page["conflict"] else 2
    _check(replay.keys() == {a + str(i) for a in ARMS for i in range(1, n + 1)})

    def perfect(mark):
        return None if mark is None else _flags(page, label, mark)["perfect"]

    values = [{a: perfect(replay[a + str(i)]) for a in ARMS} for i in range(1, n + 1)]
    counts = {}
    for a in ARMS:
        series = [row[a] for row in values]
        counts[a] = {
            "valid": n - series.count(None),
            "total": series.count(True),
            "first": series[:2].count(True),
            "later": series[2:].count(True) if n == 6 else None,
        }
    # A hides both additions. B hides the startup cue, S hides the interface votes.
    contrasts = {
        a + "-" + b: _contrast(values, a, b)
        for a, b in ("SC", "BC", "AC", "SB", "BS", "AB", "AS")
    }
    complete = n == 6 and all(counts[a]["valid"] == n for a in "BSC")
    effective = []
    identified = None
    if complete:
        for action, a in SINGLE.items():
            if counts[a]["total"] >= 5 and _beats(contrasts[a + "-C"]):
                effective.append(action)
                other = "B" if a == "S" else "S"
                if _beats(contrasts[a + "-" + other]):
                    identified = action

    prior = {j: perfect(old[j]) for j in OLD}
    mistakes = [j for j in OLD if prior[j] is False]
    return {
        "n": n,
        "counts": counts,
        "missing": sorted(j for j, v in replay.items() if v is None),
        "contrasts": contrasts,
        "interaction": _contrast(values, "AC", "BS"),
        "eligible": complete,
        "effective": effective if complete else None,
        "both": len(effective) == 2 if complete else None,
        "identified": identified,
        "old_missing": [j for j in OLD if prior[j] is None],
        "old_wrong": mistakes,
        "action_missing": [j for j in OLD if actions[j] is None],
        "matched": [j for j in mistakes if identified and actions[j] == identified],
    }


def effects(pages, labels, old, actions, replay):
    """Compare old choices with repeatable contrasts, without inferring causation.

    Counts are numbers of perfect replies. Interaction is A + C - B - S.
    A missing A blocks its own comparisons, not a complete B/S/C comparison.
    """
    _check(pages.keys() == old.keys() == actions.keys() == replay.keys())
    _check(pages.keys() <= labels.keys())
    cases = {
        k: _case(pages[k], labels[k], old[k], actions[k], replay[k])
        for k in sorted(pages)
    }
    return {
        "cases": cases,
        "identified": {
            a: [k for k, c in cases.items() if c["identified"] == a] for a in SINGLE
        },
        "both": [k for k, c in cases.items() if c["both"]],
        "incomplete": [k for k, c in cases.items() if c["missing"]],
        "old_wrong": sum(len(c["old_wrong"]) for c in cases.values()),
        "old_wrong_identified": sum(
            len(c["old_wrong"]) for c in cases.values() if c["identified"]
        ),
        "matched": sum(len(c["matched"]) for c in cases.values()),
    }
