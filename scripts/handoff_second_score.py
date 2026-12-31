"""R403. Later decisions versus the first pick, and versus a concurrent reread."""

from scripts.handoff_first_score import _leaders

ARMS = "ABD"


def _baselines(ranking, keys, truth):
    leaders = {
        w: {k: _leaders(row[w]) for k, row in ranking.items()} for w in ("60", "180")
    }

    def change(group, method):
        a = {k: leaders["60"][k][method] for k in group}
        b = {k: leaders["180"][k][method] for k in group}
        before = {k for k in group if a[k] == truth[k]}
        after = {k for k in group if b[k] == truth[k]}
        return {
            "n": len(group),
            "60": len(before),
            "180": len(after),
            "changed": sorted(k for k in group if a[k] != b[k]),
            "gain": sorted(after - before),
            "loss": sorted(before - after),
        }

    return {
        name: {m: change(group, m) for m in ("metric", "trace", "combined")}
        for name, group in (("all", ranking.keys()), ("AB", keys))
    }


def score(first, second, labels, ranking):
    """Pair only valid answers. Only the actual A path gates the last stage."""
    keys = {k for k, row in first.items() if row is not None}
    if not (first.keys() == labels.keys() == ranking.keys() and second.keys() == keys):
        raise ValueError("R403 ticket sets differ")
    truth = {k: row["service"] for k, row in labels.items()}
    rows = {"first": first, **{a: {k: second[k][a] for k in keys} for a in ARMS}}
    if not all(truth.values()) or any(
        not row["service"] or row["dispatch"] not in ("send", "hold")
        for group in rows.values()
        for row in group.values()
        if row is not None
    ):
        raise ValueError("invalid R403 registration")
    valid = {a: {k for k in keys if group[k] is not None} for a, group in rows.items()}
    hit = {
        a: {k for k in ids if rows[a][k]["service"] == truth[k]}
        for a, ids in valid.items()
    }
    send = {
        a: {k for k in ids if rows[a][k]["dispatch"] == "send"}
        for a, ids in valid.items()
    }
    wrong = keys - hit["first"]
    sent_wrong = wrong & send["first"]
    same_wrong = {
        a: {k for k in wrong & valid[a] if rows[a][k]["service"] == first[k]["service"]}
        for a in ARMS
    }

    def trajectory(a, group):
        misses = group - hit[a]
        still = misses & wrong
        loss = misses - wrong
        return {
            "n": len(group),
            "hit": len(group & hit[a]),
            "send": len(group & send[a]),
            "gain": sorted(group & wrong & hit[a]),
            "loss": sorted(loss),
            "loss_send": sorted(loss & send[a]),
            "same_wrong": sorted(group & same_wrong[a]),
            "still_wrong_send": sorted(still & send[a]),
            "still_wrong_hold": sorted(still - send[a]),
            "send_to_hold_wrong": sorted((still & sent_wrong) - send[a]),
            "hold_to_send_wrong": sorted((still & send[a]) - sent_wrong),
            "wrong_send": sorted(misses & send[a]),
        }

    def compare(pair, group):
        a, b = pair
        left, right = group & hit[a], group & hit[b]
        bad_a, bad_b = (group & send[a]) - left, (group & send[b]) - right
        return {
            "n": len(group),
            "service": sorted(
                k for k in group if rows[a][k]["service"] != rows[b][k]["service"]
            ),
            "dispatch": sorted(group & (send[a] ^ send[b])),
            "hit_changed": sorted(left ^ right),
            "gain": sorted(right - left),
            "loss": sorted(left - right),
            "net": len(right) - len(left),
            "new_wrong_send": sorted(bad_b - bad_a),
            "avoided_wrong_send": sorted(bad_a - bad_b),
            a: trajectory(a, group),
            b: trajectory(b, group),
        }

    def enough(group):
        return len(group) >= 5 and len({truth[k] for k in group}) >= 2

    pairs = {}
    for pair in ("AB", "BD", "AD"):
        paired = valid[pair[0]] & valid[pair[1]]
        pairs[pair] = {**compare(pair, paired), "missing": sorted(keys - paired)}
    ab = valid["A"] & valid["B"]
    pairs["AB"]["old_wrong"] = compare("AB", ab & wrong)
    pairs["AB"]["old_right"] = compare("AB", ab - wrong)
    complete = ab & valid["D"]
    stable = {
        "n": len(complete),
        "old_wrong": len(complete & wrong),
        "missing": sorted(keys - complete),
        "harm": sorted(same_wrong["A"] & hit["B"] & hit["D"]),
        "reverse": sorted(hit["A"] & same_wrong["B"] & same_wrong["D"]),
    }
    path_wrong = valid["A"] - (hit["first"] & hit["A"])
    return {
        "n": len(first),
        "valid": len(keys),
        "arms": {
            a: {**trajectory(a, valid[a]), "missing": sorted(keys - valid[a])}
            for a in ARMS
        },
        "pairs": pairs,
        "stable": stable,
        "send_wrong": {
            "n": len(sent_wrong),
            "services": len({truth[k] for k in sent_wrong}),
            "paired": len(ab & sent_wrong),
            "eligible": enough(sent_wrong),
            "AB": compare("AB", ab & sent_wrong) if enough(sent_wrong) else None,
        },
        "baselines": _baselines(ranking, ab, truth),
        "eligible": sorted(valid["A"]),
        "path_wrong": sorted(path_wrong),
        "advance": enough(path_wrong),
    }
