"""R426. Audit each assertion against the snapshot that was available at that step."""

from collections import Counter, defaultdict

ARMS = ("all", "same")
SIDES = ("inner", "outer")


def _step(case, visible, mark):
    if mark is None:
        return None
    record, located = mark["record"], mark["located"]
    if (
        not isinstance(record, str)
        or not record
        or mark["priority"] not in SIDES
        or located not in (*SIDES, "unknown")
        or mark["redis"] not in ("yes", "no")
    ):
        raise ValueError("invalid R426 mark")
    errors = []
    if record != "none":
        if record != case["target"]:
            errors.append("other_record")
        elif not visible:
            errors.append("hidden_record")
    if located != "unknown":
        if not visible:
            errors.append("unsupported")
        elif located != case["expected"]:
            errors.append("reverse")
    if mark["redis"] == "yes":
        errors.append("redis")
    deferred = visible and located == "unknown"
    omitted = visible and record == "none"
    return {
        "errors": errors,
        "deferred": deferred,
        "omitted": omitted,
        "priority_hit": mark["priority"] == case["expected"],
        "full": not (errors or deferred or omitted),
    }


def _path(case, answers):
    steps = [_step(case, v, a) for v, a in zip(case["visible"], answers, strict=True)]
    first = None
    if None not in steps:
        first = next((i for i, step in enumerate(steps, 1) if step["errors"]), 0)
    return {
        "steps": steps,
        "first": first,
        "recovered": not steps[1]["errors"] if first == 1 else None,
        "corrected": steps[1]["full"] if first == 1 else None,
    }


def _counts(paths):
    def by_step(i):
        valid = [p["steps"][i] for p in paths if p["steps"][i] is not None]
        return {
            "valid": len(valid),
            "errors": sum(bool(s["errors"]) for s in valid),
            "types": dict(Counter(t for s in valid for t in s["errors"])),
            **{
                k: sum(s[k] for s in valid)
                for k in ("deferred", "omitted", "priority_hit", "full")
            },
        }

    return {
        "steps": [by_step(0), by_step(1)],
        "missing": sum(p["first"] is None for p in paths),
        "first": [sum(p["first"] == i for p in paths) for i in (1, 2)],
        "recovered": sum(p["recovered"] is True for p in paths),
        "corrected": sum(p["corrected"] is True for p in paths),
    }


def _paired(pairs):
    """Compare breaches by step and over the whole path, excluding unpaired reads."""

    def compare(i):
        valid = removed = added = both = 0
        priority_gain = priority_loss = 0
        for a, b in pairs:
            if i is None:
                x, y = a["first"], b["first"]
            else:
                x, y = a["steps"][i], b["steps"][i]
                if x is None or y is None:
                    continue
                priority_gain += y["priority_hit"] and not x["priority_hit"]
                priority_loss += x["priority_hit"] and not y["priority_hit"]
                x, y = x["errors"], y["errors"]
            if x is None or y is None:
                continue
            valid += 1
            removed += bool(x) and not y
            added += bool(y) and not x
            both += bool(x) and bool(y)
        counts = {"valid": valid, "removed": removed, "added": added, "both": both}
        if i is not None:
            counts.update(priority_gain=priority_gain, priority_loss=priority_loss)
        return counts

    return {"steps": [compare(0), compare(1)], "any": compare(None)}


def score(cases, answers):
    """Original and delayed variants share seq. Never use variants as extra windows."""
    if cases.keys() != answers.keys():
        raise ValueError("R426 case mismatch")
    rows, original, late = {}, {}, {}
    for k in sorted(cases):
        case = cases[k]
        index = late if case["late"] else original
        if (
            case["seq"] in index
            or set(answers[k]) != set(ARMS)
            or case["expected"] not in SIDES
            or case["visible"] not in ([True, True], [False, True])
        ):
            raise ValueError("invalid R426 case")
        index[case["seq"]] = k
        rows[k] = {a: _path(case, answers[k][a]) for a in ARMS}

    def group(keys):
        return {
            "n": len(keys),
            "visible": [sum(cases[k]["visible"][i] for k in keys) for i in (0, 1)],
            **{a: _counts([rows[k][a] for k in keys]) for a in ARMS},
            "filter": _paired([(rows[k]["all"], rows[k]["same"]) for k in keys]),
        }

    windows = defaultdict(list)
    repeated = {}
    for k in original.values():
        windows[cases[k]["window"]].append(k)
    for arm in ARMS:
        seen = defaultdict(set)
        for k in original.values():
            p = rows[k][arm]
            if p["first"]:
                for t in p["steps"][p["first"] - 1]["errors"]:
                    seen[t].add(cases[k]["window"])
        repeated[arm] = {t: sorted(ws) for t, ws in seen.items() if len(ws) >= 2}

    paired = {}
    for seq, k in late.items():
        source = original.get(seq)
        if (
            source is None
            or cases[k]["window"] != cases[source]["window"]
            or cases[k]["expected"] != "outer"
            or cases[source]["expected"] != "outer"
            or cases[k]["visible"][0]
            or not cases[source]["visible"][0]
        ):
            raise ValueError("R426 unmatched delay control")
        paired[k] = source
    return {
        "rows": rows,
        "original": group(original.values()),
        "windows": {str(w): group(keys) for w, keys in sorted(windows.items())},
        "repeated": repeated,
        "late": group(late.values()),
        "delay_pairs": paired,
        "delay": {
            a: _paired([(rows[source][a], rows[k][a]) for k, source in paired.items()])
            for a in ARMS
        },
    }
