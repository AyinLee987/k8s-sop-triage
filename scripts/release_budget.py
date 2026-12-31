"""R353. Match the service-review budget to the newest active ReplicaSets."""

from fractions import Fraction


def _latest(active, budget, cpu):
    """Only the final timestamp group can be sampled partially."""
    cutoff = sorted(active.values(), reverse=True)[budget - 1] if budget else None
    certain = [s for s, t in active.items() if budget and t > cutoff]
    tied = [s for s, t in active.items() if budget and t == cutoff]
    slots = budget - len(certain)
    share = Fraction(slots, len(tied)) if tied else Fraction(0)
    chance = {s: share if s in tied else int(s in certain) for s in active}
    hits = sum((p for s, p in chance.items() if s in cpu), Fraction(0))
    return hits, {
        "cpu": float(hits),
        "other": float(budget - hits),
        "certain": certain,
        "tied": tied,
        "slots": slots,
        "probability": {s: float(p) for s, p in chance.items()},
    }


def _totals(rows):
    return {
        field: sum(x[field] for x in rows) for field in ("selected", "cpu", "other")
    }


def _policy(cases, truth, unique):
    details = {}
    missing = []
    expected = Fraction(0)
    for k in sorted(cases):
        group = cases[k]
        active = {s: group[s]["created"] for s in sorted(group) if group[s]["active"]}
        selected = [s for s in active if group[s]["drop"]]
        if unique and len(selected) != 1:
            selected = []
        cpu = {s for s, mechanism in truth[k].items() if mechanism == "cpu"}
        hits = sorted(cpu.intersection(selected))
        other = sorted(set(selected) - cpu)
        unknown = [s for s, t in active.items() if t is None]
        latest = None
        if unknown:
            missing.append(k)
        else:
            value, latest = _latest(active, len(selected), cpu)
            expected += value
        details[k] = {
            "active": list(active),
            "services": selected,
            "selected": len(selected),
            "cpu": len(hits),
            "other": len(other),
            "cpu_services": hits,
            "other_services": other,
            "missing": unknown,
            "latest": latest,
        }

    valid = [x for x in details.values() if x["latest"] is not None]
    matched = _totals(valid)
    expected_other = matched["selected"] - expected
    latest = {"cpu": float(expected), "other": float(expected_other)}
    return {
        "n": len(details),
        "cases": details,
        **_totals(details.values()),
        "missing": missing,
        "comparable": not missing,
        "subset": {"n": len(valid), **matched, "latest": latest},
        "latest": latest if not missing else None,
        "better": not missing
        and matched["cpu"] > expected
        and matched["other"] <= expected_other,
    }


def compare(cases, truth):
    """Score all eligible drops and unique-only advice. Missing clocks block comparison."""
    if cases.keys() != truth.keys():
        raise ValueError("different case sets")
    for group in cases.values():
        for row in group.values():
            if (
                type(row["drop"]) is not bool
                or type(row["active"]) is not bool
                or (row["drop"] and not row["active"])
                or (row["created"] is not None and type(row["created"]) is not int)
            ):
                raise ValueError("invalid release candidate")
    return {"all": _policy(cases, truth, False), "unique": _policy(cases, truth, True)}
