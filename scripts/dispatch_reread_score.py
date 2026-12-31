"""R411. Evaluate saved independent reads on changed service choices."""

from scripts import shortcut_score as previous


def _diff(base, trial):
    # A missing read cannot create a paired gain for another policy.
    missing = set(base["missing"]) | set(trial["missing"])

    def valid(row):
        return {
            k: set(row[k]) - missing
            for k in (
                "service",
                "earliest",
                "exact",
                "wrong_send_missed",
                "right_send_rejected",
            )
        }

    return {**previous.compare(valid(base), valid(trial)), "unpaired": sorted(missing)}


def score(rows, picks):
    """Score one batch and repetition. Failed attempts still cost one call."""
    changed = {k for k, r in rows.items() if r["a"] != r["b"]}
    if changed != picks.keys():
        raise ValueError("R411 needs a P slot for each changed ticket")
    for k in changed:
        row = rows[k]
        if type(row["send"]) is not bool or not all(
            isinstance(row[f], str) and row[f].strip() for f in ("a", "b", "truth")
        ):
            raise ValueError("invalid service path")
        for name in (row["T"], picks[k]):
            if name is not None and not (isinstance(name, str) and name.strip()):
                raise ValueError("invalid service pick")

    direct = {k for k in changed if rows[k]["T"] in (rows[k]["a"], rows[k]["b"])}
    sent = {k for k in changed if rows[k]["send"]}
    right = {k for k in sent if rows[k]["b"] == rows[k]["truth"]}
    wrong = sent - right
    choices = {}
    for k in changed:
        r = rows[k]
        t = r["T"] if k in direct else r["b"]
        choices[k] = {
            **r,
            "T_b": t,
            "hold": r["b"] if k in sent else picks[k],
            "P": picks[k],
            "H": t if k in direct else picks[k],
        }
    scheduled = {
        "b": set(),
        "T_b": set(),
        "hold": changed - sent,
        "P": changed,
        "H": changed - direct,
    }
    methods = {}
    for name, calls in scheduled.items():
        v = previous.measures(choices, changed, name)
        methods[name] = {
            **v,
            "calls": len(calls),
            "call_ids": sorted(calls),
            "wrong_send_caught": sorted(wrong - set(v["wrong_send_missed"])),
            "wrong_send_corrected": sorted(wrong.intersection(v["service"])),
            "right_send_kept": sorted(right.intersection(v["service"])),
        }
    for result in methods.values():
        result["vs_b"] = _diff(methods["b"], result)
        result["vs_P"] = _diff(methods["P"], result)
    stop = {
        "missing": methods["P"]["missing"],
        "right_send_rejected": methods["H"]["right_send_rejected"],
        "skipped_wrong_send": sorted(
            direct.intersection(
                methods["H"]["wrong_send_missed"], methods["P"]["wrong_send_caught"]
            )
        ),
    }
    return {
        "ids": sorted(changed),
        "right_send": sorted(right),
        "wrong_send": sorted(wrong),
        "methods": methods,
        "stop": stop,
        "advance": bool(changed) and not any(stop.values()),
    }
