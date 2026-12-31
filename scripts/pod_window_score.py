"""R362. Compare restored Pod counters against contemporaneous lists and unions."""

from fractions import Fraction


def _positives(rows):
    if not rows:
        return None
    rates = {}
    for row in rows:
        name, h, n = row["service"], row["hits"], row["periods"]
        if h is None or n is None:
            continue
        if not 0 <= h <= n or n == 0 or name in rates:
            raise ValueError("invalid or duplicate Pod counters")
        rates[name] = Fraction(h, n)
    return sorted((s for s in rates if rates[s]), key=lambda s: (-rates[s], s))


def _lists(ballots, ranked):
    legs = {}
    short = []
    for arm in "LPW":
        legs[arm] = [
            None if (p := ballots.get(f"{arm}{i}")) is None else set(p) for i in (1, 2)
        ]
    for arm in "LP":
        union = legs[arm + "_all"] = []
        matched = legs[arm + "_rank"] = []
        for i, (base, w) in enumerate(zip(legs[arm], legs["W"], strict=True), 1):
            available = base is not None and ranked is not None
            union.append(base.union(ranked) if available else None)
            if not available or w is None:
                matched.append(None)
                continue
            k = len(w - base)
            pool = [s for s in ranked if s not in base]
            if len(pool) < k:
                short.append((arm + "_rank", i))
            matched.append(base.union(pool[:k]))
    return legs, short


def _arm():
    return {
        "n": 0,
        "exact": [],
        "stable": [],
        "false": [],
        "empty": [],
        "invalid": [],
        "short": [],
        "picks": {},
    }


def _changes():
    return {"added": [], "lost": [], "extra": [], "removed": []}


def _record(out, key, before, after, targets):
    added, lost = after - before, before - after
    for label, names in (
        ("added", added & targets),
        ("lost", lost & targets),
        ("extra", added - targets),
        ("removed", lost - targets),
    ):
        out[label].extend([*key, s] for s in sorted(names))


def evaluate(choices, truth, rows):
    """Count stable hits by case and service. Missing ballots cannot produce gains."""
    arms = {a: _arm() for a in ("L", "P", "W", "L_all", "P_all", "L_rank", "P_rank")}
    changes = {a: {"each": _changes(), "stable": _changes()} for a in "LP"}
    recovered, other_missing = [], []
    for case in sorted(truth):
        targets = set(truth[case])
        cpu = {s for s in targets if truth[case][s] == "cpu"}
        legs, short = _lists(choices.get(case, {}), _positives(rows.get(case)))
        for arm, i in short:
            arms[arm]["short"].append([case, i])
        stable = {}
        for arm, pair in legs.items():
            result = arms[arm]
            result["picks"][case] = [sorted(p) if p is not None else None for p in pair]
            for i, p in enumerate(pair, 1):
                if not p:
                    result["invalid" if p is None else "empty"].append([case, i])
            if None in pair:
                continue
            keep = stable[arm] = pair[0] & pair[1]
            result["stable"].extend([case, s] for s in sorted(keep & targets))
            result["false"].extend([case, s] for s in sorted(keep - targets))
            if pair[0] == pair[1] == targets:
                result["exact"].append(case)
                result["n"] += 1

        for arm in "LP":
            for i, (base, w) in enumerate(zip(legs[arm], legs["W"], strict=True), 1):
                if base is not None and w is not None:
                    _record(changes[arm]["each"], [case, i], base, w, targets)
            if arm in stable and "W" in stable:
                _record(
                    changes[arm]["stable"], [case], stable[arm], stable["W"], targets
                )
        if "P" in stable and "W" in stable:
            found = (stable["W"] & cpu) - legs["P"][0] - legs["P"][1]
            recovered.extend([case, s] for s in sorted(found))
        if len(targets) == 2:
            others = targets - cpu - stable.get("W", set())
            other_missing.extend([case, s] for s in sorted(others))

    checks = {
        "valid": not any(a["invalid"] for a in arms.values()),
        "two_cases": len({k for k, _ in recovered}) >= 2,
        "two_services": len({s for _, s in recovered}) >= 2,
        "retain_other": not other_missing,
        "retain_true": not any(c["stable"]["lost"] for c in changes.values()),
        "no_new_false": not any(c["stable"]["extra"] for c in changes.values()),
        **{
            f"beats_{a}": arms["W"]["n"] > arms[a]["n"]
            for a in ("L", "P", "L_all", "P_all")
        },
    }
    return {
        "arms": arms,
        "changes": changes,
        "recovered": recovered,
        "other_missing": other_missing,
        "checks": checks,
        "advance": all(checks.values()),
    }
