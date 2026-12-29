"""Audit candidate rows at two disputed intervals. No cross-service ID inference."""

import itertools
import json

from scripts import harness_session as h
from scripts import incident_blind
from scripts import incident_page_coverage as pages
from triage.log_time import NS, timestamp_ns


def require(ok):
    if not ok:
        raise ValueError("unverified interval")


def band(lo, hi, t, resolution):
    """Return nominal, definite and possible inclusion for [lo, hi) at ns endpoints."""
    require(lo < hi and resolution > 0)
    return (
        lo <= t < hi,
        lo <= t and t + resolution <= hi,
        t < hi and t + resolution > lo,
    )


def records(source, app, queries):
    (key,) = [
        name
        for name in source["logs"]
        if name.startswith(app + "-") and name.endswith(" server")
    ]
    lines = source["logs"][key].splitlines()
    seen = {
        i
        for q in queries
        for start, end in q["streams"].get(key, [])
        for i in range(start, end + 1)
    }
    require(seen == set(range(1, len(lines) + 1)))
    for line in lines:
        stamp, body = line.split(" ", 1)
        if not body.startswith("{"):
            require(
                body.startswith(
                    (
                        "env platform is either empty or invalid",
                        "(node:1) DeprecationWarning:",
                        "(Use `node ",
                    )
                )
            )
            continue
        prefix = timestamp_ns(stamp)
        require(prefix is not None)
        yield prefix, json.loads(body)


def requests(rows):
    pending = {}
    finished = set()
    for prefix, r in rows:
        if r.get("message") not in ("request started", "request complete"):
            continue
        key = r["http.req.id"]
        path = (r["http.req.method"], r["http.req.path"])
        a = timestamp_ns(r["timestamp"])
        require(a is not None and key not in finished)
        if r["message"] == "request started":
            require(key not in pending)
            pending[key] = (path, a, prefix)
            continue
        require(key in pending)
        first, lo, start = pending.pop(key)
        require(first == path and lo < a and start <= prefix)
        finished.add(key)
        yield path, ((lo, a), (start, prefix))
    require(not pending)


def intervals(rows, path, second):
    matches = [
        (i, t)
        for i, (p, t) in enumerate(rows)
        if p == ("GET", path) and t[0][0] // NS == second // NS
    ]
    require(len(matches) == 1)
    idx, span = matches[0]
    for n, (start, end) in enumerate(span):
        require(start < end)
        yield (
            (start, end),
            sum(
                i != idx and t[n][0] < end and start < t[n][1]
                for i, (_, t) in enumerate(rows)
            ),
        )


def measure(source, pairs, path, second):
    # Both sessions had the full two container streams at the first handoff.
    audit = pages.audit(source, pairs)
    stop = next(r["issued"] for r, _, _ in pairs if r["tool"] == "handoff" and r["ok"])
    queries = [q for q in audit["queries"] if q["issued"] < stop]
    windows = list(
        intervals(list(requests(records(source, "frontend", queries))), path, second)
    )
    conversions = []
    for prefix, r in records(source, "currencyservice", queries):
        if r.get("message") == "conversion request successful":
            require(
                set(r) == {"time", "severity", "pid", "hostname", "name", "message"}
                and type(r["time"]) is int
            )
            conversions.append((r["time"] * 10**6, prefix))
    result = []
    prior_cart = None
    for n, ((start, end), overlap) in enumerate(windows):
        for k, step in enumerate((10**6, 1)):
            counts = [band(start, end, t[k], step) for t in conversions]
            nominal, minimum, maximum = map(sum, zip(*counts, strict=True))
            chosen = [t for t, c in zip(conversions, counts, strict=True) if c[0]]
            d = {
                "interval": n,
                "conversion": k,
                "start_ns": start - second,
                "end_ns": end - second,
                "overlap": overlap,
                "rows": nominal,
                "min": minimum,
                "max": maximum,
            }
            if path == "/cart":
                require(prior_cart is None or chosen == prior_cart)
                prior_cart = chosen
                d["gaps_ns"] = [
                    [b[j] - a[j] for a, b in itertools.pairwise(chosen)] for j in (0, 1)
                ]
            result.append(d)
    return result


def audit_cases(corpus, actors):
    source = incident_blind.run.alias_objects(h.get(corpus))
    incident_blind.run.validate(source)
    actors = actors.resolve()
    out = {}
    for label, path, sec in (("M", "/", "21"), ("J", "/cart", "07")):
        pairs = incident_blind.checked(
            actors / incident_blind.mapping()[label], source, paged=True
        )
        out[label] = measure(
            source, pairs, path, timestamp_ns(f"2026-12-28T23:25:{sec}Z")
        )
    return out
