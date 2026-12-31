"""R405. Same-window follow-up decisions. All comparisons are per ticket."""

ARMS = "ABDM"


def score(first, second, labels, names, emitters):
    """In each ordered pair, gain and loss refer to moving to the second arm."""
    names, keys = set(names), set(second)
    valid_first = {k for k, r in first.items() if r is not None}
    if not (
        keys == emitters.keys() and keys <= valid_first <= first.keys() <= labels.keys()
    ):
        raise ValueError("R405 first and follow-up tickets do not match")
    truth = {k: row["service"] for k, row in labels.items()}
    rows = {"first": first, **{a: {k: second[k][a] for k in keys} for a in ARMS}}
    if not all(truth.values()) or any(
        r["service"] not in names or r["dispatch"] not in ("send", "hold")
        for arm in rows.values()
        for r in arm.values()
        if r is not None
    ):
        raise ValueError("invalid R405 registration")
    valid = {a: {k for k in keys if arm[k] is not None} for a, arm in rows.items()}
    hit = {
        a: {k for k in ids if rows[a][k]["service"] == truth[k]}
        for a, ids in valid.items()
    }
    send = {
        a: {k for k in ids if rows[a][k]["dispatch"] == "send"}
        for a, ids in valid.items()
    }
    outside = {k for k in keys if truth[k] not in names}
    wrong = keys - hit["first"]
    same = {
        a: {k for k in wrong & valid[a] if rows[a][k]["service"] == first[k]["service"]}
        for a in ARMS
    }

    def enough(ids):
        possible = ids - outside
        return len(possible) >= 5 and len({truth[k] for k in possible}) >= 2

    def trajectory(a, ids):
        miss = ids - hit[a]
        still = miss & wrong
        return {
            "n": len(ids),
            "hit": len(ids & hit[a]),
            "send": len(ids & send[a]),
            "gain": sorted(ids & wrong & hit[a]),
            "loss": sorted(miss - wrong),
            "loss_send": sorted((miss - wrong) & send[a]),
            "wrong_send": sorted(miss & send[a]),
            "same_wrong": sorted(ids & same[a]),
            "changed_wrong": sorted(still - same[a]),
            "still_wrong_hold": sorted(still - send[a]),
            "still_wrong_send": sorted(still & send[a]),
            "send_to_hold": sorted((ids & send["first"]) - send[a]),
            "hold_to_send": sorted((ids & send[a]) - send["first"]),
        }

    def compare(a, b):
        ids = valid[a] & valid[b]
        x, y = ids & hit[a], ids & hit[b]
        sx, sy = ids & send[a], ids & send[b]
        return {
            "n": len(ids),
            "missing": sorted(keys - ids),
            "service": sorted(
                k for k in ids if rows[a][k]["service"] != rows[b][k]["service"]
            ),
            "send_to_hold": sorted(sx - sy),
            "hold_to_send": sorted(sy - sx),
            "gain": sorted(y - x),
            "loss": sorted(x - y),
            "net": len(y) - len(x),
            "new_wrong_send": sorted((sy - y) - (sx - x)),
            "avoided_wrong_send": sorted((sx - x) - (sy - y)),
            a: trajectory(a, ids),
            b: trajectory(b, ids),
        }

    pairs = {pair: compare(*pair) for pair in ("AB", "DB", "MB")}
    complete = valid["A"] & valid["B"] & valid["D"]
    harm = same["A"] & hit["B"] & hit["D"]
    reverse = hit["A"] & same["B"] & same["D"]
    ab_loss = (complete & hit["A"]) - hit["B"]
    db_loss = (complete & hit["D"]) - hit["B"]
    stable = {
        "n": len(complete),
        "missing": sorted(keys - complete),
        "old_wrong": len(complete & wrong),
        "harm": sorted(harm),
        "services": sorted({truth[k] for k in harm}),
        "reverse": sorted(reverse),
        "AB_loss": sorted(ab_loss),
        "DB_loss": sorted(db_loss),
    }
    gate = {
        "ready": enough(wrong),
        "more_harm": len(harm) > len(reverse),
        "diverse": len(stable["services"]) >= 2,
        "net_gain": pairs["AB"]["net"] > 0,
        "no_new_wrong_send": not pairs["AB"]["new_wrong_send"],
        "within_repeat": len(ab_loss) <= len(db_loss),
    }

    # The emitter has no dispatch decision. Only compare service accuracy.
    offered = {k for k in keys if emitters[k] is not None}
    correct = {k for k in offered if emitters[k] == truth[k]}
    both = offered & valid["B"]
    path_wrong = valid["A"] - (hit["first"] & hit["A"])
    return {
        "n": len(labels),
        "first_valid": len(valid_first),
        "compared": len(keys),
        "outside": sorted(outside),
        "first_wrong": sorted(wrong),
        "first_send_eligible": enough(wrong & send["first"]),
        "arms": {
            a: {**trajectory(a, valid[a]), "missing": sorted(keys - valid[a])}
            for a in ARMS
        },
        "pairs": pairs,
        "stable": stable,
        "emitter": {
            "n": len(offered),
            "missing": sorted(keys - offered),
            "hit": len(correct),
            "paired": len(both),
            "paired_hit": len(both & correct),
            "B_hit": len(both & hit["B"]),
            "gain": sorted((both & hit["B"]) - correct),
            "loss": sorted((both & correct) - hit["B"]),
        },
        "gate": gate,
        "passed": all(gate.values()),
        "eligible": sorted(valid["A"]),
        "path_wrong": sorted(path_wrong),
        "selectable_wrong": sorted(path_wrong - outside),
        "advance": enough(path_wrong),
    }
