"""R336. Count explicit errors and errors without a failing direct child per service."""

from __future__ import annotations

WIDTH_US = 600 * 1_000_000

# Compute multiplicity before selecting the time windows. Aggregate siblings
# before the join so that each parent contributes at most once in each cohort.
_QUERY = """
with identified as (
    select traceID t, spanID s, parentSpanID p, serviceName svc, startTime ts,
           try_cast(statusCode as double) code,
           count(*) over (partition by traceID, spanID) copies
    from raw
), observed as (
    select t, s, p, svc, cast(ts >= ? as int) w,
           coalesce(copies = 1 and length(trim(cast(t as varchar))) > 0
                               and length(trim(cast(s as varchar))) > 0, false) as ok_span,
           coalesce(isfinite(code), false) as is_known,
           code
    from identified
    where ts >= ? and ts < ?
), spans as (
    select *, is_known and code <> 0 and code not between 200 and 399 as failed
    from observed
), children as (
    select w,t,p, bool_or(failed) as child_error, bool_or(not is_known) as child_unknown
    from spans
    where ok_span and p <> s
    group by w,t,p
), flags as (
    select x.svc, x.w, x.ok_span, x.is_known, x.failed,
           x.failed and not coalesce(c.child_error, false) as leaf,
           c.p is not null as has_child,
           coalesce(c.child_unknown, false) as unknown_child
    from spans x left join children c on x.w=c.w and x.t=c.t and x.s=c.p
)
select svc, w, ok_span,
       [count(*), countif(failed), countif(leaf)],
       [countif(is_known), countif(failed), countif(leaf)],
       [countif(not unknown_child), countif(not unknown_child and failed),
        countif(not unknown_child and leaf)],
       [countif(has_child), countif(has_child and failed), countif(has_child and leaf)]
from flags group by svc, w, ok_span order by svc, w, ok_span
"""


def _counts(main, known, no_unknown, has_child):
    return {
        "main": main,
        "known": known,
        "no_unknown": no_unknown,
        "has_child": has_child,
        "no_child_n": main[0] - has_child[0],
        "no_child_err": main[1] - has_child[1],
        "unknown_child_n": main[0] - no_unknown[0],
        "unknown_child_err": main[1] - no_unknown[1],
    }


def _empty():
    return _counts(*([0, 0, 0] for _ in range(4)))


def count(db, split):
    """Count spans starting in either half-open window, without altering the raw view."""
    boundary = split * 1_000_000
    bounds = [boundary, boundary - WIDTH_US, boundary + WIDTH_US]
    services, invalid = {}, [0, 0]
    for name, window, valid, main, known, no_unknown, has_child in db.execute(
        _QUERY, bounds
    ).fetchall():
        if name not in services:
            services[name] = [_empty(), _empty()]
        if valid:
            services[name][window] = _counts(main, known, no_unknown, has_child)
        else:
            invalid[window] += main[0]
    return {"services": services, "invalid": invalid}
