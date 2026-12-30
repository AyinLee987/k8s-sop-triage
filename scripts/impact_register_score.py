"""R281. Score logged target selection separately from downstream alignment."""

from __future__ import annotations

from collections import Counter

from scripts import impact_feedback_score as prior
from scripts import impact_register as q

h, need = q.h, q.need
DOC = prior.DOC.with_name("IMPACT_REGISTER.json")
DIGEST = "b985bd290ebe189c9457929e46c1c4bd74f92e1a786c701548390b5be76319ca"
PATHS = ("plain", "natural", "correct", "flipped")


def intended(slot):
    need(slot.endswith(("_old", "_added")))
    return "yes" if slot.endswith("_added") else "no"


def opposite(value):
    need(value in q.VALUES)
    return "no" if value == "yes" else "yes"


def designs():
    refs = q.availability()
    one = q.design(set(refs.values()), ("entry",), q.SEED)
    two = q.design(refs, q.ARMS, q.SEED + 1)
    return refs, one, two


def register(rows, jobs):
    need(jobs.keys() == rows.keys())
    readings = {}
    counts = Counter()
    for j, (k, _, rep) in jobs.items():
        marks = rows[j]["marks"]
        need(bool(rows[j]["issue"]) == (marks is None))
        value = marks["value"] if marks else "missing"
        need(value in (*q.VALUES, "missing", "unclear"))
        if value in q.VALUES:
            counts["correct" if value == intended(k) else "wrong"] += 1
            counts["explicit" if marks["explicit"] else "unanchored"] += 1
        else:
            counts[value] += 1
        readings[k, rep] = value
    return readings, dict(counts)


def paths(slot, choice):
    expected = intended(slot)
    return {
        "plain": "plain",
        "natural": choice if choice in q.VALUES else None,
        "correct": expected,
        "flipped": opposite(expected),
    }


def assess(entry, observed, corrected, desired, actual):
    """A counterfactual rescue requires an erroneous real entry and an observed mistake."""
    if entry not in q.VALUES:
        return "entry_" + entry
    if observed == "missing":
        return "review_missing"
    if entry == actual:
        need(observed == corrected)
        if observed == desired:
            return "aligned"
        return "review_" + observed
    if observed == desired:
        return "entry_wrong_downstream_ok"
    if corrected == "missing":
        return "repair_missing"
    return "repair_worked" if corrected == desired else "repair_insufficient"


def tables(rows, refs, jobs, readings):
    need(jobs.keys() == rows.keys())
    groups = prior.before.groups()
    slots = [item for members in groups.values() for item in members]
    out = {}
    for j, (slot, arm, rep) in jobs.items():
        k, mode = slot.rsplit("_", 1)
        indices = sorted(i for name, i in slots if name == k)
        marks = rows[j]["marks"]
        need(bool(rows[j]["issue"]) == (marks is None))
        if marks is not None:
            need([v[0] for v in marks["evidence"]] == indices)
            terms = {i: prior.before.state([a, b]) for i, a, b in marks["evidence"]}
        else:
            terms = dict.fromkeys(indices, "missing")
        for path, selection in paths(slot, readings[refs[slot], rep]).items():
            if selection == arm or (selection is None and arm == "plain"):
                for i, v in terms.items():
                    loc = mode, path, rep, k, i
                    need(loc not in out)
                    out[loc] = "missing" if selection is None else v
    need(len(out) == 34 * 2 * len(PATHS))
    return out


def outcome(groups, items, table):
    for arm in PATHS:
        views = {"old": prior.assigned(table, items, arm, "old")}
        if groups in (*prior.SITES, "advertising"):
            views["added"] = prior.assigned(table, items, arm, "added")
        if groups in prior.SITES:
            views["pair"] = prior.paired(
                views["old"]["paired"], views["added"]["paired"]
            )
        yield arm, views


def attribution(data, refs, readings, items):
    counts = {}
    for mode, desired in (("old", "outside"), ("added", "current")):
        audit = Counter()
        contrasts = Counter()
        for k, i in items:
            slot = k + "_" + mode
            for r in (1, 2):
                natural = data[mode, "natural", r, k, i]
                correct = data[mode, "correct", r, k, i]
                flipped = data[mode, "flipped", r, k, i]
                audit[
                    assess(
                        readings[refs[slot], r],
                        natural,
                        correct,
                        desired,
                        intended(slot),
                    )
                ] += 1
                contrasts[correct + "/" + flipped] += 1
        counts[mode] = {"steps": dict(audit), "correct_flipped": dict(contrasts)}
    return counts


def score(panels):
    refs, one, two = designs()
    readings, summary = register(panels["entry"], one)
    data = tables(panels["review"], refs, two, readings)
    groupings = prior.before.groups()
    return {
        "entry": summary,
        "groups": {g: dict(outcome(g, items, data)) for g, items in groupings.items()},
        "attribution": {
            g: attribution(data, refs, readings, groupings[g]) for g in prior.SITES
        },
        "issues": {
            k: dict(Counter(v["issue"] for v in rows.values()))
            for k, rows in panels.items()
        },
    }


def recover(root):
    panels = q.execute(root)
    refs, one, two = designs()
    choices, _ = register(panels["entry"], one)
    calls = {
        j: panels["review"][j]
        for j, (slot, a, r) in two.items()
        if choices[refs[slot], r] == a
    }
    folder = root / "register281a"
    usage = {
        k: prior.before.costs.costs(folder / k, rows) for k, rows in panels.items()
    }
    usage["selected"] = {
        "n": len(calls),
        **prior.before.costs.costs(folder / "review", calls),
    }
    return {"panels": panels, "score": score(panels), "usage": usage}


def check():
    obj = h.get(DOC)
    need(h.digest(obj) == DIGEST and obj["score"] == score(obj["panels"]))
    return obj
