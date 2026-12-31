"""R434. One irrevocable first-batch decision per investigation and policy."""

from statistics import median

ARMS = "ABC"


def _question(key):
    stem, sep, repeat = key.rpartition("-r")
    return stem if sep and repeat.isdigit() else key


def _entry(entry, turns, target):
    names, end, missing = (sorted(entry[k]) for k in ("names", "end", "miss_limit"))
    chosen, turn = entry["selected"], entry["visible"]
    if (
        any(len(items) != len(set(items)) for items in (names, end, missing))
        or not set(missing) <= set(names)
        or chosen != (names[0] if len(names) == 1 else None)
        or (bool(names) != (turn is not None))
        or (turn is not None and (type(turn) is not int or not 0 <= turn <= turns))
        or type(entry["lost"]) is not bool
    ):
        raise ValueError("inconsistent R434 first batch")
    alert = chosen is not None
    hit = alert and chosen == target
    # End-of-run information describes later changes only. It cannot break a tie.
    return {
        "visible": turn,
        "remaining": turns - turn if turn is not None else None,
        "names": names,
        "selected": chosen,
        "end": end,
        "miss_limit": missing,
        "alert": alert,
        "hit": hit,
        "wrong": alert and not hit,
        "tie": len(names) > 1,
        "tie_with_target": len(names) > 1 and target in names,
        "late": alert and turn == turns,
        "late_hit": hit and turn == turns,
        "lost": entry["lost"],
        "missing_candidate": bool(missing),
        "missing_alert": chosen in missing,
        "end_tie": len(end) > 1,
        "end_hit": len(end) == 1 and end[0] == target,
        "end_wrong": len(end) == 1 and end[0] != target,
    }


def _stats(group, arm):
    records = {k: r[arm] for k, r in group.items()}
    counts, unique = {}, {}
    for flag in (
        "alert",
        "hit",
        "wrong",
        "tie",
        "tie_with_target",
        "late",
        "late_hit",
        "lost",
        "missing_candidate",
        "missing_alert",
        "end_tie",
        "end_hit",
        "end_wrong",
    ):
        ids = [k for k, r in records.items() if r[flag]]
        counts[flag] = len(ids)
        unique[flag] = len({_question(k) for k in ids})

    def span(flag):
        left = [v["remaining"] for v in records.values() if v[flag]]
        return [min(left), median(left), max(left)] if left else []

    return {
        **counts,
        "by_question": unique,
        "remaining": span("alert"),
        "hit_remaining": span("hit"),
    }


def _compare(rows, arm):
    pairs = {k: (r["A"], r[arm]) for k, r in rows.items()}

    def ids(fn):
        return [k for k, (a, b) in pairs.items() if fn(a, b)]

    changes = {
        "lost_hit": ids(lambda a, b: a["hit"] and not b["hit"]),
        "lost_to_tie": ids(lambda a, b: a["hit"] and b["tie"]),
        "alert_to_tie": ids(lambda a, b: a["alert"] and b["tie"]),
        "new_hit": ids(lambda a, b: b["hit"] and not a["hit"]),
        "delayed_hit": ids(
            lambda a, b: a["hit"] and b["hit"] and b["visible"] > a["visible"]
        ),
        "earlier_hit": ids(
            lambda a, b: a["hit"] and b["hit"] and b["visible"] < a["visible"]
        ),
        "new_wrong": ids(lambda a, b: b["wrong"] and b["selected"] != a["selected"]),
        "removed_wrong": ids(
            lambda a, b: a["wrong"] and b["selected"] != a["selected"]
        ),
        "new_without_limits": ids(
            lambda a, b: b["missing_alert"] and b["selected"] != a["selected"]
        ),
        "first_changed": ids(
            lambda a, b: (a["visible"], a["names"]) != (b["visible"], b["names"])
        ),
        "end_changed": ids(lambda a, b: a["end"] != b["end"]),
    }
    safe = not any(changes[k] for k in ("lost_hit", "delayed_hit", "new_wrong"))
    same = all(
        a["selected"] == b["selected"]
        and (not a["alert"] or a["visible"] == b["visible"])
        for a, b in pairs.values()
    )
    return {
        **changes,
        "by_question": {
            k: sorted({_question(i) for i in ids}) for k, ids in changes.items()
        },
        "safe": safe,
        "same_alerts": same,
        "can_simplify": safe and not same,
    }


def _mode(cases, truth, mode):
    rows = {}
    for key in sorted(cases):
        record, label = cases[key], truth[key]
        target = label["service"]
        rows[key] = {
            "cpu": target,
            "missed": target is not None and label["issue"] != "correct",
            **{a: _entry(record[mode][a], record["turns"], target) for a in ARMS},
        }

    def summary(group):
        return {
            "n": len(group),
            "questions": len({_question(k) for k in group}),
            **{a: _stats(group, a) for a in ARMS},
        }

    return {
        "rows": rows,
        "groups": {
            "all": summary(rows),
            "cpu": summary({k: r for k, r in rows.items() if r["cpu"] is not None}),
            "no_cpu": summary({k: r for k, r in rows.items() if r["cpu"] is None}),
            "missed": summary({k: r for k, r in rows.items() if r["missed"]}),
        },
        "vs_A": {a: _compare(rows, a) for a in "BC"},
    }


def evaluate(cases, truth):
    """Strict revisions are primary. A case contributes to each question flag at most once."""
    if cases.keys() != truth.keys():
        raise ValueError("R434 case mismatch")
    targets = {}
    for key, label in truth.items():
        if targets.setdefault(_question(key), label["service"]) != label["service"]:
            raise ValueError("R434 conflicting targets within a question")
    return {mode: _mode(cases, truth, mode) for mode in ("strict", "wide")}
