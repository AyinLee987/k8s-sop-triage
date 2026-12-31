"""R350. Compare membership changes across independent reads of two prefixes."""

from itertools import combinations, permutations, product

EARLY = (0, 1, 2)
LATE = (3, 4)
DIRECTIONS = {
    (False, False): "added_extra",
    (True, True): "lost_true",
    (False, True): "removed_extra",
    (True, False): "found_true",
}
HARMS = ("added_extra", "lost_true")


def _rate(count, denominator):
    return count / denominator if denominator else None


def _changes(rows, early, later):
    risk = {d: 0 for d in DIRECTIONS.values()}
    denom = risk.copy()
    changes = {d: [] for d in risk}
    for k, service, true, votes in rows:
        start = votes[early[0]]
        if any(votes[i] != start for i in early):
            continue
        d = DIRECTIONS[true, start]
        risk[d] += 1
        if votes[3] != votes[4]:
            continue
        denom[d] += 1
        if votes[3] != start:
            changes[d].append([k, service])
    result = {}
    for d, items in changes.items():
        located = [[k, s, later[k][s]] for k, s in items if later[k].get(s)]
        result[d] = {
            "risk": risk[d],
            "denominator": denom[d],
            "count": len(items),
            "rate": _rate(len(items), denom[d]),
            "items": items,
            "questions": sorted({k.rsplit("-r", 1)[0] for k, _ in items}),
            "locatable": located,
            "locatable_questions": sorted(
                {k.rsplit("-r", 1)[0] for k, _, _ in located}
            ),
        }
    return result


def _directed(rows, pairs):
    """Pool oriented opportunities, not the individual comparison percentages."""
    counts = {d: 0 for d in DIRECTIONS.values()}
    denom = counts.copy()
    for i, j in pairs:
        for _, _, true, votes in rows:
            d = DIRECTIONS[true, votes[i]]
            denom[d] += 1
            counts[d] += votes[i] != votes[j]
    return {
        d: {"count": n, "denominator": denom[d], "rate": _rate(n, denom[d])}
        for d, n in counts.items()
    }


def _disagreement(rows, indices):
    diff = [(k, s) for k, s, _, v in rows if len({v[i] for i in indices}) > 1]
    return {"objects": len(diff), "reports": sorted({k for k, _ in diff})}


def _layer(groups, truth, services, later, allow_empty):
    included = [
        k
        for k, group in groups.items()
        if all(v is not None and (allow_empty or v) for v in group)
    ]
    rows = [
        (k, s, s in truth[k], tuple(s in v for v in groups[k]))
        for k in included
        for s in sorted(services)
    ]
    robust = _changes(rows, EARLY, later)
    damage = {k for d in HARMS for k, _ in robust[d]["items"]}
    benefit = {k for d in robust if d not in HARMS for k, _ in robust[d]["items"]}
    return {
        "n": len(included),
        "excluded": sorted(groups.keys() - set(included)),
        "robust": robust,
        "both": sorted(damage & benefit),
        "pairs": {
            f"{i}{j}": _changes(rows, (i, j), later) for i, j in combinations(EARLY, 2)
        },
        "reread": _directed(rows, permutations(EARLY, 2)),
        "cross": {
            f"{i}{j - 3}": _directed(rows, [(i, j)]) for i, j in product(EARLY, LATE)
        },
        "disagreement": {
            "early": _disagreement(rows, EARLY),
            "late": _disagreement(rows, LATE),
            **{
                f"{i}{j}": _disagreement(rows, (i, j))
                for i, j in combinations(EARLY, 2)
            },
        },
    }


def _gate(layer, direction):
    result = layer["robust"][direction]
    ref = layer["reread"][direction]
    above = (
        result["denominator"] > 0
        and ref["denominator"] > 0
        and result["count"] * ref["denominator"] > ref["count"] * result["denominator"]
    )
    enough = len(result["locatable_questions"]) >= 2
    return {"above": above, "enough": enough, "passed": above and enough}


def evaluate(early, late, truth, services, later):
    """Indices 0/1/2 are the original, A1 and A2; late indices 0/1 are A1 and A2."""
    if not early.keys() == late.keys() == truth.keys() == later.keys():
        raise ValueError("different report sets")
    pool = set(services)
    if not pool or len(pool) != len(services):
        raise ValueError("invalid candidate inventory")
    groups, empty, invalid = {}, [], []
    for k in sorted(early):
        if (
            len(early[k]) != 3
            or len(late[k]) != 2
            or not truth[k]
            or not set(truth[k]) <= pool
        ):
            raise ValueError("invalid read count or label")
        groups[k] = [*early[k], *late[k]]
        for name, vote in zip(("e0", "e1", "e2", "l0", "l1"), groups[k], strict=True):
            if vote is None:
                invalid.append([k, name])
            elif (
                not isinstance(vote, list)
                or not set(vote) <= pool
                or len(vote) != len(set(vote))
            ):
                raise ValueError("invalid service list")
            elif not vote:
                empty.append([k, name])

    main = _layer(groups, truth, services, later, False)
    gate = {d: _gate(main, d) for d in HARMS}
    return {
        "n": len(groups),
        "empty": empty,
        "invalid": invalid,
        "main": main,
        "sensitivity": _layer(groups, truth, services, later, True),
        "gate": gate,
        "advance": any(x["passed"] for x in gate.values()),
    }
