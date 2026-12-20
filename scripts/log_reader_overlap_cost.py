"""Extra Python work for one pair of source snapshots and the overlap comparison only."""

from __future__ import annotations

import argparse
import json
import tracemalloc
from inspect import signature
from time import perf_counter_ns, process_time_ns
from types import SimpleNamespace

from triage import log_reader_overlap as overlap
from triage import log_severity
from triage.redecision import require


def _case(size, mode, *, readers="original"):
    require(readers in ("original", "separate", "shared"))
    require(mode in ("paired", "tie", "disjoint") and 120 <= size <= log_severity._MAX_ROWS and size % 2 == 0)
    half = size // 2
    pod = "frontend-test"

    def side(index):
        rows = []
        for i in range(half):
            stamp = 1 if mode == "tie" else 2 * i + 1 + index * int(mode == "disjoint")
            rows.append(
                SimpleNamespace(
                    container=pod + "/server", timestamp_ms=stamp, content=f"sample event {i:06d}"
                )
            )
        return SimpleNamespace(logs=rows)

    left, right = side(0), side(1)
    logs = sorted(left.logs + right.logs, key=lambda row: row.timestamp_ms)
    shown = logs[-120:]
    source = ("read", half, False, 0)
    expected = None if mode == "disjoint" else {"pairs": half, "shown_pairs": 60 if mode == "paired" else 0}

    # Also runnable unchanged alongside a56ac5f2 for the pre-optimization comparison.
    legacy = "previous" not in signature(overlap.snapshot).parameters

    def compare():
        if legacy:
            groups = [
                (False, overlap.snapshot(right, source, pod)),
                (True, overlap.snapshot(left, source, pod)),
            ]
            return overlap.measure(groups, logs, shown)
        if readers == "original":
            groups = [
                overlap.snapshot(right, source, pod, previous=False),
                overlap.snapshot(left, source, pod, previous=True),
            ]
            return overlap.measure(groups, logs, shown)
        from triage import log_streams

        groups, streams = [], []
        for prior, reply in ((False, right), (True, left)):
            if readers == "separate":
                streams.append(log_streams.snapshot(reply, source, prior, pod))
                groups.append(overlap.snapshot(reply, source, pod, previous=prior))
            else:
                group, stream = log_streams.capture(reply, source, prior, pod)
                groups.append(group)
                if group is None:
                    streams.append(stream)
        require(not log_streams.includes_helper(streams, logs, pod))
        return overlap.measure(groups, logs, shown)

    return compare, expected


def measure(size, mode, *, readers="original"):
    compare, expected = _case(size, mode, readers=readers)
    require(compare() == expected and not tracemalloc.is_tracing())
    repeats = max(10, 360000 // size)
    start = perf_counter_ns()
    cpu = process_time_ns()
    for _ in range(repeats):
        result = compare()
    cpu = process_time_ns() - cpu
    elapsed = perf_counter_ns() - start
    require(result == expected)
    tracemalloc.start()
    try:
        result = compare()
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    require(result == expected)
    return {
        "rows": size,
        "mode": mode,
        "repeats": repeats,
        "mean_cpu_ms": round(cpu / repeats / 1e6, 3),
        "mean_elapsed_ms": round(elapsed / repeats / 1e6, 3),
        "peak_bytes": peak,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--readers", choices=("original", "separate", "shared"), default="original")
    option = parser.parse_args().readers
    print(
        json.dumps(
            [
                measure(n, k, readers=option)
                for n in (1000, 10000, 50000)
                for k in ("paired", "tie", "disjoint")
            ]
        )
    )
