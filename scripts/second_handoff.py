"""R323. Lock first-copy decisions and requests for an optional second opinion."""

from scripts import handoff_acceptance as a
from scripts import handoff_changes as history

need, h = a.need, a.h
NAMES = ("keep", "all", "P", "agree", "demand", "one")
ARMS = history.holmes.trial.ARMS
DIGEST = "cdb18254408778ceca6eeaa52dbec15bc8e8e14ebaa0a744832fc39b182d7af2"


def before_second(old, first):
    """Only this function determines whether to spend a second call."""
    keep = a.decide(old, first, None, [], None)["P"]
    x, y = map(a.mapping, (old, first))
    diff = (
        None
        if x is None or y is None
        else sum(x.get(k) != y.get(k) for k in x.keys() | y.keys())
    )
    demand = not keep
    return {
        "pass": keep,
        "difference": diff,
        "ask": demand,
        "one": demand and diff == 1,
    }


def choice(old, first, second):
    decision = before_second(old, first)
    accepted = a.decide(old, first, second, [], None)
    need(accepted["P"] == decision["pass"] and accepted["all"])
    both = a.mapping(first)
    same = both is not None and both == a.mapping(second)
    need(accepted["agree"] == (same and a.mapping(old) is not None))
    # The second draft can only authorize use of the first. It cannot replace it.
    take = {
        "keep": False,
        "all": True,
        "P": decision["pass"],
        "agree": accepted["agree"],
        "demand": decision["pass"] or (decision["ask"] and accepted["agree"]),
        "one": decision["pass"] or (decision["one"] and accepted["agree"]),
    }
    return {**decision, "same": same, "take": take}


def read():
    saved = h.get(history.DOC)
    need(h.digest(saved) == history.DIGEST)
    rows = saved["roots311"]
    info = {tuple(row["job"]): row["roots"] for row in rows}
    cases = history.holmes.roster()
    expected = {(k, "O", 1) for k in cases} | {
        (k, s, r) for k in cases for s in ARMS for r in (1, 2)
    }
    need(info.keys() == expected and len(info) == len(rows) == 75)
    return cases, info


def select():
    cases, info = read()
    out = {}
    for arm in ARMS:
        out[arm] = {}
        for case in cases:
            old = info[case, "O", 1]
            options = [info[case, arm, r] for r in (1, 2)]
            decisions = [choice(old, v, options[1 - j]) for j, v in enumerate(options)]
            out[arm][case] = {
                "readable": a.mapping(old) is not None,
                "orders": decisions,
            }
    return out


def checked():
    decisions = select()
    need(h.digest(decisions) == DIGEST)
    return decisions
