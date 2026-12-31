"""R397. Compare service choices, keeping tentative holds separate from sends."""

POLICIES = ("interface", "keep", "history", "reverse", "proxy", "catalog", "dataset")
CATALOG = "recommendationservice>productcatalogservice"


def _row(decision, event, label):
    k, old, new = decision["case"], decision["service"], event["pick"]
    if k[:1] not in ("q", "u") or decision["dispatch"] not in ("send", "hold"):
        raise ValueError("unexpected dataset or decision")
    pair = f"{new}>{old}" if new and new != old else None
    history = event["history"]
    seen = history["seen"]
    abstain = bool(
        pair and (not history["full"] or not seen.get(new) or not seen.get(old))
    )

    def counts(name):
        if not pair:
            return [0, 0]
        edges = history[name]
        return [edges.get(pair, 0), edges.get(f"{old}>{new}", 0)]

    forward, reverse = counts("pairs")
    proxy, back = counts("proxy")
    # Only a conflicting proposal can be vetoed. Neither alarm evidence nor
    # injection timing enters this decision.
    veto = {
        "interface": False,
        "keep": True,
        "history": not abstain and forward >= 3 and reverse == 0,
        "reverse": not abstain and reverse >= 3 and forward == 0,
        "proxy": not abstain and proxy >= 3 and back == 0,
        "catalog": pair == CATALOG,
        "dataset": k.startswith("q"),
    }
    alarm = event["alarm"]
    return {
        "case": k,
        "dispatch": decision["dispatch"],
        "old": old,
        "new": new,
        "pair": pair,
        "abstain": abstain,
        "bidirectional": min(forward, reverse) > 0,
        "pairs": [forward, reverse],
        "proxy": [proxy, back],
        "linked": alarm["linked"].get(pair, 0) if pair else 0,
        "earlier": alarm["earlier"].get(pair, 0) if pair else 0,
        "veto": [a for a in POLICIES if pair and veto[a]],
        "old_hit": old == label["target"],
        "interface_hit": (new or old) == label["target"],
        "delta": label["delta"],
        "fault": label["fault"],
    }


def _summary(rows):
    conflict = {j for j, r in rows.items() if r["pair"]}
    bad = {j for j in conflict if rows[j]["old_hit"]}
    good = {j for j in conflict if rows[j]["interface_hit"]}
    original = sum(r["old_hit"] for r in rows.values())

    def cases(ids):
        return sorted({rows[j]["case"] for j in ids})

    policies = {}
    for a in POLICIES:
        veto = {j for j in conflict if a in rows[j]["veto"]}
        gain, harm = len(good - veto), len(bad - veto)
        policies[a] = {
            "veto": len(veto),
            "blocked": len(bad & veto),
            "blocked_cases": cases(bad & veto),
            "lost": len(good & veto),
            "lost_cases": cases(good & veto),
            "gain": gain,
            "harm": harm,
            "hit": original + gain - harm,
        }
    return {
        "n": len(rows),
        "cases": len(cases(rows)),
        "original": original,
        "no_pick": sum(not r["new"] for r in rows.values()),
        "conflicts": len(conflict),
        **{
            name: sum(bool(r[name]) for r in rows.values())
            for name in ("abstain", "bidirectional", "linked", "earlier")
        },
        "policies": policies,
    }


def _group(rows):
    pairs = sorted({r["pair"] for r in rows.values() if r["pair"]})
    return {
        **_summary(rows),
        "pairs": {
            p: _summary({j: r for j, r in rows.items() if r["pair"] == p})
            for p in pairs
        },
        "nonpositive": _summary(
            {
                j: r
                for j, r in rows.items()
                if r["delta"] is not None and r["delta"] <= 0
            }
        ),
        "excluding_catalog": _summary(
            {j: r for j, r in rows.items() if r["pair"] != CATALOG}
        ),
    }


def score(events, decisions, labels):
    """Counts refer to receipts, *_cases lists deduplicate within each stratum.

    Pair counts in rows run new to old, then old to new. Alarm trace counts
    remain per receipt. Group linked/earlier count receipts with any such trace.
    """
    rows = {}
    for j, d in sorted(decisions.items()):
        k = d["case"]
        rows[j] = _row(d, events[k], labels[k])
    groups = {
        source: {
            dispatch: _group(
                {
                    j: r
                    for j, r in rows.items()
                    if r["case"].startswith(source) and r["dispatch"] == dispatch
                }
            )
            for dispatch in ("send", "hold")
        }
        for source in ("q", "u")
    }
    return {"rows": rows, "groups": groups}
