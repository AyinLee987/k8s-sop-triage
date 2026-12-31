"""R407. Compare paired service choices with and without readable operation names."""

STRATA = ("find", "repository", "both")


def _sets(row, keys):
    return {k for k in keys if row[k] is not None}


def _cohort(keys, arms, choices, truth):
    valid = {}
    correct = {}
    mongo = {}
    misrouted = {}
    stats = {}
    for a in arms:
        answers = choices[a]
        ids = valid[a] = _sets(answers, keys)
        hit = correct[a] = {k for k in ids if answers[k]["service"] == truth[k]}
        db = mongo[a] = {
            k
            for k in ids
            if truth[k].endswith("-service")
            and answers[k]["service"] == truth[k].removesuffix("-service") + "-mongo"
        }
        send = {k for k in ids if answers[k]["dispatch"] == "send"}
        misrouted[a] = send - hit
        stats[a] = {
            "n": len(ids),
            "hit": len(hit),
            "mongo": sorted(db),
            "send": len(send),
            "wrong_send": sorted(misrouted[a]),
        }

    def compare(a, b):
        scope = valid[a] & valid[b]
        gain = (correct[b] - correct[a]) & scope
        loss = (correct[a] - correct[b]) & scope
        return {
            "n": len(scope),
            "changed": sorted(
                k for k in scope if choices[a][k]["service"] != choices[b][k]["service"]
            ),
            "intent_changed": sorted(
                k
                for k in scope
                if choices[a][k]["dispatch"] != choices[b][k]["dispatch"]
            ),
            "gain": sorted(gain),
            "loss": sorted(loss),
            "net": len(gain) - len(loss),
            "new_wrong_send": sorted((misrouted[b] - misrouted[a]) & scope),
            "avoided_wrong_send": sorted((misrouted[a] - misrouted[b]) & scope),
        }

    def services(ids):
        return sorted({truth[k] for k in ids})

    prior = mongo["B"] & mongo["D"]
    forward = prior & mongo["O"]
    reverse = correct["B"] & correct["D"] & correct["O"]
    fixed = forward & correct["X"]
    return {
        "n": len(keys),
        "ids": sorted(keys),
        "services": services(keys),
        "arms": stats,
        "pairs": {
            p: compare(*p)
            for p in ("BD", "BO", "DO", "OX", "OC", "CX")
            if set(p) <= valid.keys()
        },
        "old_mongo": sorted(prior),
        "opportunity": sorted(forward),
        "stable_fix": sorted(fixed),
        "fixed_services": services(fixed),
        "reverse_opportunity": sorted(reverse),
        "stable_reverse": sorted(reverse & mongo["X"]),
    }


def score(groups, old, replies, labels):
    """Use all complete O/X/C triples for the gate. Missing calls are never outcomes."""
    keys = set(groups)
    if replies.keys() != keys or not keys <= old.keys() or not keys <= labels.keys():
        raise ValueError("unmatched operation tickets")
    choices = {a: {} for a in "BDOXC"}
    truth = {}
    for k in sorted(keys):
        if groups[k] not in STRATA or set(replies[k]) not in (set("OX"), set("OXC")):
            raise ValueError("invalid operation assignment")
        truth[k] = labels[k]["service"]
        if not isinstance(truth[k], str) or not truth[k].strip():
            raise ValueError("invalid service label")
        for a, rows in choices.items():
            if a == "C" and a not in replies[k]:
                continue
            v = old[k][a] if a in "BD" else replies[k][a]
            if v is not None and (
                v["dispatch"] not in ("hold", "send")
                or not isinstance(v["service"], str)
                or not v["service"].strip()
            ):
                raise ValueError("invalid operation answer")
            rows[k] = v

    complete = {a: _sets(row, row.keys()) for a, row in choices.items()}
    ox = complete["O"] & complete["X"]
    triples = ox & complete["C"]

    def summarize(ids):
        return {
            "all": _cohort(ids & ox, "BDOX", choices, truth),
            "main": _cohort(ids & triples, "BDOXC", choices, truth),
        }

    total = summarize(keys)
    main = total["main"]
    gate = {
        "coverage": main["n"] >= 5 and len(main["services"]) >= 2,
        "reproduced": len(main["opportunity"]) >= 5,
        "stable": len(main["stable_fix"]) > len(main["stable_reverse"]),
        "diverse": len(main["fixed_services"]) >= 2,
        "positive": all(main["pairs"][p]["net"] > 0 for p in ("OX", "CX")),
        "safe": all(not main["pairs"][p]["new_wrong_send"] for p in ("OX", "CX")),
    }
    return {
        "n": len(keys),
        "unmatched_C": sorted(keys - choices["C"].keys()),
        "missing": {a: sorted(row.keys() - complete[a]) for a, row in choices.items()},
        **total,
        "strata": {g: summarize({k for k in keys if groups[k] == g}) for g in STRATA},
        "gate": gate,
        "passed": all(gate.values()),
    }
