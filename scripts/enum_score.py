"""R332. Score assigned formats without replacing any submitted answer."""

from math import comb

from triage.redecision import require

ARMS = ("A1", "B1", "A2", "B2")
CASES = frozenset(f"q{i:03}" for i in range(1, 91))
KNOWN = frozenset(f"q{i:03}" for i in (1, 22, 26, 27, 46, 58, 65, 79, 82))


def _flags(record, target):
    missing = record is None
    if missing:
        service = dispatch = claim = x = y = None
    else:
        service, dispatch, claim = (record[k] for k in ("service", "dispatch", "claim"))
        require(dispatch in ("send", "hold"))
        require(all(type(record[f]) is bool for f in ("mention", "order")))
        require(len(record["votes"]) == 2)
        x, y = record["votes"]
        require(all(v is None or type(v) is str for v in (service, claim, x, y)))
        require(service is None or service.strip())
    hit, send = service == target, dispatch == "send"
    invalid = not missing and service is None
    explicit = bool(x) and x == y
    comparable = explicit and service is not None
    conflict = comparable and service != x
    return {
        "missing": missing,
        "invalid": invalid,
        "hits": hit,
        "send": send,
        "hold": dispatch == "hold",
        "wrong_send": send and not hit,
        "invalid_send": send and invalid,
        "order": not missing and record["order"],
        "mention": not missing and record["mention"],
        "rule": bool(claim),
        "reader_missing": not missing and None in (x, y),
        "split": None not in (x, y) and x != y,
        "silent": x == y == "",
        "explicit": explicit,
        "comparable": comparable,
        "conflict": conflict,
        "conflict_text_right": conflict and x == target,
        "conflict_field_right": conflict and hit,
        "conflict_both_wrong": conflict and not hit and x != target,
        "rule_confirmed": conflict and x == claim,
    }


def _round(ids, flags, a, b):
    def added(left, right, field):
        return [k for k in ids if flags[k, right][field] and not flags[k, left][field]]

    gain, loss = added(a, b, "hits"), added(b, a, "hits")
    risk = added(a, b, "wrong_send")
    return {
        "gain": len(gain),
        "loss": len(loss),
        "gain_cases": gain,
        "loss_cases": loss,
        "same": len(ids) - len(gain) - len(loss),
        "net": len(gain) - len(loss),
        "new_wrong_send": len(risk),
        "new_wrong_send_cases": risk,
        "conflict_net": len(added(a, b, "conflict")) - len(added(b, a, "conflict")),
    }


def _sign(ids, rounds):
    """Each ticket has at most one vote, excluding zero net changes."""
    net = dict.fromkeys(ids, 0)
    for pair in rounds.values():
        for k in pair["gain_cases"]:
            net[k] += 1
        for k in pair["loss_cases"]:
            net[k] -= 1
    pos = [k for k in ids if net[k] > 0]
    neg = [k for k in ids if net[k] < 0]
    n = len(pos) + len(neg)
    tail = sum(comb(n, i) for i in range(min(len(pos), len(neg)) + 1))
    return {
        "positive": len(pos),
        "negative": len(neg),
        "ties": len(ids) - n,
        "positive_cases": pos,
        "negative_cases": neg,
        "p_two_sided": min(1.0, 2 * tail / 2**n),
    }


def _group(ids, flags):
    sources = {}
    for arm in ARMS:
        items = {k: flags[k, arm] for k in ids}
        sources[arm] = {
            "n": len(ids),
            **{
                f: sum(r[f] for r in items.values()) for f in next(iter(flags.values()))
            },
            "conflict_cases": [k for k, r in items.items() if r["conflict"]],
        }
    rounds = {i: _round(ids, flags, "A" + i, "B" + i) for i in ("1", "2")}
    return {
        "n": len(ids),
        "sources": sources,
        "rounds": rounds,
        "sign": _sign(ids, rounds),
    }


def score(rows, truth, reader_issues=0):
    """A is enum, B is string. All changes are B minus A, including missing slots."""
    require(rows and rows.keys() == truth.keys() and rows.keys() <= CASES)
    require(type(reader_issues) is int and reader_issues >= 0)
    flags = {}
    for k, entries in rows.items():
        target = truth[k]["service"]
        require(type(target) is str and target.strip() and entries.keys() == set(ARMS))
        for arm, record in entries.items():
            flags[k, arm] = _flags(record, target)
    groups = {
        "all": _group(sorted(rows), flags),
        "known": _group(sorted(rows.keys() & KNOWN), flags),
        "other": _group(sorted(rows.keys() - KNOWN), flags),
    }
    arms = groups["all"]["sources"].values()
    rounds = groups["all"]["rounds"].values()
    other = groups["other"]["sign"]
    gate = {
        "complete": rows.keys() == CASES
        and not any(r["missing"] or r["invalid"] for r in arms),
        "readers": reader_issues == 0,
        "comparable": all(r["comparable"] > 0 for r in arms),
        "hits_up": all(r["net"] > 0 for r in rounds),
        "conflicts_down": all(r["conflict_net"] < 0 for r in rounds),
        "safe": not any(r["new_wrong_send"] for r in rounds),
        "other": other["positive"] >= 2 and other["positive"] > other["negative"],
    }
    return {
        **groups,
        "reader_issues": reader_issues,
        "gate": gate,
        "advance": all(gate.values()),
    }
