"""Compare whole-report handoffs under shared, partially known item labels."""

from collections import defaultdict
from itertools import product

_ROUTES = ("keep", "wait", "history", "human")
_ARMS = ("split", "standard", *_ROUTES)
_COUNTS = ("n", "uncertain", "win", "loss", "tie", "low", "high")
_FIELDS = {"case", "author", "item", "arm", "rep", "reference", "decision"}


def _index(rows, treatment, control):
    if treatment == control or treatment not in _ARMS or control not in _ARMS:
        raise ValueError("expected two distinct routing arms")
    references = {}
    drafts = defaultdict(dict)
    for row in rows:
        if not isinstance(row, dict) or not _FIELDS <= row.keys():
            raise ValueError("incomplete routing row")
        case, author, item = row["case"], row["author"], row["item"]
        arm, rep = row["arm"], row["rep"]
        truth, decision = row["reference"], row["decision"]
        if (
            not all(isinstance(s, str) and s.strip() for s in (case, author))
            or type(item) is not int
            or item < 1
            or arm not in _ARMS
            or type(rep) is not int
            or rep not in (1, 2)
            or (truth is not None and truth not in _ROUTES)
            or (decision is not None and decision not in _ROUTES)
        ):
            raise ValueError("invalid routing row")
        key = case, author, item
        if references.setdefault(key, truth) != truth:
            raise ValueError("reference changed between arms or repetitions")
        if arm not in (treatment, control):
            continue
        items = drafts[case, author]
        cell = items.setdefault(item, {})
        if (arm, rep) in cell:
            raise ValueError("duplicate item decision")
        cell[arm, rep] = decision
    # Four distinct arm/repetition keys are necessary for *each* original
    # index. Matching total counts alone could pair different items.
    if not drafts or any(
        len(items) > 3 or any(len(cell) != 4 for cell in items.values())
        for items in drafts.values()
    ):
        raise ValueError("expected paired reports of one to three items")
    return references, drafts


def compare(rows, treatment="split", control="standard") -> list[dict]:
    """Return per-repeat bounds on the difference in numbers of perfect drafts."""
    references, drafts = _index(rows, treatment, control)
    results = []
    for rep in (1, 2):
        cases = {}
        for (case, author), items in sorted(drafts.items()):
            counts = cases.setdefault(case, dict.fromkeys(_COUNTS, 0))
            counts["n"] += 1
            indices = sorted(items)
            labels = [references[case, author, i] for i in indices]
            t = tuple(items[i][treatment, rep] for i in indices)
            c = tuple(items[i][control, rep] for i in indices)
            # Each possible reference vector scores both versions. None is
            # never a possible reference, so an invalid decision always fails.
            options = [_ROUTES if value is None else (value,) for value in labels]
            deltas = [int(t == ref) - int(c == ref) for ref in product(*options)]
            counts["low"] += min(deltas)
            counts["high"] += max(deltas)
            if None in labels:
                counts["uncertain"] += 1
            else:
                counts[{-1: "loss", 0: "tie", 1: "win"}[deltas[0]]] += 1
        total = {key: sum(row[key] for row in cases.values()) for key in _COUNTS}
        results.append({"rep": rep, **total, "by_case": cases})
    return results
