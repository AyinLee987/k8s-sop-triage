"""Crossed laboratory RPC topology and per-attempt timings for P0."""

from __future__ import annotations

import re
from itertools import product
from statistics import median

MS = 1_000_000
PERIOD = 2300 * MS
BATCHES = 24
FANOUT = 8
EDGES = ("AX", "AY", "BX", "BY")
SCHEDULE = (
    ("currency", "healthy", "AX"),
    ("currency", "healthy", "BY"),
    ("catalog", "app", "BX"),
    ("currency", "caller", "AX"),
    ("catalog", "receiver", "AY"),
    ("currency", "app", "AY"),
    ("catalog", "healthy", "AX"),
    ("currency", "receiver", "BX"),
    ("catalog", "joint", "BY"),
    ("currency", "joint", "AX"),
    ("catalog", "caller", "BX"),
)


def require(ok):
    if not ok:
        raise ValueError("invalid crossed RPC observation")


def scene(index):
    require(type(index) is int and 0 <= index < len(SCHEDULE))
    path, kind, target = SCHEDULE[index]
    delay = 157 if path == "currency" else 181
    receiver = target[1]
    return {
        "path": path,
        "kind": kind,
        "target": target,
        "ms": delay,
        "shaped": target[0]
        if kind == "caller"
        else receiver
        if kind in ("receiver", "joint")
        else None,
        "application": receiver if kind == "app" else None,
        "limited": receiver if kind == "joint" else None,
        "count": BATCHES if index else 3,
    }


def ids(count):
    require(type(count) is int and count in (3, BATCHES))
    for edge in EDGES:
        yield edge + "-00-01-1", edge, 0, 1
        for i, j in product(range(1, count + 1), range(1, FANOUT + 1)):
            yield f"{edge}-{i:02d}-{j:02d}-1", edge, i, j


def ordered(values):
    return (
        all(type(v) is int for v in values)
        and sorted(values) == values
        and values[0] > 0
    )


def read(records, count, origin):
    """One completed request at both boundaries, in each direction, before drawing a contrast."""
    require(type(origin) is int and origin > 0 and records.keys() == set("ABXY"))
    samples = {"client": {}, "server": {}}
    clocks = set()
    for role, rows in records.items():
        client = role in "AB"
        expected = "client" if client else "server"
        marks = {}
        for row in rows:
            kind = row[0]
            if kind == expected:
                require(len(row) == (8 if client else 9) and type(row[-1]) is bool)
                ident = row[1]
                require(
                    re.fullmatch("[AB][XY]-[0-9]{2}-[0-9]{2}-1", ident)
                    and ident[0 if client else 1] == role
                )
                require(ident not in samples[kind])
                samples[kind][ident] = row[2:]
            elif kind == "tick":
                require(
                    not client
                    and len(row) == 3
                    and row[1] == role
                    and type(row[2]) is int
                )
            else:
                require(
                    kind in ("clock", "ready", "done")
                    and row[1] == role
                    and kind not in marks
                )
                if kind == "clock":
                    require(
                        len(row) == 4
                        and (
                            row[2] == "unknown"
                            or re.fullmatch(r"time:\[[0-9]+\]", row[2])
                        )
                    )
                    clocks.add(row[2])
                else:
                    require(len(row) == 3)
                marks[kind] = row[-1]
        require(
            marks.keys()
            == ({"clock", "ready", "done"} if client else {"clock", "ready"})
        )
        require(ordered([marks["clock"], marks["ready"], origin]))
        if client:
            require(marks["done"] > origin + (count - 1) * PERIOD)
    index = list(ids(count))
    require(
        all(set(records) == {key[0] for key in index} for records in samples.values())
    )
    common = len(clocks) == 1 and "unknown" not in clocks
    output = []
    for ident, edge, i, j in index:
        due, start, encode, receive, finish, ok = samples["client"][ident]
        request, begin, entry, gone, end, reply, good = samples["server"][ident]
        require(due == (origin + (i - 1) * PERIOD if i else 0))
        require(
            ok
            and good
            and ordered([start, encode, receive, finish])
            and ordered([request, begin, entry, gone, end, reply])
        )
        if common:
            require(encode <= request and reply <= receive)
        if i:
            require(start >= due)
        else:
            require(finish <= origin)
        output.append(
            [
                edge,
                i,
                j,
                start - due if i else 0,
                finish - start,
                end - begin,
                gone - entry,
                encode - start,
                request - encode if common else None,
                begin - request,
                entry - begin,
                end - gone,
                reply - end,
                receive - reply if common else None,
                finish - receive,
            ]
        )
    return output


def percentile(values):
    x = sorted(values)
    return [median(x), x[(95 * len(x) - 1) // 100]]


def check(index, rows):
    case = scene(index)
    measurements = {k: [] for k in EDGES}
    require(type(rows) is list)
    known = set()
    for row, (_, edge, i, j) in zip(rows, ids(case["count"]), strict=True):
        require(type(row) is list and len(row) == 15 and row[:3] == [edge, i, j])
        require(type(row[1]) is int and type(row[2]) is int)
        require((row[8] is None) == (row[13] is None))
        known.add(row[8] is not None)
        require(
            all(
                type(row[k]) is int and 0 <= row[k] < 60_000 * MS
                for k in range(3, 15)
                if k not in (8, 13) or row[8] is not None
            )
        )
        require(row[5] == row[10] + row[6] + row[11])
        if row[8] is not None:
            require(row[4] == sum(row[7:]) + row[6])
        require(row[4] > 0 and row[5] > 0 and row[6] > 0)
        if i:
            measurements[edge].append(row)
        else:
            require(not row[3])
    (common,) = known
    metrics = {}
    for edge, points in measurements.items():
        metrics[edge] = {
            tag: percentile(p[k] for p in points)
            if common or k not in (8, 13)
            else None
            for tag, k in zip(
                ("rpc", "handler", "local", "forward", "back"),
                (4, 5, 6, 8, 13),
                strict=True,
            )
        }
    peak = max(r[3] for r in rows)
    target = case["target"]
    affected = {
        k
        for k in EDGES
        if (
            case["kind"] == "caller"
            and k[0] == target[0]
            or case["kind"] in ("receiver", "joint", "app")
            and k[1] == target[1]
        )
    }
    quick = {k for k, v in metrics.items() if v["rpc"][0] < 50 * MS}
    slow = {k for k, v in metrics.items() if v["rpc"][0] >= 100 * MS}
    covered = (
        slow == affected
        and quick == set(EDGES) - affected
        and metrics[target]["rpc"][0] <= 350 * MS
    )
    return {
        "common": common,
        "max_late_ns": peak,
        "coverage": covered,
        "target": target,
        "eligible": peak <= 100 * MS and covered,
        "metrics": metrics,
    }
