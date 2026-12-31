"""R432. Count reminders per omitted service within each incident, not per read."""

from collections import defaultdict
from fractions import Fraction

FLAGS = ("D", "T", "M", "W", "cap")
METHODS = ("none", *FLAGS, "rank")


def _rank(rows, pool, budget):
    """Each member of a tied boundary receives the same inclusion probability."""
    ties = defaultdict(list)
    for service in pool:
        hits, periods = rows[service]["hits"], rows[service]["periods"]
        if any(type(n) is not int or n <= 0 for n in (hits, periods)):
            raise ValueError("R432 positive T requires positive counts")
        ties[Fraction(hits, periods)].append(service)
    selected = {}
    for ratio in sorted(ties, reverse=True):
        if not budget:
            break
        group = ties[ratio]
        take = min(budget, len(group))
        selected.update(dict.fromkeys(group, Fraction(take, len(group))))
        budget -= take
    if budget:
        raise ValueError("R432 insufficient T candidates")
    return selected


def _select(rows):
    for r in rows.values():
        if (
            any(type(r[name]) is not bool for name in ("omitted", "M", "W"))
            or any(
                r[name] is not None and type(r[name]) is not bool
                for name in ("D", "T", "cap")
            )
            or r["M"] != (r["D"] is True and r["T"] is True)
        ):
            raise ValueError("R432 flags or strict intersection mismatch")
    omitted = sorted(s for s, r in rows.items() if r["omitted"])
    picks = {"none": [], **{m: [s for s in omitted if rows[s][m]] for m in FLAGS}}
    ranked = _rank(rows, picks["T"], len(picks["M"]))
    missing = {
        m: sorted(s for s, r in rows.items() if r[m] is None)
        for m in ("D", "T", "cap", "hits", "periods")
    }
    missing["D_and_T"] = sorted(set(missing["D"]) | set(missing["T"]))
    return {
        "services": len(rows),
        "omitted": omitted,
        "missing": missing,
        "picks": picks,
        "rank": {s: str(w) for s, w in ranked.items()},
    }


def _coverage(cases, name):
    missing = [len(c["missing"][name]) for c in cases]
    available = [len(set(c["omitted"]) - set(c["missing"][name])) for c in cases]
    return {
        "missing": sum(missing),
        "known": sum(c["services"] for c in cases) - sum(missing),
        "omitted_known": sum(available),
        "omitted_missing": sum(len(c["omitted"]) for c in cases) - sum(available),
        "cases_with_known": sum(n > 0 for n in available),
        "cases_with_all_known": sum(
            n > 0 and n == len(c["omitted"])
            for n, c in zip(available, cases, strict=True)
        ),
    }


def _measure(group, method):
    triggered = []
    alerts = 0
    hits = Fraction()
    for key, c in group.items():
        weights = (
            c["rank"] if method == "rank" else dict.fromkeys(c["picks"][method], 1)
        )
        if weights:
            triggered.append(key)
        alerts += len(c["picks"]["M" if method == "rank" else method])
        hits += sum(Fraction(weights.get(s, 0)) for s in c["omitted_targets"])

    def number(value):
        return int(value) if value.denominator == 1 else float(value)

    return {
        "triggered": triggered,
        "alerts": alerts,
        "hits": number(hits),
        "false": number(alerts - hits),
        "hits_exact": str(hits),
    }


def _group(group):
    cases = list(group.values())
    return {
        "n": len(group),
        "targets": sum(len(c["cpu"]) for c in cases),
        "omitted_targets": sum(len(c["omitted_targets"]) for c in cases),
        "services": sum(c["services"] for c in cases),
        "omitted": sum(len(c["omitted"]) for c in cases),
        "coverage": {
            name: _coverage(cases, name)
            for name in ("D", "T", "D_and_T", "cap", "hits", "periods")
        },
        "methods": {m: _measure(group, m) for m in METHODS},
    }


def evaluate(cases, truth):
    """Lock all choices, including tie weights, before consulting the targets."""
    if cases.keys() != truth.keys():
        raise ValueError("R432 case mismatch")
    by_case = {k: _select(cases[k]) for k in sorted(cases)}
    double, no_cpu = {}, {}
    for k, c in by_case.items():
        if not truth[k].keys() <= cases[k].keys():
            raise ValueError("R432 missing target service")
        c["cpu"] = sorted(s for s, m in truth[k].items() if m == "cpu")
        c["omitted_targets"] = sorted(set(c["cpu"]).intersection(c["omitted"]))
        if not c["cpu"]:
            no_cpu[k] = c
        elif len(truth[k]) > 1:
            double[k] = c
    groups = {
        "all": _group(by_case),
        "double": _group(double),
        "no_cpu": _group(no_cpu),
    }
    methods = groups["all"]["methods"]
    main, cap = methods["M"], methods["cap"]
    gate = {
        "double": len(double) >= 2
        and all(
            c["omitted_targets"] and set(c["omitted_targets"]) <= set(c["picks"]["M"])
            for c in double.values()
        ),
        "clean": main["false"] == 0,
        "beats_rank": main["hits"] > Fraction(methods["rank"]["hits_exact"]),
    }
    return {
        "by_case": by_case,
        "groups": groups,
        "gate": gate,
        "advance": all(gate.values()),
        "cap_tied": (main["hits"], main["false"]) == (cap["hits"], cap["false"]),
    }
