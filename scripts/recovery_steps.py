"""R341. Identify a corrected mistake without blaming it for an unresolved one."""

from collections import Counter
from fractions import Fraction

from scripts import witness_steps as steps

need = steps.need
KINDS = ("clean", "recovered", "new", "persistent", "changed_wrong")
CURRENT = ("new", "persistent", "changed_wrong")
SPECIAL = ("unknown", "missing", "inconsistent")


def classify(x, pattern):
    if pattern is None:
        return "missing"
    if pattern == "unknown":
        return "unknown"
    need(pattern in steps.TRUE)
    same = x["first"] == x["final"]
    if same and pattern in ("first", "review"):
        return "inconsistent"
    if not same and pattern == "neither":
        return "inconsistent"
    if pattern == "both":
        return "persistent" if same else "changed_wrong"
    return {"first": "recovered", "review": "new", "neither": "clean"}[pattern]


def controls(rows, masked):
    plain = {
        "clean": dict.fromkeys(rows, "neither"),
        "last": dict.fromkeys(rows, "review"),
        "change": {
            k: "first" if x["first"] != x["final"] else "neither"
            for k, x in rows.items()
        },
    }
    for name in ("emitter",) if masked else ("emitter", "operation"):
        # Compare each original pick to an observed service, never to a label here.
        plain[name] = {
            k: steps.truth(
                {"first": x["first"], "final": x["final"], "target": x[name]}
            )
            if x[name] is not None
            else "unknown"
            for k, x in rows.items()
        }
    return plain


def metrics(rows, answer):
    need(rows.keys() == answer.keys() and rows)
    actual = {k: steps.truth(v) for k, v in rows.items()}
    bucket = {k: classify(rows[k], a) for k, a in actual.items()}
    predicted = {k: classify(rows[k], v) for k, v in answer.items()}
    freq = Counter(actual.values())
    hit = Counter(a for k, a in actual.items() if a == answer[k])
    n = sum(freq.values())
    macro = sum(Fraction(hit[t], m) for t, m in freq.items()) / len(freq)
    keys = {
        name: []
        for name in (
            *KINDS,
            "exact",
            "first_wrong",
            "terminal",
            "false_terminal",
            "unknown",
            "missing",
            "inconsistent",
            "recovered_flagged",
            "recovered_unresolved",
            "recovered_confirmed",
            "any_error",
        )
    }
    for k in sorted(rows):
        p, b = predicted[k], bucket[k]
        if b != "clean":
            keys["any_error"].append(k)
        if p in SPECIAL:
            keys[p].append(k)
        if p == b:
            keys[b].append(k)
            keys["exact"].append(k)
            if b in CURRENT:
                keys["terminal"].append(k)
        if (
            b != "clean"
            and p not in SPECIAL
            and steps.EARLIEST[actual[k]] == steps.EARLIEST[answer[k]]
        ):
            keys["first_wrong"].append(k)
        # A direct statement that the last pick is wrong is a false alert
        # even if the judge also makes contradictory claims about the first one.
        if b not in CURRENT and answer[k] in ("review", "both"):
            keys["false_terminal"].append(k)
        if b == "recovered":
            if answer[k] in ("review", "both"):
                keys["recovered_flagged"].append(k)
            elif p in SPECIAL:
                keys["recovered_unresolved"].append(k)
            else:
                keys["recovered_confirmed"].append(k)
    need(len(keys["exact"]) == sum(hit.values()))
    return {
        "n": n,
        **{k: len(ids) for k, ids in keys.items()},
        "macro": [macro.numerator, macro.denominator],
        "keys": keys,
    }


def evaluate(rows, masked=False, models=None):
    labels = {k: classify(x, steps.truth(x)) for k, x in rows.items()}
    counts = Counter(labels.values())
    simple = controls(rows, masked)
    methods = {k: metrics(rows, v) for k, v in simple.items()}
    gate = {}
    for arm, answer in (models or {}).items():
        need(arm not in simple)
        item = metrics(rows, answer)
        methods[arm] = item
        baselines = [methods[k] for k in simple]
        checks = {
            "exact": all(item["exact"] > x["exact"] for x in baselines),
            "macro": all(
                Fraction(*item["macro"]) > Fraction(*x["macro"]) for x in baselines
            ),
            "two_types": bool(item["persistent"] and item["new"]),
            "no_extra": all(
                item["recovered_flagged"] <= x["recovered_flagged"] for x in baselines
            ),
            "complete": item["missing"] == 0,
        }
        gate[arm] = {**checks, "passed": all(checks.values())}
    return {
        "counts": {key: counts[key] for key in KINDS},
        "class": dict(sorted(labels.items())),
        "methods": methods,
        "gate": gate,
    }


def across(groups):
    """Report unions. The initial diagnosis is shared across the four reviews."""
    need(groups)
    head = next(iter(groups.values()))
    need(
        all(
            g["class"].keys() == head["class"].keys()
            and g["methods"].keys() == head["methods"].keys()
            for g in groups.values()
        )
    )
    count = {
        z: sorted({k for g in groups.values() for k, v in g["class"].items() if v == z})
        for z in KINDS
    }
    union = {
        a: {
            name: sorted(
                {k for g in groups.values() for k in g["methods"][a]["keys"][name]}
            )
            for name in row["keys"]
        }
        for a, row in head["methods"].items()
    }
    return {"class": count, "methods": union}
