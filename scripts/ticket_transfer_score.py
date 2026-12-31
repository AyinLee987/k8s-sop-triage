"""R386. Compare the two follow-ups to the same frozen dispatch, by ticket."""

from collections import Counter

ARMS = ("first", "plain", "extra")


def _need(ok):
    if not ok:
        raise ValueError("invalid ticket transfer input")


def _decision(mark, services, target):
    if mark is None:
        return {"service": None, "state": "missing"}
    _need(isinstance(mark, dict))
    service, dispatch = mark.get("service"), mark.get("dispatch")
    _need(service in services and dispatch in ("send", "hold"))
    result = "right" if service == target else "wrong"
    return {"service": service, "state": f"{result}_{dispatch}"}


def _summary(states):
    counts = Counter(states)
    rs, ws = counts["right_send"], counts["wrong_send"]
    rh, wh = counts["right_hold"], counts["wrong_hold"]
    return {
        "n": sum(counts.values()),
        "hit": rs + rh,
        "miss": ws + wh,
        "send": rs + ws,
        "right_send": rs,
        "wrong_send": ws,
        "hold": rh + wh,
        "right_hold": rh,
        "wrong_hold": wh,
        "missing": counts["missing"],
    }


def _changes(first="missing", plain="missing", extra="missing"):
    return {
        "first_wrong": first.startswith("wrong_"),
        "first_wrong_send": first == "wrong_send",
        "gain": first.startswith("wrong_") and extra.startswith("right_"),
        "loss": first.startswith("right_") and extra.startswith("wrong_"),
        "send_gain": first == "wrong_send" and extra == "right_send",
        "send_loss": first == "right_send" and extra == "wrong_send",
        "hold_to_wrong_send": first.endswith("_hold") and extra == "wrong_send",
        "wrong_send_to_hold": first == "wrong_send" and extra.endswith("_hold"),
        "strict_gain": first == plain == "wrong_send" and extra == "right_send",
        "strict_loss": first == plain == "right_send" and extra == "wrong_send",
        "missing": "missing" in (first, plain, extra),
    }


def _policies(cases, changes):
    n = len(cases)
    selections = {"keep": set(), "all": set(cases)}
    for name in ("first", "metric"):
        selections[name + "_diff"] = {
            k
            for k, r in cases.items()
            if r["first"]["service"] is not None
            and (r["first"]["service"] if name == "first" else r["metric"])
            != r["trace"]
        }

    def totals(chosen):
        counts = _summary(
            r["extra" if k in chosen else "first"]["state"] for k, r in cases.items()
        )
        return {
            **counts,
            **{
                x: len(chosen.intersection(ids))
                for x, ids in changes.items()
                if x not in ("first_wrong", "first_wrong_send", "missing")
            },
        }

    scores = {name: totals(chosen) for name, chosen in selections.items()}
    out = {}
    for name, chosen in selections.items():
        budget = len(chosen)
        out[name] = {
            "selected": sorted(chosen),
            "budget": budget,
            "saved": n - budget,
            **scores[name],
        }
        if name.endswith("_diff"):
            # Each readable ticket has inclusion probability budget/n. Counts
            # are additive, including missing outcomes. Never sample or round.
            out[name]["random"] = {
                key: ((n - budget) * v + budget * scores["all"][key]) / n if n else 0
                for key, v in scores["keep"].items()
            }
    return out


def score(pages, answers, labels):
    """Score all eligible tickets, including unreachable labels and missing answers."""
    _need(len(pages) == 12 and pages.keys() == labels.keys())
    keys = sorted(pages)
    _need(all(type(pages[k].get("eligible")) is bool for k in keys))
    eligible = [k for k in keys if pages[k]["eligible"]]
    _need(set(eligible) == set(answers))
    cases, missing_target, ties = {}, [], []
    for k in keys:
        page, label = pages[k], labels[k]
        services = page["services"]
        _need(
            isinstance(services, list)
            and all(isinstance(s, str) and s for s in services)
        )
        _need(
            all(
                isinstance(label.get(f), str) and label[f] for f in ("service", "fault")
            )
        )
        target = label["service"]
        if target not in services:
            missing_target.append(k)
        if not page["eligible"]:
            continue
        _need(answers[k].keys() == set(ARMS) and page["metrics"] and page["trace"])
        head, *rest = page["metrics"]
        metric = head["name"].split("_")[0].replace("-db", "")
        trace = page["trace"][0]["service"]
        _need(metric in services and trace in services)
        if any(x["score"] == head["score"] for x in rest):
            ties.append(k)
        cases[k] = {
            "target": target,
            "fault": label["fault"],
            "metric": metric,
            "trace": trace,
            **{a: _decision(answers[k][a], services, target) for a in ARMS},
        }
    events = {k: _changes(*(row[a]["state"] for a in ARMS)) for k, row in cases.items()}
    changes = {x: [k for k, v in events.items() if v[x]] for x in _changes()}
    kinds = sorted(
        {(cases[k]["target"], cases[k]["fault"]) for k in changes["strict_gain"]}
    )
    return {
        "n": len(pages),
        "eligible": len(eligible),
        "unavailable": [k for k in keys if not pages[k]["eligible"]],
        "missing_target": missing_target,
        "metric_ties": ties,
        "cases": cases,
        "arms": {a: _summary(r[a]["state"] for r in cases.values()) for a in ARMS},
        "metric_first": {
            "n": len(cases),
            "hit": sum(r["metric"] == r["target"] for r in cases.values()),
        },
        "trace_first": {
            "n": len(cases),
            "hit": sum(r["trace"] == r["target"] for r in cases.values()),
        },
        "changes": changes,
        "gain_types": [list(pair) for pair in kinds],
        "policies": _policies(cases, changes),
        "advance": len(cases) >= 10 and len(kinds) >= 2 and not changes["strict_loss"],
    }
