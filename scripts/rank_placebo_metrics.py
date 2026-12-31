"""R382. Evaluate sealed, equal-budget queues on paired replay decisions."""

from fractions import Fraction

METHODS = ("priority", "repeat", "before", "after", "redis", "disjoint", "original")


def _validate(cases, queues):
    if not cases or queues.keys() != set(METHODS):
        raise ValueError("expected tickets and all seven queues")
    sizes = set()
    for ids in queues.values():
        if (
            not isinstance(ids, list)
            or len(set(ids)) != len(ids)
            or not set(ids) <= cases.keys()
        ):
            raise ValueError("invalid or duplicate ticket")
        sizes.add(len(ids))
    if len(sizes) != 1:
        raise ValueError("unequal budgets")
    for case in cases.values():
        if not isinstance(case.get("service"), str) or not case["service"].strip():
            raise ValueError("missing label")
        for source in ("first", "plain", "extra"):
            rec = case.get(source)
            if (
                not isinstance(rec, dict)
                or not isinstance(rec.get("service"), str)
                or not rec["service"].strip()
                or rec.get("dispatch") not in ("send", "hold")
            ):
                raise ValueError("expected three complete decisions per ticket")
    return sizes.pop()


def _outcomes(cases, selected, fallback):
    hit, send = set(), set()
    for k, row in cases.items():
        rec = row["extra" if k in selected else fallback]
        if rec["service"] == row["service"]:
            hit.add(k)
        if rec["dispatch"] == "send":
            send.add(k)
    return {
        "hits": hit,
        "send": send,
        "send_right": send & hit,
        "send_wrong": send - hit,
        "hold": cases.keys() - send,
    }


def _changes(base, current):
    wrong = base["send_wrong"]
    return {
        "gain": current["hits"] - base["hits"],
        "loss": base["hits"] - current["hits"],
        "new_wrong": current["send_wrong"] - wrong,
        "hold_to_wrong": base["hold"] & current["send_wrong"],
        "fixed_wrong": wrong & current["send_right"],
        "withdrawn_wrong": wrong & current["hold"],
    }


def _expected(cases, fallback, k, reference, first):
    # Each ticket has marginal inclusion probability k/n, without replacement.
    # Every count below is additive, including changes against a fixed queue.
    def totals(selected):
        outcome = _outcomes(cases, selected, fallback)
        return {
            **outcome,
            **_changes(reference, outcome),
            **{"first_" + a: v for a, v in _changes(first, outcome).items()},
        }

    low, high = totals(set()), totals(cases.keys())
    n = len(cases)
    result = {}
    for name in low:
        value = Fraction((n - k) * len(low[name]) + k * len(high[name]), n)
        result[name] = [value.numerator, value.denominator]
    net = Fraction(*result["gain"]) - Fraction(*result["loss"])
    result["net"] = [net.numerator, net.denominator]
    return result


def _report(cases, queues, fallback, first):
    base = set(queues["priority"])
    reference = _outcomes(cases, base, fallback)
    methods = {}
    for name in METHODS:
        chosen = set(queues[name])
        outcome = _outcomes(cases, chosen, fallback)
        changes = _changes(reference, outcome)
        methods[name] = {
            **{k: len(v) for k, v in outcome.items()},
            "entered": sorted(chosen - base),
            "displaced": sorted(base - chosen),
            "net": len(changes["gain"]) - len(changes["loss"]),
            **{k: sorted(v) for k, v in changes.items()},
            "vs_first": {k: sorted(v) for k, v in _changes(first, outcome).items()},
            "old_wrong": {
                key: {
                    "selected": key in chosen,
                    "service": cases[key]["extra" if key in chosen else fallback][
                        "service"
                    ],
                    "send": key in outcome["send"],
                    "hit": key in outcome["hits"],
                }
                for key in sorted(first["send_wrong"])
            },
        }
    return {
        "methods": methods,
        "random": _expected(cases, fallback, len(base), reference, first),
    }


def measure(cases, queues):
    """Compare each queue with priority under the same unselected-ticket policy."""
    budget = _validate(cases, queues)
    first = _outcomes(cases, set(), "first")
    reports = {key: _report(cases, queues, key, first) for key in ("plain", "first")}
    methods = reports["plain"]["methods"]
    main = methods["repeat"]
    gains = sorted(set(main["entered"]) & set(main["gain"]))
    services = sorted({cases[k]["first"]["service"] for k in gains})
    gates = {
        "two_more": main["net"] >= 2,
        "no_new_wrong": not main["new_wrong"],
        "beats_before": main["hits"] > methods["before"]["hits"],
        "beats_after": main["hits"] > methods["after"]["hits"],
        "cross_service": len(services) >= 2,
        "distinct_redis": set(queues["repeat"]) != set(queues["redis"]),
    }
    return {
        "n": len(cases),
        "budget": budget,
        "old_wrong": sorted(first["send_wrong"]),
        **reports,
        "decision": {
            "entered_gains": gains,
            "gain_services": services,
            "gates": gates,
            "advance": all(gates.values()),
        },
    }
