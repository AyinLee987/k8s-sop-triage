"""R269. Freeze a real-time review queue before consulting downstream V4 grades."""

from scripts import symptom_self_score as source

need, h = source.need, source.h
ARMS = ("I1", "I2", "S1", "S2")
RULES = ("none", "all_changes", "restore", "withdraw")
SIGN = "d8b6359ef5ea89e146b7bd751b7b263be95285cdaffa70031ced577f39e4b0c6"


def queue(before, after):
    """Only the old and new withdrawal lists are observable to this decision."""
    for items in (before, after):
        need(
            isinstance(items, list)
            and all(type(i) is int and i in (2, 3) for i in items)
        )
        need(sorted(set(items)) == items)
    restores = sorted(set(before) - set(after))
    withdrawals = sorted(set(after) - set(before))
    return {
        "restore": restores,
        "withdraw": withdrawals,
        "hold": [
            rule
            for rule, flag in zip(
                RULES, (False, before != after, restores, withdrawals), strict=True
            )
            if flag
        ],
    }


def route(rows):
    return [queue(r["before"], r["after"]) for r in rows]


def plans():
    slots, _, base, _ = source.previous.archive()
    rows = h.get(source.DOC)
    jobs = source.trial.design()
    need(h.digest(rows) == source.DIGEST and rows.keys() == jobs.keys())
    result = {}
    for k, (name, arm, rep) in jobs.items():
        ix = slots[name]
        before = base[name]["B1"]
        marks = rows[k]["marks"]
        after = source.decision(ix, before, arm, marks)
        need(ix and (after is None) == bool(rows[k]["issue"]))
        row = {
            "before": before,
            "after": before if after is None else after,
            "fallback": after is None,
        }
        name_arm = arm + str(rep)
        need(name_arm in ARMS and name not in result.setdefault(name_arm, {}))
        result[name_arm][name] = row
    keys = sorted(k for k, v in slots.items() if v)
    need(len(keys) == 33 and len(jobs) == 132)
    out = {}
    for arm in ARMS:
        values = [result[arm][k] for k in keys]
        out[arm] = {
            k: {**v, **decision}
            for k, v, decision in zip(keys, values, route(values), strict=True)
        }
    return out


def check():
    data = plans()
    need(h.digest(data) == SIGN)
    return data
