"""Offline sensitivity of the existing recovery decision to a change of route mix."""

from __future__ import annotations

from fractions import Fraction

from triage import observation_stats, remediate, route_snapshot, traffic_scope

_SLOW_LIMIT = Fraction(1, 50)


def _compatible(before, after):
    if not all(
        type(stats) is dict
        and stats.get("observation_revision") == traffic_scope.OBSERVATION_REVISION
        and remediate.reliable_observation(stats)
        for stats in (before, after)
    ):
        return False
    return all(before.get(k) == after.get(k) for k in ("summary_revision", "seconds_basis"))


def _page(stats, prefix):
    # A v5 aggregate retains these three classes. Redirects are unobserved
    # here even if a caller also happens to have a full route table.
    counts = [stats[f"{prefix}_get_{k}xx"] for k in (2, 4, 5)]
    return [counts[-1], sum(counts)]


def _rate(before, after):
    old, size = before
    new, total = after
    if not size:
        return "no_baseline" if total else "absent"
    if not total:
        return "no_followup"
    if not old and new:
        return "new_failure"
    if new * size > 2 * old * total:
        return "more_than_double"
    if new * size > old * total:
        return "higher"
    if new * size < old * total:
        return "lower"
    return "same"


def _pages(before, after):
    pages = {}
    for prefix, path in (("home", "GET /"), ("cart", "GET /cart")):
        old, new = _page(before, prefix), _page(after, prefix)
        pages[path] = {"before": old, "after": new, "rate": _rate(old, new)}
    return pages


def _ratio(value):
    return [value.numerator, value.denominator]


def _routes(before, after, left, right):
    for stats, table in ((before, left), (after, right)):
        if table is not None and not route_snapshot.validate(stats, table):
            return {"state": "unverified"}
    if left is None or right is None:
        return {"state": "unavailable"}

    # Standardize on the original observed traffic distribution. A missing
    # route has no measured post rate, so bound it by [0, 1] without imputing.
    weighted = Fraction(0)
    uncovered = 0
    rows = {}
    for label in route_snapshot.ROUTES:
        a, b = left["routes"][label], right["routes"][label]
        if not a["n"] and not b["n"]:
            continue
        if b["n"]:
            weighted += Fraction(a["n"] * b["ge180"], b["n"])
        else:
            uncovered += a["n"]
        rows[label] = {"before": [a["ge180"], a["n"]], "after": [b["ge180"], b["n"]]}
    low = weighted / before["requests"]
    high = (weighted + uncovered) / before["requests"]
    gate = "pass" if high <= _SLOW_LIMIT else "fail" if low > _SLOW_LIMIT else "unknown"
    return {
        "state": "checked",
        "slow": rows,
        "uncovered": uncovered,
        "lower": _ratio(low),
        "upper": _ratio(high),
        "slow_gate": gate,
    }


def compare(before, after, *, before_routes=None, after_routes=None):
    """Compare two reliable, like-for-like polls without revising either result.

    Supply only snapshots collected with these exact polls. Aggregate checks
    cannot distinguish a substituted table with the same global totals.
    """
    if not _compatible(before, after):
        return {"state": "unverified"}
    return {
        "state": "checked",
        "http": {
            "before_recovered": observation_stats.recovered(before),
            "after_recovered": observation_stats.recovered(after),
            "improved": remediate.improved(before, after),
            "before_slow": [before["slow_180ms"], before["requests"]],
            "after_slow": [after["slow_180ms"], after["requests"]],
        },
        "pages": _pages(before, after),
        "routes": _routes(before, after, before_routes, after_routes),
    }
