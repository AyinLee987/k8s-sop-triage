"""R409. Contrast masking the leading operation group at two display positions."""

ARMS = "OFUV"


def _valid(row):
    return (
        isinstance(row, dict)
        and isinstance(row.get("service"), str)
        and bool(row["service"].strip())
        and row.get("dispatch") in ("send", "hold")
    )


def score(first, labels, one, two=None):
    """Use complete first rounds for advancement and complete eight-call sets for inference."""
    keys = set(one)
    if (
        not keys <= first.keys()
        or not keys <= labels.keys()
        or (two is not None and two.keys() != keys)
    ):
        raise ValueError("unmatched R409 tickets")
    truth = {k: labels[k]["service"] for k in keys}
    if any(
        not isinstance(t, str) or not t.strip() or not _valid(first[k])
        for k, t in truth.items()
    ):
        raise ValueError("invalid R409 target or first choice")
    first_hit = {k for k in keys if first[k]["service"] == truth[k]}
    rows = {}
    rounds = {"1": one} if two is None else {"1": one, "2": two}
    for i, batch in rounds.items():
        for packet in batch.values():
            if set(packet) != set(ARMS) or any(
                v is not None and not _valid(v) for v in packet.values()
            ):
                raise ValueError("invalid R409 registration")
        for arm in ARMS:
            rows[arm + i] = {k: batch[k][arm] for k in keys}

    valid = {
        a: {k for k in keys if records[k] is not None} for a, records in rows.items()
    }
    hit = {
        a: {k for k in ids if rows[a][k]["service"] == truth[k]}
        for a, ids in valid.items()
    }
    send = {
        a: {k for k in ids if rows[a][k]["dispatch"] == "send"}
        for a, ids in valid.items()
    }
    mongo = {
        a: {k for k in ids if rows[a][k]["service"].endswith("-mongo")}
        for a, ids in valid.items()
    }
    matched = {
        a: {
            k
            for k in ids
            if truth[k].endswith("-service")
            and rows[a][k]["service"] == truth[k].removesuffix("-service") + "-mongo"
        }
        for a, ids in mongo.items()
    }

    def services(ids):
        return sorted({truth[k] for k in ids})

    def arm_stats(a, ids):
        return {
            "n": len(ids),
            "hit": len(ids & hit[a]),
            "send": len(ids & send[a]),
            "wrong_send": sorted((ids & send[a]) - hit[a]),
            "any_mongo": sorted(ids & mongo[a]),
            "mongo": sorted(ids & matched[a]),
            "first_to_mongo": sorted(ids & first_hit & matched[a]),
        }

    def compare(a, b, ids):
        gain = ids & (hit[b] - hit[a])
        loss = ids & (hit[a] - hit[b])
        old = send[a] - hit[a]
        new = send[b] - hit[b]
        return {
            "n": len(ids),
            "changed": sorted(
                k for k in ids if rows[a][k]["service"] != rows[b][k]["service"]
            ),
            "intent_changed": sorted(ids & (send[a] ^ send[b])),
            "gain": sorted(gain),
            "gain_services": services(gain),
            "loss": sorted(loss),
            "net": len(gain) - len(loss),
            "mongo_fix": sorted(gain & matched[a]),
            "mongo_reverse": sorted(loss & matched[b]),
            "restored_first": sorted(gain & matched[a] & first_hit),
            "new_wrong_send": sorted(ids & (new - old)),
            "avoided_wrong_send": sorted(ids & (old - new)),
        }

    # A missing second-round answer cannot retroactively change the first gate.
    initial = set.intersection(*(valid[a + "1"] for a in ARMS))
    original = compare("O1", "F1", initial)
    gate = {
        "coverage": len(initial) >= 10,
        "positive": original["net"] > 0,
        "diverse": len(original["gain_services"]) >= 2,
        "safe": not original["new_wrong_send"],
    }
    common = set.intersection(*valid.values())
    pairs = {
        p + i: compare(p[0] + i, p[1] + i, common) for i in rounds for p in ("OF", "UV")
    }
    main = {
        "n": len(common),
        "ids": sorted(common),
        "first_hit": sorted(common & first_hit),
        "arms": {a: arm_stats(a, common) for a in rows},
        "pairs": pairs,
    }
    final_gate = None
    repeat = {}
    if two is not None:
        for a in ARMS:
            left, right = a + "1", a + "2"
            repeat[a] = compare(left, right, valid[left] & valid[right])
        # Opportunities depend only on the unmasked answers in both positions.
        exposed = ("O1", "U1", "O2", "U2")
        forward = common.difference(*(hit[a] for a in exposed))
        reverse = common.intersection(*(hit[a] for a in exposed))
        fixed = forward.intersection(*(p["gain"] for p in pairs.values()))
        harmed = reverse.intersection(*(p["loss"] for p in pairs.values()))
        db_wrong = common.intersection(*(matched[a] for a in exposed))
        main.update(
            opportunity=sorted(forward),
            reverse_opportunity=sorted(reverse),
            stable_fix=sorted(fixed),
            stable_reverse=sorted(harmed),
            fixed_services=services(fixed),
            mongo_opportunity=sorted(db_wrong),
            mongo_fix=sorted(db_wrong & fixed),
            mongo_reverse=sorted(
                harmed.intersection(*(p["mongo_reverse"] for p in pairs.values()))
            ),
            restored_first=sorted(db_wrong & fixed & first_hit),
        )
        final_gate = {
            "coverage": len(common) >= 10,
            "positive": all(p["net"] > 0 for p in pairs.values()),
            "safe": all(not p["new_wrong_send"] for p in pairs.values()),
            "stable": len(fixed) > len(harmed),
            "diverse": len(services(fixed)) >= 2,
        }
    return {
        "n": len(keys),
        "missing": {a: sorted(keys - ids) for a, ids in valid.items()},
        "initial": original,
        "gate": gate,
        "advance": all(gate.values()),
        "main": main,
        "repeat": repeat,
        "final_gate": final_gate,
        "passed": all(gate.values())
        and final_gate is not None
        and all(final_gate.values()),
    }
