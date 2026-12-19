"""Time only the next-input builder during the isolated, pinned --verified replay.

This is a single-process offline benchmark. Reuse the completion oracle, the full
choice check, and the original receipt ordering. Report only aggregate timings.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import time
from collections import Counter
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from scripts import drift_prompt_replay, drift_stream_replay
from triage import drift_prompt, holmes_io
from triage.redecision import require

_ROUNDS = 4


def _measure(fn):
    start = time.perf_counter_ns()
    cpu = time.process_time_ns()
    messages = fn()
    return messages, (time.perf_counter_ns() - start, time.process_time_ns() - cpu)


def _paired(full, current, index):
    # One untimed warmup, then two AB and two BA pairs at each boundary.
    reference = full()
    require(holmes_io._same_json(reference, current()))
    runs = []
    for i in range(_ROUNDS):
        measurements = {}
        order = (0, 1) if (index + i) % 2 == 0 else (1, 0)
        for n in order:
            actual, measurements[n] = _measure((full, current)[n])
            require(holmes_io._same_json(reference, actual))
        runs.append((measurements[0], measurements[1]))
    return reference, runs


def _stats(costs, path, clock):
    rows = [[batch[i][path][clock] / 1_000_000 for batch in costs] for i in range(_ROUNDS)]
    totals = [sum(row) for row in rows]
    pos = math.ceil(len(costs) * 0.95) - 1
    return {
        "total_ms": [round(t, 3) for t in totals],
        "median_total_ms": round(statistics.median(totals), 3),
        "p95_ms": [round(sorted(row)[pos], 3) for row in rows],
    }


def benchmark(source):
    costs, counts = [], Counter()

    class TimedProbe(drift_stream_replay._Probe):
        def next_verified_input(self, history, *, compacted, max_added_bytes):
            read = super().next_verified_input

            def current():
                return read(history, compacted=compacted, max_added_bytes=max_added_bytes)

            if not self.observed:
                require(current() is None)
                return None
            require(compacted is False and self.active and self.current is not None)
            original = deepcopy(history)

            def full():
                note = self._completed(
                    history,
                    compacted,
                    lambda rows: drift_prompt._prepare(rows, max_added_bytes, verified=True),
                )
                return note["messages"] if note else None

            reference, runs = _paired(full, current, len(costs))
            require(holmes_io._same_json(original, history))
            require(self._may_have_feedback or reference is None)
            label = "rechecked" if self._may_have_feedback else "skipped"
            counts["annotated" if reference else label] += 1
            costs.append(runs)
            return reference

    with patch.object(drift_stream_replay, "_Probe", TimedProbe):
        check = drift_prompt_replay.reproduce(source, verified=True)
    require(costs and len(costs) == check["same_per_arm"]["batches"])
    require(counts["annotated"] == len(check["temporary_inputs"]))
    return {
        "holmes_ref": check["holmes_ref"],
        "runs": check["same_per_arm"]["runs"],
        "inputs_after_tools": len(costs),
        "counts": counts,
        "rounds": _ROUNDS,
        "warmups": 1,
        **{
            clock: {name: _stats(costs, j, i) for j, name in enumerate(("full", "current"))}
            for i, clock in enumerate(("elapsed", "process_cpu"))
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = benchmark(args.source)
    except Exception:  # noqa: BLE001 - no private invocation data in errors
        parser.exit(2, "Unable to verify paired inputs.\n")
    print(json.dumps(result, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
