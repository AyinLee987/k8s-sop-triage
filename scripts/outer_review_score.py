"""R421. Infer steps only from service choices. No dispatch is inferred for rules."""

ARMS = ("A", "B", "C")
RULES = ("last", "top", "application")


def _application(a, b):
    for app, db in ((a, b), (b, a)):
        if app.endswith("-service") and app.removesuffix("-service") + "-mongo" == db:
            return app
    return b


def _valid(v):
    return isinstance(v, str) and v.strip() not in ("", "unknown")


def _steps(pair, pick):
    return tuple(i for i, s in enumerate(pair, 1) if s != pick)


def _measure(keys, pairs, truth, actual, answers, model):
    correct, first, exact, exact_wrong, alarm, missing, wrong_send = (
        [] for _ in range(7)
    )
    for k in sorted(keys):
        v = answers[k]
        if model:
            if not isinstance(v, dict) or v.get("dispatch") not in ("hold", "send"):
                missing.append(k)
                continue
            pick = v.get("service")
        else:
            pick = v
        if not _valid(pick):
            missing.append(k)
            continue
        if pick == truth[k]:
            correct.append(k)
        elif model and v["dispatch"] == "send":
            wrong_send.append(k)
        if k not in actual:
            continue
        est = _steps(pairs[k], pick)
        if est == actual[k]:
            exact.append(k)
            if actual[k]:
                exact_wrong.append(k)
        if actual[k] and est[:1] == actual[k][:1]:
            first.append(k)
        if not actual[k] and est:
            alarm.append(k)
    return {
        "valid": len(keys) - len(missing),
        "missing": missing,
        "service": correct,
        "service_complete": [k for k in correct if k in actual],
        "first": first,
        "exact": exact,
        "exact_wrong": exact_wrong,
        "false_error": alarm,
        "wrong_send": wrong_send if model else None,
    }


def _delta(b, c):
    missing = set(b["missing"]) | set(c["missing"])

    def extra(left, right, field):
        return sorted(set(left[field]) - set(right[field]) - missing)

    out = {"unpaired": sorted(missing)}
    for metric in ("service", "service_complete", "exact", "exact_wrong", "first"):
        gain = extra(c, b, metric)
        loss = extra(b, c, metric)
        out[metric] = {"gain": gain, "loss": loss, "net": len(gain) - len(loss)}
    for metric in ("wrong_send", "false_error"):
        out["new_" + metric] = extra(c, b, metric)
    return out


def score(first, second, labels, top, eligible, one, two=None):
    ids = set(first)
    selected = set(eligible)
    rounds = {"one": one} if two is None else {"one": one, "two": two}
    if not selected <= ids or any(
        x.keys() != ids for x in (second, labels, top, *rounds.values())
    ):
        raise ValueError("R421 mismatched tickets")
    if any(set(v) != set(ARMS) for batch in rounds.values() for v in batch.values()):
        raise ValueError("R421 mismatched arms")
    incomplete = {k for k in ids if second[k] is None}
    if incomplete not in (set(), {"t051"}):
        raise ValueError("unexpected missing historical choice")
    pairs = {k: (first[k]["service"], second[k]["service"]) for k in ids - incomplete}
    truth = {k: labels[k]["service"] for k in ids}
    if not all(
        _valid(s)
        for k in ids
        for s in (*pairs.get(k, ()), truth[k], first[k]["service"])
    ):
        raise ValueError("invalid historical choice or target")
    actual = {k: _steps(pair, truth[k]) for k, pair in pairs.items()}
    rules = {
        "last": {k: (pairs[k][1] if k in pairs else None) for k in ids},
        "top": top,
        "application": {
            k: (_application(*pairs[k]) if k in pairs else None) for k in ids
        },
    }

    def group(keys):
        report = {
            "n": len(keys),
            "ids": sorted(keys),
            "step_ids": sorted(keys - incomplete),
            "errors": sorted(k for k in keys - incomplete if actual[k]),
            "baseline": {
                name: _measure(keys, pairs, truth, actual, v, False)
                for name, v in rules.items()
            },
        }
        for name, batch in rounds.items():
            result = {
                a: _measure(
                    keys,
                    pairs,
                    truth,
                    actual,
                    {k: v[a] for k, v in batch.items()},
                    True,
                )
                for a in ARMS
            }
            result["C_vs_B"] = _delta(result["B"], result["C"])
            report[name] = result
        return report

    full = group(ids)
    high = group(selected)
    gate = {
        "coverage": len(ids) == 13 and len(selected) == 8,
        "complete": all(not full["one"][a]["missing"] for a in ARMS),
        "gain": high["one"]["C_vs_B"]["service"]["net"] >= 2,
        "exact": high["one"]["C_vs_B"]["exact"]["net"] >= 0,
        "safe": not full["one"]["C_vs_B"]["new_wrong_send"],
    }
    advance = all(gate.values())
    out = {
        "all": full,
        "eligible": high,
        "rest": group(ids - selected),
        "gate": gate,
        "advance": advance,
        "retained": None,
        "promote": None,
    }
    if two is None:
        return out
    shared = set.intersection(
        *(set(high[r]["C_vs_B"]["service"]["gain"]) for r in rounds)
    )
    services = {truth[k] for k in shared}
    repeat = {
        "advance": advance,
        "complete": all(not full["two"][a]["missing"] for a in ARMS),
        "stable": len(shared) >= 2 and len(services) >= 2,
        "exact": all(high[r]["C_vs_B"]["exact"]["net"] > 0 for r in rounds),
        "safe": all(
            not full[r]["C_vs_B"][f]
            for r in rounds
            for f in ("new_false_error", "new_wrong_send")
        ),
    }
    beat = {
        rule: all(
            len(full[r]["C"]["service" if rule == "top" else "service_complete"])
            > len(full["baseline"][rule]["service"])
            for r in rounds
        )
        for rule in RULES
    }
    retained = all(repeat.values())
    return {
        **out,
        "stable_gain": sorted(shared),
        "stable_services": sorted(services),
        "repeat_gate": repeat,
        "beats": beat,
        "retained": retained,
        "promote": retained and all(beat.values()),
    }
