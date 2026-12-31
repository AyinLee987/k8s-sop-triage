"""R333 supplementary diagnostics. Reuse service quotas, randomize only within service."""

from collections import Counter
from fractions import Fraction
from math import prod

from scripts import dispatch_archive as a


def within(rows, sources, method):
    groups = {}
    chances = {}
    for r, stats in sources.items():
        sent = {
            k: recs[r]["service"]
            for k, recs in rows.items()
            if recs[r]["dispatch"] == "send"
        }
        selected = stats["methods"][method]["selected"]
        a.need(len(sent) == stats["send"] and len(set(selected)) == len(selected))
        a.need(set(selected) <= sent.keys())
        sizes = Counter(sent.values())
        slots = Counter(sent[k] for k in selected)
        wrong = stats["wrong_cases"]
        a.need(set(wrong) <= sent.keys())
        chances[r] = {k: Fraction(slots[sent[k]], sizes[sent[k]]) for k in wrong}
        groups[r] = {
            "expected": float(sum(chances[r].values())),
            "strata": {
                name: {
                    "n": sizes[name],
                    "selected": slots[name],
                    "wrong": sum(sent[k] == name for k in wrong),
                    "caught": sum(sent[k] == name and k in selected for k in wrong),
                }
                for name in sorted(sizes)
            },
        }

    def stage(origins):
        tickets = {k for r in origins for k in chances[r]}
        joint = sum(
            1 - prod(1 - chances[r].get(k, 0) for r in origins) for k in tickets
        )
        return {
            "expected_visits": float(sum(sum(chances[r].values()) for r in origins)),
            "expected_tickets": float(joint),
        }

    return {
        "sources": groups,
        "first": stage(a.ORIGINS[:1]),
        "later": stage(a.ORIGINS[1:]),
    }
