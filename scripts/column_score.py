"""R348. Compare early service sets with and without shared version markers."""

from collections import Counter

from scripts import relay_score as relay

ARMS = ("A", "B", "C", "D")
RUNS = tuple(a + i for a in ARMS for i in ("1", "2"))


def _summary(replies, truth, targets, groups):
    result = relay._summary(replies, truth)
    lengths = Counter(
        len(x) for group in replies.values() for x in group if x is not None
    )
    cpu = {
        k
        for k in groups["cpu"]
        if all(x is not None and targets[k] in x for x in replies[k])
    }
    other = {
        (k, service)
        for k, target in truth.items()
        for service in target
        if service != targets[k]
        and all(x is not None and service in x for x in replies[k])
    }
    result.update(
        lengths={str(k): v for k, v in sorted(lengths.items())},
        cpu=len(cpu),
        cpu_cases=sorted(cpu),
        other_items=relay._items(other),
        groups={
            name: {
                "n": len(keys),
                "cpu": len(cpu & keys),
                "exact": len(keys.intersection(result["exact_cases"])),
                "invalid": len(keys.intersection(result["invalid_cases"])),
            }
            for name, keys in groups.items()
        },
    )
    return result


def _change(keys, base, d, field):
    unpaired = keys.intersection(base["invalid_cases"] + d["invalid_cases"])
    before, after = set(base[field]), set(d[field])
    gain = keys & (after - before) - unpaired
    loss = keys & (before - after) - unpaired
    by_question = {}
    for k in sorted(keys):
        q = relay._question(k)
        by_question[q] = by_question.get(q, 0) + (k in gain) - (k in loss)
    return {
        "n": len(keys),
        "gain": len(gain),
        "loss": len(loss),
        "net": len(gain) - len(loss),
        "gain_cases": sorted(gain),
        "loss_cases": sorted(loss),
        "by_question": by_question,
        "improved": [q for q, count in by_question.items() if count > 0],
        "declined": [q for q, count in by_question.items() if count < 0],
        "unpaired": sorted(unpaired),
    }


def _added(left, right, field):
    invalid = set(left["invalid_cases"]) | set(right["invalid_cases"])
    old = set(map(tuple, left[field]))
    return [
        row for row in right[field] if row[0] not in invalid and tuple(row) not in old
    ]


def _compare(arm, arms, runs, groups, truth):
    base, d = arms[arm], arms["D"]
    cpu = _change(groups["cpu"], base, d, "cpu_cases")
    exact = _change(set(truth), base, d, "exact_cases")
    extra = _added(base, d, "extra_items")
    lost = _added(d, base, "other_items")
    return {
        **cpu,
        "development": _change(groups["development"], base, d, "cpu_cases"),
        "other": _change(groups["other"], base, d, "cpu_cases"),
        "exact": exact,
        "added_extra": extra,
        "run_extra": {
            i: _added(runs[arm + i], runs["D" + i], "extra_items") for i in ("1", "2")
        },
        "lost_other": lost,
        "passed": cpu["net"] > 0
        and len(cpu["improved"]) >= 2
        and exact["net"] >= 0
        and not (extra or lost or exact["unpaired"]),
    }


def evaluate(final, truth, targets, development):
    """Gate new-sample evaluation only. D vs B is a descriptive comparison."""
    if not final.keys() == truth.keys() == targets.keys():
        raise ValueError("different report sets")
    cpu = {k for k, target in targets.items() if target is not None}
    dev = set(development)
    if len(dev) != len(development) or not dev <= cpu:
        raise ValueError("invalid development reports")
    for k, row in final.items():
        if row.keys() != set(RUNS) or not relay._selection(truth[k]):
            raise ValueError("expected eight slots and nonempty target lists")
        if k in cpu and targets[k] not in truth[k]:
            raise ValueError("CPU service absent from the label")
    groups = {
        "cpu": cpu,
        "development": dev,
        "other": cpu - dev,
        "non_cpu": truth.keys() - cpu,
        "double": {k for k in truth if len(truth[k]) == 2},
    }
    replies = {
        r: {k: relay._selection(row[r]) for k, row in final.items()} for r in RUNS
    }
    runs = {
        r: _summary({k: (x,) for k, x in data.items()}, truth, targets, groups)
        for r, data in replies.items()
    }
    arms = {
        a: _summary(
            {k: (replies[a + "1"][k], replies[a + "2"][k]) for k in final},
            truth,
            targets,
            groups,
        )
        for a in ARMS
    }
    vs = {a: _compare(a, arms, runs, groups, truth) for a in ("A", "B", "C")}
    complete = not any(arm["invalid"] for arm in arms.values())
    return {
        "runs": runs,
        "arms": arms,
        "vs": vs,
        "complete": complete,
        "advance": complete and vs["A"]["passed"] and vs["C"]["passed"],
    }
