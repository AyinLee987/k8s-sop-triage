"""R337. Separate the effect of log evidence from another review of the same draft."""

ARMS = ("T", "M", "TP", "TL", "MP", "ML")
PAIRS = ("M_T", "TP_T", "TL_T", "MP_M", "ML_M", "TL_TP", "ML_MP")


def _validate(rows, labels, coverage):
    if rows.keys() != labels.keys() or not coverage <= rows.keys():
        raise ValueError("inconsistent ticket sets")
    for key, group in rows.items():
        if group.keys() != set(ARMS):
            raise ValueError(
                "all six slots must be present, using None for missing answers"
            )
        for field in ("service", "fault"):
            value = labels[key][field]
            if not isinstance(value, str) or not value.strip():
                raise ValueError("missing service or fault label")
        for arm, reply in group.items():
            if reply is None:
                continue
            if group[arm[0]] is None:
                raise ValueError("review has no initial answer")
            if (
                not isinstance(reply.get("service"), str)
                or not reply["service"].strip()
                or reply.get("dispatch") not in ("send", "hold")
            ):
                raise ValueError("invalid answer")


def _arm(keys, rows, labels, arm):
    replied = {k: rows[k][arm] for k in keys if rows[k][arm] is not None}
    hit = {k for k, v in replied.items() if v["service"] == labels[k]["service"]}
    send = {k for k, v in replied.items() if v["dispatch"] == "send"}
    return {
        "hits": hit,
        "send": send,
        "wrong_send": send - hit,
        "hold": replied.keys() - send,
        "missing": keys - replied.keys(),
    }


def _counts(n, events):
    return {
        "n": n,
        **{key: len(ids) for key, ids in events.items()},
        **{key + "_cases": sorted(ids) for key, ids in events.items()},
    }


def _pair(keys, labels, base, candidate):
    """A wrong-to-wrong change is unchanged in accuracy. Missing is never a fix."""
    unpaired = base["missing"] | candidate["missing"]
    paired = keys - unpaired
    gain = (candidate["hits"] - base["hits"]) & paired
    loss = (base["hits"] - candidate["hits"]) & paired
    events = {
        "gain": gain,
        "loss": loss,
        "unchanged": paired - gain - loss,
        "unpaired": unpaired,
        "base_wrong": keys - base["missing"] - base["hits"],
        "remaining_wrong": keys - candidate["missing"] - candidate["hits"],
        "still_wrong": paired - base["hits"] - candidate["hits"],
        "new_wrong_send": (candidate["wrong_send"] - base["wrong_send"]) & paired,
        "removed_wrong_send": (base["wrong_send"] - candidate["wrong_send"]) & paired,
    }
    return {
        **_counts(len(keys), events),
        "net": len(gain) - len(loss),
        "gain_services": sorted({labels[k]["service"] for k in gain}),
    }


def _gate(pair):
    checks = {
        "complete": pair["n"] > 0 and pair["unpaired"] == 0,
        "gain": pair["net"] >= 2,
        "diverse": len(pair["gain_services"]) >= 2,
        "safe": pair["new_wrong_send"] == 0,
    }
    return {**checks, "passed": all(checks.values())}


def _groups(keys, labels, pairs):
    buckets = {}
    for k in keys:
        label = labels[k]
        buckets.setdefault((label["service"], label["fault"]), set()).add(k)
    result = []
    for (service, fault), ids in sorted(buckets.items()):
        row = {"service": service, "fault": fault, "n": len(ids)}
        for arm in ("T", "M"):
            pair = pairs[f"{arm}L_{arm}P"]
            row[arm] = len(ids.intersection(pair["gain_cases"])) - len(
                ids.intersection(pair["loss_cases"])
            )
        result.append(row)
    return result


def _layer(keys, rows, labels):
    events = {a: _arm(keys, rows, labels, a) for a in ARMS}
    pairs = {}
    for name in PAIRS:
        candidate, base = name.split("_")
        pairs[name] = _pair(keys, labels, events[base], events[candidate])
    return {
        "n": len(keys),
        "arms": {a: _counts(len(keys), events[a]) for a in ARMS},
        "pairs": pairs,
        "gate": {a: _gate(pairs[f"{a}L_{a}P"]) for a in ("T", "M")},
        "groups": _groups(keys, labels, pairs),
    }


def score(rows, labels, coverage):
    """Return all tickets and the log-covered subset. Pair names are candidate_base."""
    _validate(rows, labels, coverage)
    return {
        "all": _layer(set(rows), rows, labels),
        "covered": _layer(set(coverage), rows, labels),
    }
