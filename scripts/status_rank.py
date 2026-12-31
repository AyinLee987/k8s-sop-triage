"""R336. Rank services without labels, then compare two frozen rankings."""

from fractions import Fraction

SCOPES = ("main", "known", "no_unknown", "has_child")
COUNTS = ("volume", "miss", "errors", "growth")


def _winner(scores):
    top = max(scores.values(), default=0)
    if top <= 0:
        return None
    best = [name for name, value in scores.items() if value == top]
    return best[0] if len(best) == 1 else None


def _check_window(window):
    for scope in SCOPES:
        n, errors, leaf = window[scope]
        if not (
            all(type(v) is int for v in (n, errors, leaf))
            and 0 <= leaf <= errors <= n <= window["main"][0]
        ):
            raise ValueError("inconsistent span counts")


def rank(services):
    """Apply each scope's sample floor before comparing exact increases."""
    counts = {key: {} for key in COUNTS}
    rates = {scope: {"E": {}, "F": {}} for scope in SCOPES}
    for name, (before, after) in services.items():
        _check_window(before)
        _check_window(after)
        for scope in SCOPES:
            n0, e0, f0 = before[scope]
            n1, e1, f1 = after[scope]
            if min(n0, n1) < 30:
                continue
            rates[scope]["E"][name] = Fraction(e1, n1) - Fraction(e0, n0)
            rates[scope]["F"][name] = Fraction(f1, n1) - Fraction(f0, n0)
            if scope == "main":
                counts["volume"][name] = n1 - n0
                counts["miss"][name] = (n1 - after["known"][0]) - (
                    n0 - before["known"][0]
                )
                counts["errors"][name] = e1
                counts["growth"][name] = e1 - e0
    return {
        **{key: _winner(scores) for key, scores in counts.items()},
        **{
            scope: {key: _winner(scores) for key, scores in pair.items()}
            for scope, pair in rates.items()
        },
    }


def compare(base, candidate, truth):
    """Count abstention transitions separately from changes to explicit choices."""
    if base.keys() != candidate.keys() or base.keys() != truth.keys():
        raise ValueError("ticket sets differ")
    if any(not isinstance(v, str) or not v.strip() for v in truth.values()):
        raise ValueError("missing target service")

    def answered(choices):
        if any(
            v is not None and (not isinstance(v, str) or not v.strip())
            for v in choices.values()
        ):
            raise ValueError("invalid service choice")
        return {k for k, choice in choices.items() if choice is not None}

    e, f = answered(base), answered(candidate)
    e_hit = {k for k in e if base[k] == truth[k]}
    f_hit = {k for k in f if candidate[k] == truth[k]}
    both = e & f
    gained, lost = f_hit - e_hit, e_hit - f_hit
    services = sorted({truth[k] for k in gained})
    net = len(gained) - len(lost)
    return {
        "all": {"n": len(truth), "E": len(e_hit), "F": len(f_hit)},
        "both": {"n": len(both), "E": len(e_hit & both), "F": len(f_hit & both)},
        "answered": {"E": len(e), "F": len(f)},
        "fixed": sorted(gained & both),
        "broken": sorted(lost & both),
        "resolved": sorted(gained - both),
        "dropped": sorted(lost - both),
        "net": net,
        "services": services,
        "passed": net >= 2 and len(services) >= 2 and not lost,
    }
