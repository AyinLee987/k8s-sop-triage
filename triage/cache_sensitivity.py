"""Conditional input cost bounds under unknown placement of cache hits."""

from fractions import Fraction

BASIS = 10_000


def _rate(value):
    if type(value) is not int or not 0 <= value <= BASIS:
        raise ValueError("expected basis points from 0 through 10000")
    return Fraction(value, BASIS)


def bounds(parts, *, cached_bp, loss_bp):
    """Each part has its own cached, uncached, removed counts.

    The number of removed hits x is bounded independently for each part.
    The savings slope in x is -(1 - price) * (1 - loss), always nonpositive.
    Measure in units of one uncached input token, with no intermediate rounding.
    """
    price, loss = _rate(cached_bp), _rate(loss_bp)
    if not isinstance(parts, list) or not parts:
        raise ValueError("expected nonempty segments")
    hits = removed = least = most = 0
    for part in parts:
        if (
            not isinstance(part, (tuple, list))
            or len(part) != 3
            or not all(type(n) is int and n >= 0 for n in part)
        ):
            raise ValueError("expected three nonnegative counts per segment")
        c, u, d = part
        if d > c + u:
            raise ValueError("infeasible removal")
        hits += c
        removed += d
        least += max(0, d - u)
        most += min(c, d)

    def saved(x):
        return removed - (1 - price) * (x + loss * (hits - x))

    return {
        "min_removed_hits": least,
        "max_removed_hits": most,
        "min_saved": saved(most),
        "max_saved": saved(least),
    }


def scenarios(runs, *, cached_bp, loss_points, extra_per_run=0):
    """Each run contains one or more independently constrained input segments.

    Hold runs with no removals unchanged. Apply extra cost once per changed run.
    Fractions used for pricing are converted to decimals only for presentation.
    """
    price = _rate(cached_bp)
    if (
        type(extra_per_run) is not int
        or extra_per_run < 0
        or not isinstance(runs, list)
        or not runs
        or not isinstance(loss_points, (list, tuple))
        or not loss_points
    ):
        raise ValueError("expected an overhead, runs and cache scenarios")
    for loss in loss_points:
        _rate(loss)
    active = []
    baseline = Fraction()
    for run in runs:
        bounds(run, cached_bp=cached_bp, loss_bp=0)
        baseline += sum(c * price + u for c, u, _ in run)
        if any(d for _, _, d in run):
            active.append(run)
    parts = [part for run in active for part in run] or [(0, 0, 0)]
    extra = extra_per_run * len(active)
    no_loss = bounds(parts, cached_bp=cached_bp, loss_bp=0)
    all_loss = bounds(parts, cached_bp=cached_bp, loss_bp=BASIS)

    def threshold(field):
        # Largest loss share in [0,1] that still breaks even. None if even zero loss is too much.
        gross = no_loss[field] - extra
        if gross < 0:
            return None
        penalty = no_loss[field] - all_loss[field]
        return 100.0 if penalty <= gross else round(float(100 * gross / penalty), 6)

    def percent(net):
        return round(float(100 * net / baseline), 6) if baseline else None

    def at(loss):
        result = bounds(parts, cached_bp=cached_bp, loss_bp=loss)
        low, high = result["min_saved"] - extra, result["max_saved"] - extra
        per_run = [bounds(run, cached_bp=cached_bp, loss_bp=loss) for run in active]
        return {
            "loss_bp": loss,
            "saved_min": float(low),
            "saved_max": float(high),
            "input_saving_pct_min": percent(low),
            "input_saving_pct_max": percent(high),
            "changed_runs_always_cheaper": sum(item["min_saved"] > extra_per_run for item in per_run),
            "changed_runs_always_costlier": sum(item["max_saved"] < extra_per_run for item in per_run),
        }

    return {
        "runs": len(runs),
        "changed_runs": len(active),
        "cached_price_bp": cached_bp,
        "extra_per_changed_run": extra_per_run,
        "baseline_input_cost": float(baseline),
        "removed": sum(part[2] for part in parts),
        "removed_hits_min": no_loss["min_removed_hits"],
        "removed_hits_max": no_loss["max_removed_hits"],
        "break_even_loss_pct_min": threshold("min_saved") if active else None,
        "break_even_loss_pct_max": threshold("max_saved") if active else None,
        "scenarios": [at(loss) for loss in sorted(set(loss_points))],
    }
