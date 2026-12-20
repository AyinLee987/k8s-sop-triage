"""Incremental cost of two cart _Page builds plus _coverage on preselected rows.

Excludes log parsing and selection, host history, receipts, tool I/O and model calls.
Run in a fresh process with python -B -m scripts.cart_read_pair_cost.
"""

from __future__ import annotations

import json
import tracemalloc
from secrets import token_bytes
from time import perf_counter_ns, process_time_ns
from types import SimpleNamespace

from triage import cart_read_pair, cart_write_repair, log_severity
from triage.redecision import require

_PARAMS = {
    "namespace": "boutique",
    "pod_name": "frontend-synthetic",
    "start_time": "2025-01-01T00:00:00Z",
    "end_time": "2025-01-01T00:01:00Z",
}


def _inputs(n):
    require(120 <= n <= log_severity._MAX_ROWS)
    rows = []
    for i in range(n + 30):
        text = json.dumps(
            {
                "message": "request complete",
                "http.req.id": f"item-{i:05d}",
                "http.req.method": "POST",
                "http.req.path": "/cart",
                "http.resp.status": 302 if i % 2 else 500,
                "http.resp.took_ms": 341,
            },
            separators=(",", ":"),
        )
        require(
            len(text) <= log_severity._MAX_LINE and cart_write_repair._recognized(text, _PARAMS["pod_name"])
        )
        rows.append(SimpleNamespace(timestamp_ms=1735689600000 + i, content=text))
    require(n * max(len(r.content) for r in rows) <= log_severity._MAX_CHARS)
    # Shift forward by 30 records. Increase the displayed tail from 30 to 120.
    targets = set(range(n))
    return (
        (rows[:n], _PARAMS, targets, list(range(n - 30, n))),
        (rows[30:], _PARAMS, targets, list(range(n - 120, n))),
    )


def _measure(n):
    first, second = _inputs(n)
    key = token_bytes(32)

    def compare():
        a = cart_read_pair._Page(key, *first, None)
        b = cart_read_pair._Page(key, *second, a)
        return cart_read_pair._coverage(a, b)

    # The second tail comprises 60 previously hidden, 30 repeated and 30 new rows.
    expected = {
        "targets": n,
        "initial": 30,
        "gained": 60,
        "not_shown": n - 120,
        "not_matched": 30,
        "additional_shown": 30,
    }
    require(compare() == expected)
    # Batch enough work to reduce quantization on coarse process CPU clocks.
    repeats = max(8, 320_000 // n)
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
        "rows_per_read": n,
        "timed_pairs": repeats,
        "mean_cpu_ms_per_pair": round(cpu / repeats / 1e6, 3),
        "mean_elapsed_ms_per_pair": round(elapsed / repeats / 1e6, 3),
        "peak_traced_bytes_one_pair": peak,
    }


def run():
    require(not tracemalloc.is_tracing())
    return {
        "scope": "two _Page builds and _coverage only",
        "cases": [_measure(n) for n in (1000, 10000, 40000)],
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
