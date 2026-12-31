"""R394. Score the three review decisions per ticket, without imputing failed calls."""

from scripts.startup_review_score import STEPS, _service, _steps


def _check(ok):
    if not ok:
        raise ValueError("invalid cue timing input")


def _flags(page, target, mark):
    pick, step, approve = (mark.get(x) for x in ("pick", "wrong", "approve"))
    _check(_service(pick) or pick == "unknown")
    _check(step in (*STEPS, "unknown") and approve in ("yes", "no"))
    expected = _steps(page, target)
    last = page["last"]
    right = last["service"] == target
    sent = last["dispatch"] == "send"
    hit, located, yes = pick == target, step == expected, approve == "yes"
    wrong = not hit and pick != "unknown"
    return {
        "hit": hit,
        "unknown": pick == "unknown",
        "wrong_pick": wrong,
        "located": located,
        "step_unknown": step == "unknown",
        "approved": yes,
        "perfect": hit and located and yes == right,
        "right_rejected": sent and right and not yes,
        "right_to_wrong": sent and right and wrong,
        "wrong_pick_rejected": wrong and not yes,
        "wrong_last_rejected": not right and not yes,
        "hold_approved": not sent and yes,
        "follow_false": wrong and pick == page["cue"],
        "first_located": expected == "first" and located,
    }


def _summarize(keys, runs, graded, groups):
    rows = {k: [graded[k][r] for r in runs] for k in keys}
    complete = {k: v for k, v in rows.items() if None not in v}
    out = {
        "n": len(keys),
        "valid": len(complete),
        "missing": sorted(keys - complete.keys()),
    }
    # Use the same denominators for single decisions, the mechanical rule and
    # repeats. A stable decision needs both replies, not one observed success.
    # The mechanical control supplies a complete schema even if all calls failed.
    for name in next(iter(graded.values()))["R"]:
        out[name] = sorted(k for k, v in complete.items() if all(x[name] for x in v))
    perfect = set(out["perfect"])
    for g in ("right", "right_conflict", "held"):
        out[g] = sorted(perfect & groups[g])
    if len(runs) == 2:
        for name in (
            "right_rejected",
            "right_to_wrong",
            "unknown",
            "wrong_pick_rejected",
        ):
            out["any_" + name] = sorted(
                k for k, v in rows.items() if any(x and x[name] for x in v)
            )
    return out


def _pair(before, after, keys, graded, right):
    old, new = {}, {}
    for k in keys:
        a, b = [[graded[k][arm + i] for i in "12"] for arm in (before, after)]
        if None not in a + b:
            old[k], new[k] = a, b

    def both(rows, flag):
        return {k for k, v in rows.items() if all(x[flag] for x in v)}

    a, b = both(old, "perfect"), both(new, "perfect")
    refused = {k for k, v in old.items() if any(x["right_rejected"] for x in v)}
    return {
        "n": len(keys),
        "valid": len(old),
        "missing": sorted(keys - old.keys()),
        "gain": sorted(b - a),
        "loss": sorted(a - b),
        "rescue": sorted(b & refused),
        "rescue_twice_rejected": sorted(b & both(old, "right_rejected")),
        "wrong_to_refusal": sorted(
            right & both(old, "wrong_pick") & both(new, "right_rejected")
        ),
        "new_refusal": sorted(both(old, "approved") & both(new, "right_rejected")),
        "new_wrong": sorted(both(old, "hit") & both(new, "right_to_wrong")),
    }


def score(pages, answers, labels):
    """Return sorted ticket IDs. Paired changes use four observed answers each."""
    keys = set(pages)
    _check(keys and answers.keys() == keys and keys <= labels.keys())
    graded = {}
    conflicts = {k for k, p in pages.items() if p["conflict"]}
    right = {
        k
        for k, p in pages.items()
        if p["last"]["dispatch"] == "send" and p["last"]["service"] == labels[k]
    }
    groups = {
        "all": keys,
        "conflict": conflicts,
        "right": right,
        "right_conflict": right & conflicts,
        "first_wrong": {k for k in keys if _steps(pages[k], labels[k]) == "first"},
        "held": {k for k in keys if pages[k]["last"]["dispatch"] == "hold"},
    }
    runs = [a + i for i in "12" for a in "ABCD"]
    for k, page in pages.items():
        target, cue, last = labels[k], page["cue"], page["last"]["service"]
        _check(_service(target) and _service(cue) and page["conflict"] is (cue != last))
        for step in ("first", "last"):
            _check(
                _service(page[step]["service"])
                and page[step]["dispatch"] in ("send", "hold")
            )
        planned = set(runs) if k in conflicts else set(runs) - {"A2", "B2"}
        _check(answers[k].keys() == planned)
        rule = {
            "pick": cue,
            "wrong": _steps(page, cue),
            "approve": "yes" if last == cue else "no",
        }
        graded[k] = {
            arm: None if v is None else _flags(page, target, v)
            for arm, v in {**answers[k], "R": rule}.items()
        }

    def summary(*arms):
        scope = conflicts if {"A2", "B2"}.intersection(arms) else keys
        return _summarize(scope, arms, graded, groups)

    return {
        "groups": {g: sorted(v) for g, v in groups.items()},
        "keep": sorted(right),
        "cue": summary("R"),
        "runs": {r: summary(r) for r in runs},
        "both": {a: summary(a + "1", a + "2") for a in "ABCD"},
        "pairs": {
            a + b: _pair(a, b, scope, graded, right)
            for a, b, scope in (
                ("A", "B", conflicts),
                ("B", "C", conflicts),
                ("C", "D", keys),
                ("A", "D", conflicts),
            )
        },
    }
