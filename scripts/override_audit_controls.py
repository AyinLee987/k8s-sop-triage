"""R399. Compare review requests without awarding credit for hypothetical corrections."""

from collections import defaultdict
from fractions import Fraction
from math import comb, prod

from scripts.cue_timing_score import _flags


def _totals(decisions, good, wrong):
    """Pool both passes. A missing review contributes neither a keep nor a request."""
    kept = [k for k, pair in decisions.items() for x in pair if x is True]
    asked = [k for k, pair in decisions.items() for x in pair if x is False]
    return {
        "keep": len(kept),
        "request": len(asked),
        "missing": 2 * len(decisions) - len(kept) - len(asked),
        "disturb": sum(good[k] for k in asked),
        "miss": sum(not good[k] for k in kept),
        "wrong_keep": sum(k in wrong for k in kept),
        "wrong_request": sum(k in wrong for k in asked),
    }


def _random(audit, good, wrong, cases):
    # In each pass allocate a fixed number of requests across B and C together.
    slots = [pair for arm in audit.values() for pair in arm.values()]
    n = len(slots)
    if not n or any(None in pair for pair in slots):
        return None
    requests = [sum(not pair[i] for pair in slots) for i in range(2)]
    ask = Fraction(sum(requests), n)
    keep = 2 - ask

    def separate(m):
        # Each pass must reserve m requests for C and m non-requests for B.
        if any(r < m or n - r < m for r in requests):
            return Fraction(0)
        return prod(Fraction(comb(n - 2 * m, r - m), comb(n, r)) for r in requests)

    result = {
        "n": n,
        "requests": requests,
        "split": float(len(wrong) * separate(1)),
        "cases": float(sum(separate(len(keys)) for keys in cases.values())),
    }
    for arm, flags in good.items():
        passed = sum(flags.values())
        result[arm] = {
            "keep": float(len(flags) * keep),
            "request": float(len(flags) * ask),
            "missing": 0,
            "disturb": float(passed * ask),
            "miss": float((len(flags) - passed) * keep),
            "wrong_keep": float(len(wrong) * keep),
            "wrong_request": float(len(wrong) * ask),
        }
    return result


def controls(pages, labels, answers, actions, features):
    """Stable separation requires keeping both B reviews and requesting both C reviews."""
    policies = {
        name: {"B": {}, "C": {}}
        for name in ("audit", "keep", "block", "override", "start", "email", "first")
    }
    good = {"B": {}, "C": {}}
    cases = defaultdict(set)
    wrong = set()
    for k, page in pages.items():
        target = labels[page["case"]]
        last = page["last"]
        sent = last["dispatch"] == "send"
        if sent and last["service"] != target:
            wrong.add(k)
            cases[page["case"]].add(k)
        for arm, cue in (("B", page["real"]), ("C", page["swap"])):
            reply = answers[k][arm]
            if reply is None:
                for decisions in policies.values():
                    decisions[arm][k] = (None, None)
                continue
            good[arm][k] = _flags({**page, "cue": cue}, target, reply)["perfect"]
            pick = reply["pick"]
            first = features[k][arm]["first"]
            rules = {
                "keep": True,
                "block": False,
                "override": not sent or pick == last["service"],
                "start": pick == cue,
                "email": pick == "emailservice",
                "first": first is None or pick == first,
            }
            for rule, keep in rules.items():
                policies[rule][arm][k] = (keep, keep)
            pair = [actions[k][arm + i] for i in "12"]
            if any(a not in ("keep", "repeat", "hide_start", None) for a in pair):
                raise ValueError("invalid R399 action")
            policies["audit"][arm][k] = tuple(
                None if a is None else a == "keep" for a in pair
            )

    results = {}
    for name, decisions in policies.items():
        split = {
            k
            for k in wrong
            if decisions["B"][k] == (True, True) and decisions["C"][k] == (False, False)
        }
        results[name] = {arm: _totals(decisions[arm], good[arm], wrong) for arm in "BC"}
        results[name]["split"] = sorted(split)
        results[name]["cases"] = sorted(c for c, keys in cases.items() if keys <= split)
    return {
        "wrong": sorted(wrong),
        "rules": results,
        "random": _random(policies["audit"], good, wrong, cases),
    }
