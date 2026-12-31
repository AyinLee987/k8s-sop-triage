"""R431. Score presentation order without renumbering the original two decisions."""

ARMS = ("A", "B")
STEPS = ("neither", "first", "second", "both")
MEASURES = ("hit", "earliest", "exact", "joint")


def _name(value):
    return isinstance(value, str) and value.strip() not in ("", "unknown")


def _infer(original, service):
    return STEPS[(original[0] != service) + 2 * (original[1] != service)]


def _first(step):
    return "first" if step == "both" else step


def _grade(answer, displayed, original, truth, target):
    if answer is None:
        return None
    service, claim = answer["service"], answer["wrong"]
    if not _name(service) or claim not in STEPS:
        raise ValueError("invalid R431 answer")
    inferred = _infer(original, service)
    hit, exact = service == truth, claim == target
    return {
        "service": service,
        "wrong": claim,
        "position": "last"
        if service == displayed[1]
        else "first"
        if service == displayed[0]
        else "third",
        "hit": hit,
        "earliest": _first(claim) == _first(target),
        "exact": exact,
        "joint": hit and exact,
        "inferred": inferred,
        "inconsistent": inferred != claim,
        "fortuitous_both": not hit and inferred == target == "both" and exact,
    }


def _compare(cases, keys, index):
    paired = {k for k in keys if all(cases[k][a][index] is not None for a in ARMS)}
    result = {"n": len(paired)}
    for m in MEASURES:
        a, b = ({k for k in paired if cases[k][arm][index][m]} for arm in ARMS)
        result[m] = {"gain": sorted(b - a), "loss": sorted(a - b)}
    return result


def evaluate(choices, registrations, truth):
    """A is chronological. B swaps the display, never the meaning of first/second."""
    keys = set(choices)
    if not keys == registrations.keys() == truth.keys():
        raise ValueError("unmatched R431 tickets")
    cases = {}
    for k in sorted(keys):
        original = list(registrations[k])
        if (
            len(original) != 2
            or original[0] == original[1]
            or not all(_name(s) for s in [*original, truth[k]])
            or set(choices[k]) != set(ARMS)
            or any(len(choices[k][a]) != 2 for a in ARMS)
        ):
            raise ValueError("invalid R431 assignment")
        target = _infer(original, truth[k])
        cases[k] = {"registrations": original, "truth": truth[k], "expected": target}
        for arm in ARMS:
            display = original if arm == "A" else original[::-1]
            cases[k][arm] = [
                _grade(row, display, original, truth[k], target)
                for row in choices[k][arm]
            ]

    arms, missing, wobble = {}, {}, set()
    for arm in ARMS:
        replies = {
            f"{k}/{i}": row for k, c in cases.items() for i, row in enumerate(c[arm], 1)
        }
        missing[arm] = sorted(k for k, v in replies.items() if v is None)
        valid = {k: v for k, v in replies.items() if v is not None}
        flips = sorted(
            k
            for k, c in cases.items()
            if None not in c[arm] and c[arm][0]["service"] != c[arm][1]["service"]
        )
        wobble.update(flips)
        arms[arm] = {
            "n": len(valid),
            **{m: sum(v[m] for v in valid.values()) for m in MEASURES},
            "positions": {
                pos: sum(v["position"] == pos for v in valid.values())
                for pos in ("first", "last", "third")
            },
            "wobble": flips,
            "inconsistent": sorted(k for k, v in valid.items() if v["inconsistent"]),
            "fortuitous_both": sorted(
                k for k, v in valid.items() if v["fortuitous_both"]
            ),
        }

    complete = {k for k, c in cases.items() if None not in c["A"] + c["B"]}

    def stable(position):
        return sorted(
            k
            for k in complete
            if all(v["position"] == position for a in ARMS for v in cases[k][a])
        )

    last, first = stable("last"), stable("first")
    pairs = {str(i + 1): _compare(cases, keys, i) for i in range(2)}
    changes = {
        m: {
            d: sorted(set(pairs["1"][m][d]) & set(pairs["2"][m][d]))
            for d in ("gain", "loss")
        }
        for m in MEASURES
    }
    loss, gain = changes["hit"]["loss"], changes["hit"]["gain"]
    last_loss = sorted(set(last) & set(loss))
    gate = {
        "complete": complete == keys,
        "minimum": len(last) >= 2,
        "direction": len(last) > len(first),
        "repeat": len(last) > len(wobble),
        "harm": bool(last_loss),
    }
    return {
        "n": len(keys),
        "valid": len(complete),
        "missing": missing,
        "cases": cases,
        "arms": arms,
        "pairs": pairs,
        "changes": changes,
        "stable_last": last,
        "stable_first": first,
        "wobble": sorted(wobble),
        "opportunity": sorted(k for k in keys if registrations[k][1] == truth[k]),
        "loss": loss,
        "gain": gain,
        "last_loss": last_loss,
        "gate": gate,
        "passed": all(gate.values()),
    }
