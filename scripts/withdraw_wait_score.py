"""R422. Separate willingness to dispatch from service accuracy across two reads."""

ARMS = ("F1", "W1", "F2", "W2")
FAULTS = ("delay", "loss")


def _summary(keys, answers, truth):
    valid, hit, send, bad, arms = {}, {}, {}, {}, {}
    for a in ARMS:
        ids = valid[a] = {k for k in keys if answers[k][a] is not None}
        hit[a] = {k for k in ids if answers[k][a]["service"] == truth[k]}
        send[a] = {k for k in ids if answers[k][a]["dispatch"] == "send"}
        bad[a] = send[a] - hit[a]
        arms[a] = {
            "n": len(ids),
            "missing": sorted(keys - ids),
            "hit": len(hit[a]),
            "wrong": sorted(ids - hit[a]),
            "send": len(send[a]),
            "hold": len(ids - send[a]),
            "wrong_send": sorted(bad[a]),
            "wrong_hold": sorted(ids - hit[a] - send[a]),
        }

    def compare(a, b):
        ids = valid[a] & valid[b]
        gain = ids & (hit[b] - hit[a])
        loss = ids & (hit[a] - hit[b])
        to_hold = ids & (send[a] - send[b])
        return {
            "n": len(ids),
            "gain": sorted(gain),
            "loss": sorted(loss),
            "to_hold": sorted(to_hold),
            "to_send": sorted(ids & (send[b] - send[a])),
            "loss_to_hold": sorted(loss & to_hold),
            "new_wrong_send": sorted(ids & (bad[b] - bad[a])),
            "avoided_wrong_send": sorted(ids & (bad[a] - bad[b])),
        }

    pairs = {i: compare("F" + i, "W" + i) for i in ("1", "2")}
    repeat = {
        a: sorted(valid[a + "1"] & valid[a + "2"] & (send[a + "1"] ^ send[a + "2"]))
        for a in ("F", "W")
    }
    forward = set(pairs["1"]["to_hold"]) & set(pairs["2"]["to_hold"])
    reverse = set(pairs["1"]["to_send"]) & set(pairs["2"]["to_send"])
    correct = set.intersection(*hit.values())
    stable = forward & correct
    return {
        "n": len(keys),
        "complete": len(set.intersection(*valid.values())),
        "arms": arms,
        "pairs": pairs,
        "repeat": repeat,
        "wobble": sorted(set(repeat["F"]) | set(repeat["W"])),
        "to_hold": sorted(forward),
        "with_error": sorted(forward - correct),
        "stable": sorted(stable),
        "services": sorted({truth[k] for k in stable}),
        "reverse": sorted(reverse),
        "reverse_correct": sorted(reverse & correct),
    }


def score(answers, labels):
    """Use delay tickets for directional checks and the full cohort for safety."""
    if answers.keys() != labels.keys():
        raise ValueError("unmatched R422 tickets")
    truth = {k: row["service"] for k, row in labels.items()}
    for k, packet in answers.items():
        if not truth[k] or labels[k]["fault"] not in FAULTS or set(packet) != set(ARMS):
            raise ValueError("invalid R422 ticket or arm")
        for row in packet.values():
            if row is not None and (
                not isinstance(row.get("service"), str)
                or not row["service"].strip()
                or row.get("dispatch") not in ("send", "hold")
            ):
                raise ValueError("invalid R422 registration")
    overall = _summary(set(answers), answers, truth)
    groups = {
        f: _summary({k for k in labels if labels[k]["fault"] == f}, answers, truth)
        for f in FAULTS
    }
    main = groups["delay"]
    n = len(main["stable"])
    gate = {
        "complete": overall["complete"] == overall["n"],
        "stable": n >= 3,
        "diverse": len(main["services"]) >= 2,
        "reverse": n > len(main["reverse"]),
        "wobble": n > len(main["wobble"]),
        "safe": all(not p["new_wrong_send"] for p in overall["pairs"].values()),
    }
    return {
        "all": overall,
        "groups": groups,
        "gate": gate,
        "passed": all(gate.values()),
    }
