"""Offline scoring of frozen secondary-item actions under partial labels.

Labels and actions are supplied by the caller. No report text, binding logic
or incident-level pass scores enter this calculation.
"""

from collections import Counter
from math import fsum

_ARMS = ("base", "scope", "path", "original", "all", "rule")
_CONTROLS = ("scope", "base", "rule")


def _index(labels, rows):
    for (case, author), items in labels.items():
        if not all(isinstance(k, str) and k for k in (case, author)) or not items:
            raise ValueError("expected a named report with triggered secondary items")
        for i, label in items.items():
            if (
                type(i) is not int
                or i < 1
                or (label is not None and type(label) is not bool)
            ):
                raise ValueError("invalid item or secondary label")
    actions = {}
    for row in rows:
        report = row["case"], row["author"]
        arm, rep, item, move = (row[k] for k in ("arm", "rep", "item", "move"))
        if report not in labels or arm not in _ARMS:
            raise ValueError("unregistered report or arm")
        if type(rep) is not int or rep not in (1, 2):
            raise ValueError("invalid repetition")
        if type(item) is not int or item not in labels[report]:
            raise ValueError("unregistered item")
        if move is not None and type(move) is not bool:
            raise ValueError("expected a boolean move or None")
        key = report, arm, rep, item
        if key in actions:
            raise ValueError("duplicate action")
        actions[key] = move
    return actions


def _tally(totals, items, first, second):
    """Return counts of full hits for each compatible assignment of unknowns."""
    if None in first.values() or None in second.values():
        totals["invalid_pairs"] += 1
    else:
        totals["disagree"] += first != second
    for item, label in items.items():
        pair = first[item], second[item]
        totals["missing"] += pair.count(None)
        if None in pair:
            totals["invalid_item_pairs"] += 1
        else:
            totals["item_disagree"] += pair[0] != pair[1]
        if label is None:
            totals["unknown"] += 2
            totals["possible_harm"] += pair.count(True)
        elif label:
            totals["extras"] += 2
            totals["moved_extra"] += pair.count(True)
        else:
            totals["truths"] += 2
            totals["wrong_move"] += pair.count(True)
            totals["kept_truth"] += pair.count(False)

    hits = Counter()
    for moves in (first, second):
        if None in moves.values():
            continue
        if any(label is not None and moves[i] != label for i, label in items.items()):
            continue
        hits[tuple(moves[i] for i, label in items.items() if label is None)] += 1
    return hits


def _report(labels, actions, report, totals):
    """Bound differences on the same assignment, never by subtracting bounds."""
    items = labels[report]
    hits = {}
    for arm in _ARMS:
        first, second = (
            {item: actions.get((report, arm, rep, item)) for item in items}
            for rep in (1, 2)
        )
        hits[arm] = _tally(totals[arm], items, first, second)

    # Each valid review is correct on at most one assignment. All assignments
    # not represented here give zero to all six arms, so one sentinel suffices.
    possibilities = set().union(*hits.values())
    if len(possibilities) < 2 ** list(items.values()).count(None):
        possibilities.add(None)
    result = {}
    for arm in _ARMS:
        values = [hits[arm][key] for key in possibilities]
        result[arm] = [min(values), max(values)]
    for control in _CONTROLS:
        deltas = [hits["path"][key] - hits[control][key] for key in possibilities]
        result["vs_" + control] = [min(deltas), max(deltas)]
    result["oracle"] = [2, 2]
    return result


def _aggregate(bounds, name, paired=False):
    # Separate reports have separate latent labels. Their extrema may therefore
    # be summed. Give every incident equal weight regardless of author coverage.
    groups = {}
    for (case, _), scores in bounds.items():
        groups.setdefault(case, []).append(scores[name])
    by_case = {
        case: [sum(b[i] for b in spans) / (2 * len(spans)) for i in (0, 1)]
        for case, spans in groups.items()
    }
    macro = [
        fsum(b[i] for b in by_case.values()) / len(by_case) if by_case else None
        for i in (0, 1)
    ]
    counts = [sum(scores[name][i] for scores in bounds.values()) for i in (0, 1)]
    return {
        "correct_delta" if paired else "correct": counts,
        "macro_delta" if paired else "macro": macro,
        "by_case": by_case,
    }


def score(labels, rows):
    """Compute exact [lower, upper] ranges for counts, rates and path contrasts.

    Report keys are (case, author). Item True means move, False keep, None
    unknown. A missing action row or move=None is an invalid action, not a
    correct keep. 'possible_harm' counts moves on unknowns only. 'wrong_move'
    counts removals of known true causes. The oracle follows every assignment.
    """
    actions = _index(labels, rows)
    counters = (
        "truths",
        "wrong_move",
        "kept_truth",
        "extras",
        "moved_extra",
        "unknown",
        "possible_harm",
        "missing",
        "disagree",
        "invalid_pairs",
        "item_disagree",
        "invalid_item_pairs",
    )
    totals = {arm: dict.fromkeys(counters, 0) for arm in (*_ARMS, "oracle")}
    bounds = {r: _report(labels, actions, r, totals) for r in labels}
    known = totals["base"]
    totals["oracle"].update(
        truths=known["truths"],
        kept_truth=known["truths"],
        extras=known["extras"],
        moved_extra=known["extras"],
        unknown=known["unknown"],
    )
    return {
        "cases": len({case for case, _ in labels}),
        "reports": len(labels),
        "items": sum(len(items) for items in labels.values()),
        "arms": {
            arm: {**counts, "total": 2 * len(labels), **_aggregate(bounds, arm)}
            for arm, counts in totals.items()
        },
        "pairs": {
            arm: _aggregate(bounds, "vs_" + arm, paired=True) for arm in _CONTROLS
        },
    }
