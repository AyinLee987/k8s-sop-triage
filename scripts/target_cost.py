"""R338. Hypothetical replacement costs on the four R332 handoff groups."""

from collections import Counter

from triage.redecision import require

ARMS = ("A1", "B1", "A2", "B2")
OUTCOMES = ("hold", "agree", "uncovered", "gain", "loss", "still_wrong")


def _outcome(record, target, choice):
    current = record["service"]
    require(type(current) is str and current.strip())
    require(record["dispatch"] in ("send", "hold"))
    if record["dispatch"] == "hold":
        return "hold"
    if choice is None:
        return "uncovered"
    if choice == current:
        return "agree"
    if choice == target:
        return "gain"
    return "loss" if current == target else "still_wrong"


def _arm(rows, truth, choices, arm):
    cases = {key: [] for key in OUTCOMES}
    original = hits = held = 0
    for k in sorted(rows):
        record = rows[k][arm]
        current = record["service"]
        outcome = _outcome(record, truth[k], choices[k])
        cases[outcome].append(k)
        if outcome == "hold":
            held += current == truth[k]
            continue
        original += current == truth[k]
        final = current if choices[k] is None else choices[k]
        hits += final == truth[k]
    counts = {key: len(ids) for key, ids in cases.items()}
    send = len(rows) - counts["hold"]
    changed = counts["gain"] + counts["loss"] + counts["still_wrong"]
    require(send == counts["agree"] + counts["uncovered"] + changed)
    require(hits == original + counts["gain"] - counts["loss"])
    return {
        "n": len(rows),
        "send": send,
        "covered": send - counts["uncovered"],
        **counts,
        "changed": changed,
        "original_hits": original,
        "hits": hits,
        "hold_hits": held,
        "all_original_hits": original + held,
        "all_hits": hits + held,
    }, cases


def calculate(rows, truth, choices):
    """Hits use sends as denominator. Unique lists are unions, so may overlap."""
    require(rows and rows.keys() == truth.keys() == choices.keys())
    require(all(type(s) is str and s.strip() for s in truth.values()))
    require(all(s is None or (type(s) is str and s.strip()) for s in choices.values()))
    require(all(set(ARMS) <= entries.keys() for entries in rows.values()))
    arms = {}
    total = Counter()
    unique = {key: set() for key in OUTCOMES}
    for arm in ARMS:
        counts, cases = _arm(rows, truth, choices, arm)
        total.update(counts)
        arms[arm] = {
            **counts,
            "gain_cases": cases["gain"],
            "loss_cases": cases["loss"],
        }
        for key, ids in cases.items():
            unique[key].update(ids)
    unique["changed"] = unique["gain"] | unique["loss"] | unique["still_wrong"]
    unique["covered"] = unique["changed"] | unique["agree"]
    unique["send"] = unique["covered"] | unique["uncovered"]
    unique["both"] = unique["gain"] & unique["loss"]
    unique["services"] = {truth[k] for k in unique["gain"]}
    return {
        "arms": arms,
        "total": dict(total),
        "unique": {key: sorted(ids) for key, ids in unique.items()},
        "advance": not unique["loss"] and len(unique["services"]) >= 2,
    }
