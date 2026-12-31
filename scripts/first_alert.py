"""R391. Replay each public file from its beginning, with no injection boundary."""

import io
from collections import defaultdict, deque
from itertools import groupby
from random import Random

from scripts import rpc_logs as logs
from scripts import rpc_tables as rpc
from scripts import startup_window as z

h, need, traces = logs.h, logs.need, logs.s
DOC = z.DOC.with_name("FIRST_ALERT.json")
DIGEST = "db297d7f186ba87d74688a618bc9985ab2bef86797b04d52685f1a57296b73f3"
SHIFTS = {"now": 0, "lag": -30, "wait": 30}


def burst(rows):
    """Input rows are (end second, trace, emitter, RPC target), for errors only."""
    queue = deque()
    for stamp, group in groupby(sorted(rows, key=lambda x: x[0]), key=lambda x: x[0]):
        while queue and queue[0][0] <= stamp - 60:
            queue.popleft()
        queue.extend(group)
        if len({v[1] for v in queue}) >= 3:
            return stamp + 1, list(queue)
    return None, []


def ballot(rows, i):
    ballots = defaultdict(set)
    for row in rows:
        ballots[row[i]].add(row[1])
    unknown = len(ballots.pop(None, set()))
    votes = {k: len(v) for k, v in sorted(ballots.items())}
    top = max(votes.values(), default=0)
    leaders = [k for k, v in votes.items() if v == top]
    return {
        "votes": votes,
        "unknown": unknown,
        "tie": len(leaders) > 1,
        "pick": leaders[0] if len(leaders) == 1 else None,
    }


def trace_packet(data, names):
    import pyarrow.compute as pc

    need(data.num_rows > 0)
    # Integer microseconds. Count one completed span only when its status is available.
    code = data["statusCode"]
    failed = pc.and_(
        pc.not_equal(code, 0), pc.or_(pc.less(code, 200), pc.greater(code, 399))
    )
    failed_rows = data.filter(failed)
    errors = []
    for row in failed_rows.to_pylist():
        start = row["startTime"]
        length = row["duration"]
        need(
            int(start) == start
            and 10**15 <= start < 10**16
            and int(length) == length
            and length >= 0
        )
        tid = row["traceID"]
        if tid is None or not str(tid).strip():
            continue
        emitter = row["serviceName"]
        errors.append(
            (
                (int(start) + int(length)) // 1_000_000,
                tid,
                emitter if emitter in names else None,
                rpc.mapping(row["operationName"], names),
            )
        )
    end, selected = burst(errors)
    earliest = {}
    for stamp, tid, *_ in selected:
        earliest.setdefault(tid, stamp - end)
    return end, {
        "n": data.num_rows,
        "missing": code.null_count,
        "errors": failed_rows.num_rows,
        "no_id": failed_rows.num_rows - len(errors),
        "spans": len(selected),
        "first_errors": sorted(earliest.values()),
        "emitter": ballot(selected, 2),
        "rpc": ballot(selected, 3),
    }


def at_cut(rows, names, cut):
    if cut is None:
        return {"reason": "no_alert", "pick": None}
    if not rows or rows[0][0] > cut - 300 or rows[-1][0] < cut - 1:
        return {"reason": "short", "pick": None}
    cells = {s: [[0, 0, 0], [0, 0, 0]] for s in names}
    for t, s, mark in rows:
        if cut - 300 <= t < cut and s in cells and mark is not None:
            c = cells[s][int(t >= cut - 150)]
            c[0] += 1
            if mark:
                c[mark] += 1
    pick, why = z.decision({s: [None, *v] for s, v in cells.items()}, "main")
    return {
        "reason": why,
        "pick": pick,
        "cells": {s: v for s, v in cells.items() if v[0][0] or v[1][0]},
    }


def log_packet(data, names, end):
    norm = {s.lower(): s for s in names}
    rows = []
    for stamp, container, msg in zip(
        *(c.to_pylist() for c in data.columns), strict=True
    ):
        need(10**9 <= stamp < 10**10)
        service = norm.get((container or "").lower())
        mark = z.kind(z.shift.normalize(msg)) if msg and msg.strip() else None
        rows.append((stamp, service, mark))
    rows.sort(key=lambda row: row[0])
    return {
        a: at_cut(rows, names, end + offset if end is not None else None)
        for a, offset in SHIFTS.items()
    }


def read(reader, name, cols):
    import pyarrow.parquet as pq

    return pq.read_table(io.BytesIO(reader.parquet(name)), columns=cols)


def index(reader, fields):
    source = read(reader, "cases.parquet", ["case", "dataset", *fields])
    cases = sorted(
        [r for r in source.to_pylist() if r["dataset"] == "RE3-OB"],
        key=lambda r: r["case"],
    )
    need(len(cases) == 30)
    Random(traces.SEED).shuffle(cases)
    return {f"u{i:03d}": row for i, row in enumerate(cases, 1)}


def replay(progress=None):
    t, l = traces.Reader(), logs.Reader()
    names = logs.candidates()
    packets, clock = {}, {}
    for k, row in index(t, ["n_traces", "n_logs"]).items():
        tr = read(
            t,
            row["case"] + "/traces.parquet",
            [
                "startTime",
                "duration",
                "statusCode",
                "traceID",
                "serviceName",
                "operationName",
            ],
        )
        need(tr.num_rows == row["n_traces"])
        end, p = trace_packet(tr, names)
        del tr
        log = read(
            l, row["case"] + "/logs.parquet", ["timestamp", "container_name", "message"]
        )
        need(log.num_rows == row["n_logs"])
        packets[k] = {
            "trigger": p,
            "windows": log_packet(log, names, end),
            "n_logs": log.num_rows,
        }
        clock[k] = end
        del log
        if progress:
            progress(k)
    return {
        "source": [traces.MANIFEST, logs.MANIFEST, z.DIGEST],
        "clock": h.digest(clock),
        "cases": packets,
    }, clock


def verified():
    packet = h.get(DOC)
    need(h.digest(packet) == DIGEST)
    need(packet["source"] == [traces.MANIFEST, logs.MANIFEST, z.DIGEST])
    refs = logs.verified()
    need(packet["cases"].keys() == refs.keys())
    for k, p in packet["cases"].items():
        need(p["n_logs"] == refs[k]["n"])
        r = p["trigger"]
        need(0 <= r["spans"] <= r["errors"] - r["no_id"] <= r["n"] - r["missing"])
        ages = r["first_errors"]
        need(not ages or (len(ages) >= 3 and ages[-1] == -1 and ages[0] >= -60))
        for side in ("rpc", "emitter"):
            vote = r[side]
            best = rpc.peak([(count, name) for name, count in vote["votes"].items()])
            need(best == vote["pick"])
        need(p["windows"].keys() == SHIFTS.keys())
        for w in p["windows"].values():
            need((w["reason"] == "no_alert") == (not ages))
            if "cells" in w:
                need(
                    z.decision({s: [None, *v] for s, v in w["cells"].items()}, "main")
                    == (w["pick"], w["reason"])
                )
            else:
                need(w["pick"] is None and w["reason"] in {"no_alert", "short"})
    return packet


if __name__ == "__main__":
    original = verified()
    rebuilt, _ = replay(print)
    need(rebuilt == original)
