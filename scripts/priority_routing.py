"""R310. Estimate paired value under the same review counts in each question."""

from __future__ import annotations

from collections import Counter, defaultdict
from fractions import Fraction
from itertools import combinations
from math import comb

from scripts import handoff_incident_weight as w
from scripts import harness_session as h
from scripts import priority_visibility as visibility
from triage.redecision import require

DOC = w.DOC.with_name("PRIORITY_ROUTING.json")
DIGEST = "11836b379381125d88daaaad0623c9a1cc57da0b44c6e9fa7256307f5c1d1c1b"


def describe(hist, observed):
    total = sum(hist.values())
    require(total > 0 and hist[observed] > 0)
    return {
        "total": total,
        "expected": str(Fraction(sum(s * n for s, n in hist.items()), total)),
        "at_least": sum(n for s, n in hist.items() if s >= observed),
    }


def conditional(values, selected):
    """Enumerate subsets per incident and convolve outcome counts, including negative changes."""
    require(selected <= values.keys())
    groups = defaultdict(list)
    for k in values:
        groups[k.split("-")[0]].append(k)
    hist = Counter({0: 1})
    for names in groups.values():
        require(len(names) == 3)
        possibilities = Counter(
            sum(values[k] for k in subset)
            for subset in combinations(names, len(set(names) & selected))
        )
        updated = Counter()
        for s, freq in hist.items():
            for value, n in possibilities.items():
                updated[s + value] += freq * n
        hist = updated
    return describe(hist, sum(values[k] for k in selected))


def unconditional(values, selected):
    require(selected <= values.keys() and set(values.values()) <= {0, 1})
    n, total, draw = sum(values.values()), len(values), len(selected)
    counts = Counter(
        {i: comb(n, i) * comb(total - n, draw - i) for i in range(min(draw, n) + 1)}
    )
    return describe(counts, sum(values[k] for k in selected))


def use(options, selected):
    require(selected <= options.keys())
    changes = {
        k: int(v["new"]["single"]) - int(v["old"]["single"]) for k, v in options.items()
    }
    restored = {
        k: int(v["restore_pending"]) - int(v["old"]["single"])
        for k, v in options.items()
    }
    acted = [options[k] for k in selected]
    gains = [k for k in sorted(selected) if changes[k] > 0]
    old = sum(r["old"]["single"] for r in options.values())
    return {
        "old": old,
        "now": old + sum(changes[k] for k in selected),
        "gains": gains,
        "losses": [k for k in sorted(selected) if changes[k] < 0],
        "questions": len({k.split("-")[0] for k in gains}),
        "with_pending": old + sum(restored[k] for k in selected),
        "eligible": sum(r["eligible"] for r in acted),
        "review_calls": [sum(r["pass"][i]["calls"] for r in acted) for i in (0, 1)],
        "manual": [sum(r["pass"][i]["manual"] for r in acted) for i in (0, 1)],
        "true_removed": sum(r["items"][1] for r in acted),
        "unknown_removed": sum(r["items"][2] for r in acted),
        "conditional_delta": conditional(changes, selected),
        "conditional_restored_delta": conditional(restored, selected),
    }


def entries(rows, arms, selected):
    failed = {k: int(not r["passed"]) for k, r in rows.items()}
    hits = sum(failed[k] for k in selected)
    return {
        "selected": sorted(selected),
        "unpassed": hits,
        "passed": len(selected) - hits,
        "missed": sum(failed.values()) - hits,
        "matched": conditional(failed, selected),
        "global": unconditional(failed, selected),
        **{key: use(options, selected) for key, options in arms.items()},
    }


def recover():
    archive = visibility.verified()
    rows = archive["cases"]
    routes = {
        p: {k for k, r in rows.items() if r["actions"][p] != "skip"}
        for p in visibility.POLICIES
    }
    routes.update(
        first_alert={k for k, r in rows.items() if r["trigger"]},
        none=set(),
        all=set(rows),
    )
    original = w.source()
    result = h.get(w.DOC)
    require(h.digest(result) == w.DIGEST and h.digest(original) == result["input_sha"])
    require(
        w.evaluate(original) == {k: v for k, v in result.items() if k != "input_sha"}
    )
    slots = {k: r for k, r in original.items() if r["source"] in ("formal", "pilot")}
    require(
        rows.keys() == slots.keys()
        and all(r["case"] == k.split("-")[0] for k, r in slots.items())
    )
    arms = {
        arm: {k: w.paper(r, arm) for k, r in slots.items()}
        for arm in ("blind", "verify")
    }
    return {
        "visibility": visibility.DIGEST,
        "review": w.DIGEST,
        "routes": {
            name: entries(rows, arms, selected) for name, selected in routes.items()
        },
    }


def verified():
    result = h.get(DOC)
    require(
        h.digest(result) == DIGEST
        and result["visibility"] == visibility.DIGEST
        and result["review"] == w.DIGEST
    )
    return result["routes"]


if __name__ == "__main__":
    require(h.digest(recover()) == DIGEST)
    print(verified()["repeated"])
