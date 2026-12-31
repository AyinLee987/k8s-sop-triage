"""Independent R391 readback. Select only telemetry and row counts from the public files."""

import io
from collections import Counter
from pathlib import Path
from random import Random

from scripts import rpc_logs as logs
from scripts.path_summary import operation
from scripts.startup_window import DIGEST as STARTUP
from scripts.startup_window_check import hits

t, h, need = logs.s, logs.h, logs.need
DOC = logs.DOC.with_name("FIRST_ALERT.json")
DIGEST = "db297d7f186ba87d74688a618bc9985ab2bef86797b04d52685f1a57296b73f3"
INDEX = ("case", "dataset", "n_traces", "n_logs")
TRACES = (
    "statusCode",
    "traceID",
    "startTime",
    "duration",
    "serviceName",
    "operationName",
)
LOGS = ("timestamp", "container_name", "message")
OFFSETS = {"now": 0, "lag": -30, "wait": 30}


def _rows(reader, path, fields):
    import pyarrow.parquet as pq

    source = pq.ParquetFile(io.BytesIO(reader.parquet(path)))
    for batch in source.iter_batches(columns=list(fields)):
        columns = batch.to_pydict()
        yield from zip(*(columns[f] for f in fields), strict=True)


def _trigger(errors):
    """Each trace contributes at most one vote on its union of 60-second intervals."""
    changes = Counter()
    expires = {}
    for second, trace, *_ in sorted(errors, key=lambda r: r[0]):
        previous = expires.get(trace)
        if previous is None or previous <= second:
            changes[second] += 1
        else:
            changes[previous] += 1  # cancel the previous end of this interval
        expires[trace] = second + 60
        changes[second + 60] -= 1
    active = 0
    for second in sorted(changes):
        active += changes[second]
        if active >= 3:
            return second + 1
    return None


def _votes(pairs):
    counts = Counter(service for _, service in set(pairs))
    unidentified = counts.pop(None, 0)
    ranking = counts.most_common()
    tie = len(ranking) > 1 and ranking[0][1] == ranking[1][1]
    return {
        "votes": dict(sorted(counts.items())),
        "unknown": unidentified,
        "tie": tie,
        "pick": ranking[0][0] if ranking and not tie else None,
    }


def inspect_traces(rows, names):
    total = missing = no_id = 0
    errors = []
    for status, trace, start, duration, emitter, method in rows:
        total += 1
        if status is None:
            missing += 1
        elif status != 0 and (status < 200 or status > 399):
            need(int(start) == start and 10**15 <= start < 10**16)
            need(int(duration) == duration and duration >= 0)
            if trace is None or not str(trace).strip():
                no_id += 1
                continue
            second = (int(start) + int(duration)) // 1_000_000
            errors.append((second, trace, emitter, method))
    need(total > 0)
    cut = _trigger(errors)
    first, emitters, targets = {}, set(), set()
    spans = 0
    for second, trace, emitter, method in errors:
        if cut is None or not cut - 60 <= second < cut:
            continue
        spans += 1
        first[trace] = min(second, first.get(trace, second))
        emitters.add((trace, emitter if emitter in names else None))
        rpc = operation(method)
        target = rpc.partition("/")[0].rpartition(".")[2].lower() if rpc else None
        targets.add((trace, target if target in names else None))
    return cut, {
        "n": total,
        "missing": missing,
        "errors": len(errors) + no_id,
        "no_id": no_id,
        "spans": spans,
        "first_errors": sorted(s - cut for s in first.values()),
        "emitter": _votes(emitters),
        "rpc": _votes(targets),
    }


def _choice(cells):
    active = [name for name, (_, recent) in cells.items() if recent[1]]
    if not active:
        return "none", None
    if len(active) > 1:
        return "multiple", None
    name = active[0]
    total, strong, _ = cells[name][0]
    if not total:
        return "no_baseline", None
    return ("repeated", None) if strong else ("unique", name)


def inspect_logs(rows, names, cut):
    aliases = {name.lower(): name for name in names}
    need(len(aliases) == len(names))
    counts = {a: {} for a in OFFSETS}
    earliest, latest, total = 10**10, 0, 0
    for timestamp, container, message in rows:
        need(10**9 <= timestamp < 10**10)
        earliest, latest = min(timestamp, earliest), max(timestamp, latest)
        total += 1
        service = aliases.get((container or "").lower())
        if cut is None or service is None or not message or not message.strip():
            continue
        mark = hits(message)
        for arm, delta in OFFSETS.items():
            age = cut + delta - timestamp
            if 0 < age <= 300:
                pair = counts[arm].setdefault(service, [[0, 0, 0], [0, 0, 0]])
                cell = pair[int(age <= 150)]
                cell[0] += 1
                if mark:
                    cell[mark] += 1
    windows = {}
    for arm, delta in OFFSETS.items():
        if cut is None:
            windows[arm] = {"reason": "no_alert", "pick": None}
        elif earliest > cut + delta - 300 or latest < cut + delta - 1:
            windows[arm] = {"reason": "short", "pick": None}
        else:
            cells = counts[arm]
            why, pick = _choice(cells)
            windows[arm] = {"reason": why, "pick": pick, "cells": cells}
    return total, windows


def check(path=DOC, progress=None):
    """Read each file once. Fail on any disagreement, including the full clock digest."""
    expected = h.get(Path(path))
    need(h.digest(expected) == DIGEST)
    need(expected["source"] == [t.MANIFEST, logs.MANIFEST, STARTUP])
    names = logs.candidates()
    reader, journal = t.Reader(), logs.Reader()
    cases = sorted(
        (key, spans, lines)
        for key, dataset, spans, lines in _rows(reader, "cases.parquet", INDEX)
        if dataset == "RE3-OB"
    )
    need(len(cases) == len({v[0] for v in cases}) == t.N)
    Random(t.SEED).shuffle(cases)
    times = {}
    picks = Counter(dict.fromkeys(OFFSETS, 0))
    for i, (key, spans, lines) in enumerate(cases, 1):
        case = f"u{i:03d}"
        cut, trace = inspect_traces(
            _rows(reader, key + "/traces.parquet", TRACES), names
        )
        n, windows = inspect_logs(
            _rows(journal, key + "/logs.parquet", LOGS), names, cut
        )
        need(trace["n"] == spans and n == lines)
        actual = {"trigger": trace, "windows": windows, "n_logs": n}
        if actual != expected["cases"][case]:
            raise ValueError(f"R391 replay differs for {case}")
        times[case] = cut
        picks.update(arm for arm, w in windows.items() if w["pick"] is not None)
        if progress:
            progress(case)
    need(
        times.keys() == expected["cases"].keys()
        and h.digest(times) == expected["clock"]
    )
    return {
        "cases": len(times),
        "alerts": sum(cut is not None for cut in times.values()),
        "picks": dict(picks),
        "clock": h.digest(times),
        "digest": h.digest(expected),
    }


if __name__ == "__main__":
    print(h.encode(check()))
