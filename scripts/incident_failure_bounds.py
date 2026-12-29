"""Bound non-checkout failures from cumulative Locust output actually returned to an operator.

This is a claim about the last printed aggregate, conditional on a single run
with consistent, nonresetting counters. It cannot link failures to frontend IDs.
"""

from __future__ import annotations

from dataclasses import dataclass

from triage import locust_pages as locust
from triage.log_time import timestamp_ns


def require(ok):
    if not ok:
        raise ValueError("unknown counter alignment")


@dataclass(frozen=True)
class Point:
    t: int
    n: int
    fails: int


def series(body, total):
    result = []
    for i, line in enumerate(body.splitlines(), 1):
        stamp, sep, text = line.partition(" ")
        if ("Aggregated" if total else "/cart/checkout") not in text:
            continue
        instant = timestamp_ns(stamp)
        require(sep and instant is not None)
        item = locust._row(text, i, total=total)
        if (
            total
            and item is None
            and text
            == locust._format(
                "", "Aggregated", "0", "0(0.00%)", "0", "0", "0", "0", "0.00", "0.00"
            )
        ):
            point = Point(instant, 0, 0)
        else:
            require(
                item is not None
                and item[0]
                == (("", "Aggregated") if total else ("POST", "/cart/checkout"))
            )
            point = Point(instant, item[1]["n"], item[1]["failures"])
        if result:
            prev = result[-1]
            require(
                point.t > prev.t and 0 <= point.fails - prev.fails <= point.n - prev.n
            )
        result.append(point)
    require(result)
    return result


def bound(first, checkout=None, aggregate=None):
    """An omitted stream never contributes values from its withheld continuation."""
    c0 = series(first, False)
    a0 = series(first, True)
    require(a0[0].n == 0)
    c = c0 if checkout is None else series(checkout, False)
    a = a0 if aggregate is None else series(aggregate, True)
    require(c[: len(c0)] == c0 and a[: len(a0)] == a0)
    # For observations at unequal times a later total still bounds a preceding route.
    # Every such route failure is counted against all subsequent total failure counts.
    step = 0
    latest = None
    for point in a:
        while step < len(c) and c[step].t < point.t:
            latest = c[step]
            step += 1
        if latest is not None:
            require(0 <= point.fails - latest.fails <= point.n - latest.n)
    if aggregate is None:
        return None
    require(latest is not None)
    limit = a[-1].fails - latest.fails
    # A future route row is optional. If present, it bounds the route at the total.
    floor = max(0, a[-1].fails - c[step].fails) if step < len(c) else 0
    require(0 <= floor <= limit)
    return floor, limit


def experiment(source, pairs):
    """Use the private source to audit identity and the last complete block, never for withheld values."""
    from scripts import incident_page_coverage as cov

    (name,) = [
        key
        for key in source["logs"]
        if key.startswith("loadgenerator-") and key.endswith(" main")
    ]
    (pod,) = [
        p
        for p in source["resources"]["pods"]
        if p["metadata"]["name"] == name.split()[0]
    ]
    (status,) = pod["status"]["containerStatuses"]
    require(
        status["name"] == "main" and status["ready"] and status["restartCount"] == 0
    )
    started = timestamp_ns(status["state"]["running"]["startedAt"])
    page = source["logs"][name]
    lines = page.splitlines()
    require(started is not None and started <= timestamp_ns(lines[0].split()[0]))
    require("Starting Locust 2.33.2" in lines[0] and page.count("Starting Locust") == 1)
    require(not any("reset" in line.lower() for line in lines))
    actions = cov.audit(source, pairs)
    requests = [q for q in actions["queries"] if name in q["streams"]]
    before, route, site = requests
    raw = {r["issued"]: text for r, text, _ in pairs}
    phases = [r["issued"] for r, _, _ in pairs if r["tool"] == "handoff" and r["ok"]]
    require(
        len(phases) == 2
        and before["issued"] < phases[0] < route["issued"] < site["issued"] < phases[1]
    )
    require(before["batch"] < route["batch"] < site["batch"])
    require(
        0 < before["remaining"]
        and before["streams"][name] == [[1, before["log_lines"]]]
    )
    for query, tag in ((route, "/cart/checkout"), (site, "Aggregated")):
        require(query["arguments"].get("include") == tag and not query["remaining"])
        require(raw[query["issued"]] == "\n".join(x for x in lines if tag in x))
    base = raw[before["issued"]]
    checkout = raw[route["issued"]]
    aggregate = raw[site["issued"]]
    require(base.rsplit("\n", 1)[0] == "\n".join(lines[: before["log_lines"]]))
    first_c = series(base, False)
    first_a = series(base, True)
    c = series(checkout, False)
    a = series(aggregate, True)
    # Extra validation for the experimenter. Remove even the table footer and
    # route order from the inputs to bound() unless they appeared in a receipt.
    headers = [
        i for i, line in enumerate(lines) if line.partition(" ")[2] == locust._HEADER
    ]
    require(len(a) == len(headers))
    last = locust._table(
        [line.partition(" ")[2] for line in lines[headers[-1] : headers[-1] + 18]],
        headers[-1] + 1,
    )
    require(last is not None)
    require(
        not any(line.partition(" ")[2].strip() for line in lines[headers[-1] + 18 :])
    )
    for key, x in (("checkout", c[-1]), ("total", a[-1])):
        require((x.n, x.fails) == (last[key]["n"], last[key]["failures"]))
        require(timestamp_ns(lines[last[key]["line"] - 1].split()[0]) == x.t)
    results = []
    for route_on, site_on in [
        (False, False),
        (True, False),
        (False, True),
        (True, True),
    ]:
        value = bound(
            base, checkout if route_on else None, aggregate if site_on else None
        )
        results.append(
            {
                "checkout": route_on,
                "aggregate": site_on,
                "other_failure_bounds": None if value is None else list(value),
            }
        )
    return {
        "read_numbers": [q["issued"] for q in requests],
        "batches": [q["batch"] for q in requests],
        "rows": [len(c), len(a)],
        "previous": [[p.n, p.fails] for p in (first_c[-1], first_a[-1])],
        "latest": [[p.n, p.fails] for p in (c[-1], a[-1])],
        "printed_delta_ns": a[-1].t - c[-1].t,
        "last_table_checked": True,
        "arms": results,
    }
