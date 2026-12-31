"""R342. Compare C and D within one evidence condition and each D question order."""

ORDERS = ("inspect", "cause")
ARMS = ("I", "C", "D")


def _validate(cases, answers, order):
    if not (cases.keys() == answers.keys() == order.keys()):
        raise ValueError("ticket sets differ")
    for k, row in cases.items():
        if order[k] not in ORDERS or answers[k].keys() != set(ARMS):
            raise ValueError("invalid question order or missing answer slot")
        if type(row["send"]) is not bool or any(
            not isinstance(row[f], str) or not row[f].strip() or row[f] == "unknown"
            for f in ("target", "first", "final")
        ):
            raise ValueError("invalid original decisions")
        for arm, answer in answers[k].items():
            if answer is None:
                continue
            fields = ("pick", "inspect") if arm == "D" else ("pick",)
            if (
                answer["approve"] not in ("yes", "no")
                or answer["wrong"]
                not in ("first", "review", "both", "neither", "unknown")
                or any(
                    not isinstance(answer[f], str) or not answer[f].strip()
                    for f in fields
                )
            ):
                raise ValueError("invalid focus answer")


def _wrong(row, service):
    if service == "unknown":
        return "unknown"
    if row["first"] != service:
        return "both" if row["final"] != service else "first"
    return "review" if row["final"] != service else "neither"


def _delta(c, d, paired):
    # Totals keep the full denominator. Only paired answers can gain or lose.
    gain = sorted((d - c) & paired)
    loss = sorted((c - d) & paired)
    return {
        "C": len(c),
        "D": len(d),
        "gain": len(gain),
        "loss": len(loss),
        "net": len(gain) - len(loss),
        "gain_cases": gain,
        "loss_cases": loss,
    }


def _group(keys, cases, answers):
    target = {k: cases[k]["target"] for k in keys}
    expected = {k: _wrong(cases[k], target[k]) for k in keys}
    c = {k: answers[k]["C"] for k in keys if answers[k]["C"] is not None}
    d = {k: answers[k]["D"] for k in keys if answers[k]["D"] is not None}
    paired = c.keys() & d.keys()

    def changes(predicate):
        return _delta(
            {k for k, v in c.items() if predicate(k, v)},
            {k for k, v in d.items() if predicate(k, v)},
            paired,
        )

    sent = {k for k in paired if cases[k]["send"]}
    wrong_send = {k for k in sent if cases[k]["final"] != target[k]}
    c_stop = {k for k in sent if c[k]["approve"] == "no"}
    d_stop = {k for k in sent if d[k]["approve"] == "no"}
    return {
        "n": len(keys),
        "paired": len(paired),
        "pick": changes(lambda k, v: v["pick"] == target[k]),
        "wrong": changes(lambda k, v: v["wrong"] == expected[k]),
        "derived": changes(lambda k, v: _wrong(cases[k], v["pick"]) == expected[k]),
        "separated": sorted(
            k
            for k, v in d.items()
            if v["pick"] == target[k] and v["inspect"] not in ("unknown", v["pick"])
        ),
        "missed": sorted(wrong_send & (c_stop - d_stop)),
        "new_block": sorted((sent - wrong_send) & (d_stop - c_stop)),
        "missing": sorted(k for k in keys if None in answers[k].values()),
    }


def evaluate(cases, answers, order):
    """Apply the per-layer gate. The mechanical comparator does not gate replication."""
    _validate(cases, answers, order)
    full = _group(set(cases), cases, answers)
    strata = {
        name: _group({k for k in cases if order[k] == name}, cases, answers)
        for name in ORDERS
    }
    gate = {
        "balanced": all(group["n"] == 15 for group in strata.values()),
        "complete": not full["missing"],
        "pick_up": full["pick"]["net"] > 0,
        "wrong_up": full["wrong"]["net"] > 0,
        "pick_stable": all(group["pick"]["net"] >= 0 for group in strata.values()),
        "wrong_stable": all(group["wrong"]["net"] >= 0 for group in strata.values()),
        "separated": len(full["separated"]) >= 2,
        "no_missed": not full["missed"],
        "no_new_block": not full["new_block"],
    }
    return {"all": full, **strata, "gate": gate, "passed": all(gate.values())}
