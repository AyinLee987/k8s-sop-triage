"""R387. Score reminders on already approved dispatches, preserving each version."""

from fractions import Fraction

ARMS = {"q": ("A1", "B1", "A2", "B2"), "u": ("TL", "ML"), "t": ("TT",)}
RULES = ("none", "hold", "change", "B", "word", "D", "L", "BD", "BL")


def _flags(row):
    hold = row["prior"] == "hold"
    change = row["first"] != row["service"]
    b = hold and change
    d = row["D"]
    both = d and row["L"]
    flags = (False, hold, change, b, row["word"], d, both, b and d, b and both)
    return [r for r, flag in zip(RULES, flags, strict=True) if flag]


def _classify(rows, labels):
    seen = set()
    entries = {}
    for key, row in rows.items():
        case, arm = row["case"], row["arm"]
        if (
            not isinstance(case, str)
            or arm not in ARMS.get(case[:1], ())
            or (case, arm) in seen
            or row["prior"] not in ("hold", "send")
            or not all(type(row[f]) is bool for f in ("word", "D", "L"))
            or not all(
                isinstance(x, str) and x.strip()
                for x in (row["first"], row["service"], labels.get(case))
            )
        ):
            raise ValueError("invalid or duplicate dispatch")
        seen.add((case, arm))
        entries[key] = {
            "case": case,
            "arm": arm,
            "rules": _flags(row),
            "wrong": row["service"] != labels[case],
            "first_wrong": row["first"] != labels[case],
            "prior": row["prior"],
        }
    return entries


def _counts(rows):
    errors = [r for r in rows if r["wrong"]]
    return {
        "send": len(rows),
        "wrong": len(errors),
        "new_wrong": sum(r["prior"] == "hold" for r in errors),
    }


def _by_arm(rows):
    return {
        **_counts(rows),
        "B": _counts([r for r in rows if "B" in r["rules"]]),
        "budget": {m: sum(m in r["rules"] for r in rows) for m in RULES},
    }


def _expected(arms, method, *, within_b=False):
    # Draw exactly the observed number of alerts independently in each version.
    caught = new = Fraction()
    for arm in arms.values():
        budget = arm["budget"][method]
        if not budget:
            continue
        pool = arm["B"] if within_b else arm
        chance = Fraction(budget, pool["send"])
        caught += chance * pool["wrong"]
        new += chance * pool["new_wrong"]
    return {"caught": caught, "new_wrong": new}


def _cases(rows):
    return sorted({r["case"] for r in rows})


def _method(rows, arms, method):
    # Classify on the same answer before deduplicating ticket IDs.
    selected = [r for r in rows if method in r["rules"]]
    caught = [r for r in selected if r["wrong"]]
    new = [r for r in caught if r["prior"] == "hold"]
    blocked = [r for r in selected if not r["wrong"]]
    recovered = [r for r in blocked if r["first_wrong"]]
    result = {
        "alerts": len(selected),
        "caught": len(caught),
        "new_wrong": len(new),
        "hold_right_to_wrong": sum(not r["first_wrong"] for r in new),
        "hold_wrong_to_wrong": sum(r["first_wrong"] for r in new),
        "send_right_to_wrong": sum(
            r["prior"] == "send" and not r["first_wrong"] for r in caught
        ),
        "send_wrong_to_wrong": sum(
            r["prior"] == "send" and r["first_wrong"] for r in caught
        ),
        "blocked": len(blocked),
        "recovered": len(recovered),
        "caught_cases": _cases(caught),
        "new_wrong_cases": _cases(new),
        "blocked_cases": _cases(blocked),
        "recovered_cases": _cases(recovered),
    }
    for key in ("expected", "expected_B"):
        if key == "expected_B" and method not in ("BD", "BL"):
            continue
        values = _expected(arms, method, within_b=key == "expected_B")
        result[key] = {name: float(n) for name, n in values.items()}
    return result


def _group(entries, prefixes):
    rows = [r for r in entries.values() if r["case"][0] in prefixes]
    arms = {
        arm: _by_arm([r for r in rows if r["arm"] == arm])
        for prefix in prefixes
        for arm in ARMS[prefix]
    }
    return {
        **_counts(rows),
        "cases": len(_cases(rows)),
        "by_arm": arms,
        "methods": {m: _method(rows, arms, m) for m in RULES},
    }


def score(rows, labels):
    """Count alerts per dispatch. Only held-to-wrong dispatches enter the BL gate."""
    entries = _classify(rows, labels)
    groups = {
        k: _group(entries, prefixes)
        for k, prefixes in (("q", "q"), ("u", "u"), ("ob", "qu"), ("t", "t"))
    }
    arms = groups["ob"]["by_arm"]
    main = groups["ob"]["methods"]["BL"]
    cases = main["new_wrong_cases"]
    hits = main["new_wrong"]
    services = sorted({labels[k] for k in cases})
    gate = {
        "two_cases": len(cases) >= 2,
        "two_services": len(services) >= 2,
        "above_random": hits > _expected(arms, "BL")["new_wrong"],
        "above_B_random": hits > _expected(arms, "BL", within_b=True)["new_wrong"],
        "above_blocked": hits > main["blocked"],
    }
    return {
        "entries": entries,
        "groups": groups,
        "services": services,
        "gate": gate,
        "advance": all(gate.values()),
    }
