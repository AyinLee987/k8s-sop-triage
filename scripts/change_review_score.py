"""R408. Separate the diagnosis, the direct judgment, and their simple alternatives."""

STEPS = ("neither", "first", "second", "both")
BASE = ("keep_first", "keep_second", "reject_both")


def _first(code):
    return code & -code


def score(before, after, labels, old, new):
    keys = set(new)
    if not keys or not all(keys <= d.keys() for d in (before, after, labels, old)):
        raise ValueError("incomplete changed-ticket panel")
    if any(set(v) != {"J", "P", "S"} for v in new.values()):
        raise ValueError("unmatched joint, blind, and visible tasks")
    common = set()
    missing = {a: [] for a in ("old_J", "old_P", "J", "P", "S")}
    truth, choices, masks = {}, {}, {}
    for k in sorted(keys):
        a, b = before[k]["service"], after[k]["service"]
        actual = labels[k]["service"]
        if a == b or not all(isinstance(x, str) and x.strip() for x in (a, b, actual)):
            raise ValueError("expected distinct service registrations")

        def wrong(name, first=a, second=b):
            return int(name != first) + 2 * int(name != second)

        truth[k] = wrong(actual)
        row = {**new[k], "old_J": old[k]["J"], "old_P": old[k]["P"]}
        for arm, v in row.items():
            if v is None:
                missing[arm].append(k)
            elif not isinstance(v.get("service"), str) or not v["service"].strip():
                raise ValueError("invalid service judgment")
        if any(v is None for v in row.values()):
            continue
        common.add(k)
        choices[k] = {arm: v["service"] for arm, v in row.items()}
        masks[k] = {
            "keep_first": 2,
            "keep_second": 1,
            "reject_both": 3,
            "old_J": STEPS.index(row["old_J"]["wrong"]),
            "old_J_service": wrong(row["old_J"]["service"]),
            "old_P": wrong(row["old_P"]["service"]),
            "J": STEPS.index(row["J"]["wrong"]),
            "J_service": wrong(row["J"]["service"]),
            "P": wrong(row["P"]["service"]),
            "S": wrong(row["S"]["service"]),
        }

    methods = (*BASE, "old_J", "old_J_service", "old_P", "J", "J_service", "P", "S")
    earliest = {
        m: {k for k in common if _first(masks[k][m]) == _first(truth[k])}
        for m in methods
    }
    exact = {m: {k for k in common if masks[k][m] == truth[k]} for m in methods}

    def summarize(ids):
        return {
            "n": len(ids),
            "ids": sorted(ids),
            "methods": {
                m: {
                    "first": len(ids & earliest[m]),
                    "exact": len(ids & exact[m]),
                    "both_called_first": sorted(
                        k for k in ids if truth[k] == 3 and masks[k][m] == 1
                    ),
                }
                for m in methods
            },
        }

    def delta(x, y):
        return {"gain": sorted(y - x), "loss": sorted(x - y), "net": len(y) - len(x)}

    def comparison(x, y):
        return {
            "first": delta(earliest[x], earliest[y]),
            "exact": delta(exact[x], exact[y]),
            "changed": sorted(k for k in common if masks[k][x] != masks[k][y]),
        }

    def changes(x, y):
        return {
            "different_service": sorted(
                k for k in common if choices[k][x] != choices[k][y]
            ),
            **delta(
                *(
                    {k for k in common if choices[k][a] == labels[k]["service"]}
                    for a in (x, y)
                )
            ),
        }

    groups = {
        STEPS[i]: summarize({k for k in common if truth[k] == i}) for i in range(1, 4)
    }
    stable = (earliest["P"] - earliest["J"]) & (earliest["old_P"] - earliest["old_J"])
    reverse = (earliest["J"] - earliest["P"]) & (earliest["old_J"] - earliest["old_P"])
    services = sorted({labels[k]["service"] for k in stable})
    comparisons = [
        ("J", "P"),
        ("S", "P"),
        ("J_service", "S"),
        ("J_service", "J"),
        ("old_J", "J"),
        ("old_P", "P"),
        ("old_J", "old_P"),
        *((m, "P") for m in BASE),
    ]
    gate = {
        "coverage": all(g["n"] >= 5 for g in groups.values()),
        "diverse": len(services) >= 2,
    }
    for prefix in ("old_", ""):
        for name, stat in (("first", earliest), ("exact", exact)):
            gate[prefix + name] = all(
                len(stat[prefix + "P"]) > len(stat[m]) for m in (*BASE, prefix + "J")
            )
    return {
        "n": len(keys),
        "missing": missing,
        "common": summarize(common),
        "groups": groups,
        "tickets": {
            k: {
                "truth": STEPS[truth[k]],
                "predictions": {m: STEPS[masks[k][m]] for m in methods},
            }
            for k in sorted(common)
        },
        "pairs": {x + "_to_" + y: comparison(x, y) for x, y in comparisons},
        "service": {
            x + "_to_" + y: changes(x, y)
            for x, y in (
                ("old_J", "J"),
                ("old_P", "P"),
                ("J", "S"),
                ("S", "P"),
                ("J", "P"),
            )
        },
        "stable": sorted(stable),
        "reverse": sorted(reverse),
        "services": services,
        "gate": gate,
        "passed": all(gate.values()),
    }
