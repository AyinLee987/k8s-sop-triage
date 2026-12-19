"""Native loopback-only check of multi-Pod queries, using synthetic streams exclusively."""

from __future__ import annotations

import argparse
import json
import time
from math import isfinite
from pathlib import Path

from . import check, pod_slow
from .local_loki import VERSION, local_loki

SECOND = 10**9
_RAW = 'sum(count_over_time({namespace="boutique", app="frontend", container="server"} [12m]))'


def _require(test):
    if not test:
        raise ValueError("unexpected per-Pod metric on synthetic input")


def _push(server, streams):
    payload = []
    for pod, values in streams.items():
        labels = {"namespace": "boutique", "app": "frontend", "container": "server"}
        if pod is not None:
            labels["pod"] = pod
        payload.append({"stream": labels, "values": values})
    status, _ = server.http("/loki/api/v1/push", {"streams": payload})
    _require(status == 204)


def _vector(server, expr, stamp, *, pooled=False, ratio=False):
    by_key = {}
    for item in server.vector(expr, stamp):
        labels = item["metric"]
        _require(labels == {} if pooled else set(labels) == {"pod"} and bool(labels["pod"]))
        pod = labels.get("pod")
        value = float(item["value"][1])
        _require(pod not in by_key and isfinite(value))
        if ratio:
            _require(0 <= value <= 1)
            by_key[pod] = value
        else:
            _require(0 < value < 2**53 and value.is_integer())
            by_key[pod] = int(value)
    return by_key


def _read(server, stamp, scope):
    labels = {}
    missing = {}
    queries = pod_slow.expressions(scope)
    for k, q in queries.items():
        if k == "ratio":
            continue
        pooled = k.startswith("unassigned_")
        (missing if pooled else labels)[k.removeprefix("unassigned_")] = _vector(
            server, q, stamp, pooled=pooled
        )
    result = pod_slow.summarize(labels)
    unknown = pod_slow.summarize(missing).get(None)
    ratios = _vector(server, queries["ratio"], stamp, ratio=True)
    _require(ratios == {k: v["slow"] / v["total"] for k, v in result.items()})
    if scope == "alert":
        expr = check.expressions()[check.SLOW]
        slow, total = pod_slow._split(expr)
        sums = {}
        for name, q in (("slow", slow), ("total", total)):
            n = sum(labels[name].values()) + sum(missing[name].values())
            _require(server.query(q, stamp) == ([n] if n else []))
            sums[name] = n
        s, n = sums["slow"], sums["total"]
        _require(server.query(expr, stamp) == ([s / n] if 20 * s > n else []))
    return {"pods": result, "unassigned": unknown}


def _rows(slow, n):
    return [
        {**check.completed(str(i), ms=180 if i < slow else 179, path="/cart"), "http.req.method": "POST"}
        for i in range(n)
    ]


def fixtures():
    a, b = "frontend-a", "frontend-b"
    for slow in (3, 2, 1):
        yield (
            f"balanced_{slow}",
            {a: _rows(slow, 40), b: _rows(4 - slow, 40)},
            {a: (slow, 40), b: (4 - slow, 40)},
        )
    for n in (19, 18):
        yield f"dilution_{n}", {a: _rows(1, 1), b: _rows(0, n)}, {a: (1, 1), b: (0, n)}
    yield (
        "absent",
        {
            a: [
                check.completed("probe", ms=199, path=check.HEALTH),
                check.completed("test", session=check.PROBE),
                check.completed("broken", ms="bad"),
                '{"message":"request complete",',
            ]
        },
        {},
    )
    yield (
        "labels",
        {
            a: [{**_rows(1, 1)[0], "pod": b}],
            b: [{**_rows(0, 1)[0], "pod": a}],
            None: [{**_rows(1, 1)[0], "pod": b}],
        },
        {a: (1, 1), b: (0, 1), None: (1, 1)},
    )
    yield "many_ids", {a: _rows(26, 501), b: _rows(1, 10)}, {a: (26, 501), b: (1, 10)}
    times = [12, 99, 100, 179, 179.9, 180, 180.1, 999, 1000]
    yield (
        "bands",
        {
            a: [{**r, "http.resp.took_ms": t} for r, t in zip(_rows(0, len(times)), times, strict=True)]
            + [
                {**check.completed("get", ms=500, path="/cart"), "http.req.method": "GET"},
                {**check.completed("other", ms=500), "http.req.method": "POST"},
            ]
        },
        {a: (6, 11)},
    )


def verify(server):
    cases = list(fixtures())
    end = (time.time_ns() // SECOND - 10) * SECOND
    result = {}
    for i, (name, streams, want) in enumerate(cases):
        stamp = end - (len(cases) - 1 - i) * 900 * SECOND
        _push(
            server,
            {
                pod: [
                    [str(stamp - 5 * SECOND + j * 1000000), s if isinstance(s, str) else json.dumps(s)]
                    for j, s in enumerate(rows)
                ]
                for pod, rows in streams.items()
            },
        )
        _require(server.query(_RAW, stamp) == [sum(map(len, streams.values()))])
        outcome = _read(server, stamp, "alert")
        got = {**outcome["pods"]}
        if outcome["unassigned"]:
            got[None] = outcome["unassigned"]
        _require({k: (v["slow"], v["total"]) for k, v in got.items()} == want)
        result[name] = outcome
        if name == "bands":
            cart = _read(server, stamp, "cart")
            row = cart["pods"]["frontend-a"]
            _require((row["total"], row["slow"], row["three"], row["three_slow"]) == (9, 4, 4, 2))
            result["bands_cart"] = cart
    return {"loki": VERSION, "cases": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--loki", type=Path, required=True)
    with local_loki(parser.parse_args().loki) as server:
        print(json.dumps(verify(server), sort_keys=True))
