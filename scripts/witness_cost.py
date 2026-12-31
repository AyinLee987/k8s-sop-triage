"""R339. Score release decisions without changing the proposed service."""

from collections import defaultdict
from fractions import Fraction
from math import prod

ARMS = ("A", "G", "S")
STATIC = ("keep", "stop", "both", "equal")


def _validate(cases, votes):
    if cases.keys() != votes.keys():
        raise ValueError("different ticket sets")
    for key, case in cases.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError("missing ticket key")
        if votes[key].keys() != set(ARMS) or any(
            value is not None and type(value) is not bool
            for value in votes[key].values()
        ):
            raise ValueError("expected one boolean or missing vote per arm")
        names = (case["target"], case["first"], case["final"], case["emitter"])
        if type(case["send"]) is not bool or any(
            not isinstance(name, str) or not name.strip() for name in names
        ):
            raise ValueError("invalid dispatch")
        for count in (case["errors"], 0 if case["hits"] is None else case["hits"]):
            if type(count) is not int or count < 0:
                raise ValueError("invalid observation count")


def _ticket(key):
    return key[:-1] if key.endswith(("T", "M")) else key


def _release(name, case, vote):
    if name in ARMS:
        return vote[name]
    if name == "keep":
        return True
    if name == "stop":
        return False
    both = (
        case["final"] == case["emitter"]
        and case["errors"] > 0
        and (case["hits"] or 0) > 0
    )
    return not (both and (name == "both" or case["errors"] == case["hits"]))


def _lottery(send, wrong, stopped):
    """Sample from all original sends, matching stop counts separately in T and M."""
    strata = defaultdict(set)
    for key in send:
        strata[key[len(_ticket(key)) :]].add(key)
    probabilities = {}
    for pool in strata.values():
        chance = Fraction(len(pool & stopped), len(pool))
        probabilities.update(dict.fromkeys(pool, chance))

    def unique(keys):
        # A ticket can have at most one eligible entry per independent stratum.
        misses = defaultdict(list)
        for key in keys:
            misses[_ticket(key)].append(1 - probabilities[key])
        return float(sum(1 - prod(values) for values in misses.values()))

    return {
        "caught": float(sum(probabilities[k] for k in wrong)),
        "blocked": float(sum(probabilities[k] for k in send - wrong)),
        "unique_caught": unique(wrong),
        "unique_blocked": unique(send - wrong),
    }


def _method(name, cases, votes, send, wrong, hold, correct):
    choices = {k: _release(name, case, votes[k]) for k, case in cases.items()}
    yes = {k for k, v in choices.items() if v is True}
    no = {k for k, v in choices.items() if v is False}
    missing = cases.keys() - yes - no
    caught = wrong & no
    blocked = send & correct & no
    return {
        "caught": len(caught),
        "missed": len(wrong & yes),
        "blocked": len(blocked),
        "kept": len(send & correct & yes),
        "missing": len(missing),
        "send_missing": len(send & missing),
        "hold_right": len(hold & yes & correct),
        "hold_wrong": len((hold & yes) - correct),
        "hold_kept": len(hold & no),
        "hold_missing": len(hold & missing),
        "caught_keys": sorted(caught),
        "blocked_keys": sorted(blocked),
        "caught_cases": sorted({_ticket(k) for k in caught}),
        "blocked_cases": sorted({_ticket(k) for k in blocked}),
        "random": _lottery(send, wrong, caught | blocked),
    }


def _gate(methods):
    special = methods["S"]

    def beats(other):
        return (
            set(special["caught_keys"]) > set(other["caught_keys"])
            and special["blocked"] <= other["blocked"]
        )

    complete = not any(methods[name]["missing"] for name in ARMS)
    a, g = beats(methods["A"]), beats(methods["G"])
    dominators = [
        name
        for name in STATIC
        if methods[name]["caught"] >= special["caught"]
        and methods[name]["blocked"] <= special["blocked"]
    ]
    return {
        "complete": complete,
        "vs_A": a,
        "vs_G": g,
        "dominators": dominators,
        "model_passed": complete and a and g,
        "passed": complete and a and g and not dominators,
    }


def calculate(cases, votes):
    """Primary cost is on original sends. Releases of original holds are hypothetical."""
    _validate(cases, votes)
    send = {k for k, x in cases.items() if x["send"]}
    correct = {k for k, x in cases.items() if x["final"] == x["target"]}
    wrong = send - correct
    hold = cases.keys() - send
    methods = {
        name: _method(name, cases, votes, send, wrong, hold, correct)
        for name in (*ARMS, *STATIC)
    }
    return {
        "n": len(cases),
        "send": len(send),
        "wrong": len(wrong),
        "right": len(send & correct),
        "hold": len(hold),
        "methods": methods,
        "gate": _gate(methods),
    }
