"""R413. Score frozen JDBC endpoint choices without revisiting candidate ranks."""

METHODS = ("peer", "global", "raw", "volume")
LEVELS = ("pod", "service")


def _evaluate(pages, labels, ids, pool):
    correct = {}
    methods = {}
    for m in METHODS:
        answered = {k for k in ids if pages[k][pool][m] is not None}
        hit = correct[m] = {
            k for k in answered if pages[k][pool][m] == labels[k]["component"]
        }
        methods[m] = {
            "hit": len(hit),
            "correct": sorted(hit),
            "wrong": sorted(answered - hit),
            "abstain": sorted(ids - answered),
        }

    def stratum(group):
        return {
            "n": len(group),
            "ids": sorted(group),
            "hit": {m: len(group & correct[m]) for m in METHODS},
        }

    return {
        "n": len(ids),
        "methods": methods,
        "by_level": {
            v: stratum({k for k in ids if labels[k]["level"] == v}) for v in LEVELS
        },
        "by_reason": {
            v: stratum({k for k in ids if labels[k]["reason"] == v})
            for v in sorted({labels[k]["reason"] for k in ids})
        },
        "vs": {
            m: {
                "gain": sorted(correct["peer"] - correct[m]),
                "loss": sorted(correct[m] - correct["peer"]),
            }
            for m in METHODS[1:]
        },
    }


def score(pages, labels, short):
    """Abstentions miss. Only the all-candidate comparisons determine advancement."""
    keys = set(pages)
    if keys != labels.keys() or not set(short) <= keys:
        raise ValueError("unmatched JDBC cases")
    for k in keys:
        label = labels[k]
        if label["level"] not in LEVELS or not label["component"]:
            raise ValueError("invalid endpoint label")
        for pool in ("all", "common"):
            picks = pages[k][pool]
            if picks.keys() != set(METHODS) or any(
                v is not None and not (isinstance(v, str) and v.strip())
                for v in picks.values()
            ):
                raise ValueError("invalid frozen endpoint choices")

    def group(ids):
        data = {p: _evaluate(pages, labels, ids, p) for p in ("all", "common")}
        methods = data["all"]["methods"]
        gate = {m: methods["peer"]["hit"] > methods[m]["hit"] for m in METHODS[1:]}
        gate["both_levels"] = all(
            d["hit"]["peer"] > 0 for d in data["all"]["by_level"].values()
        )
        return {**data, "gate": gate, "passed": all(gate.values())}

    full = group(keys)
    regular = group(keys - set(short))
    return {
        "short": sorted(set(short)),
        "with_short": full,
        "without_short": regular,
        "passed": full["passed"] and regular["passed"],
    }
