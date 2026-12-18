"""Run only synthetic log filters in the hash-pinned Holmes implementation."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from importlib.metadata import version
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import log_window_repro
from triage import decision_drift
from triage.redecision import require

_BASE = {
    "namespace": "boutique",
    "pod_name": "frontend-synthetic",
    "start_time": "-60",
    "end_time": None,
    "filter": None,
    "exclude_filter": None,
    "limit": 10,
}
_BAD = (
    {"start_time": "null"},
    {"end_time": "null"},
    {"end_time": "null", "start_time": "null"},
    {"start_time": "2025-01-01T00:00:00Z", "end_time": "null"},
)
_GOOD = (
    {},
    {"start_time": None},
    {"filter": "null"},
    {"exclude_filter": "null"},
    {"start_time": "2025-01-01T00:00:00Z", "end_time": "2025-01-01T00:01:00Z"},
)


def run(source):
    mod = log_window_repro._load(source)
    totals = Counter()
    line = mod.StructuredLog(timestamp_ms=1735689601000, container="example", content="synthetic")
    for fields in _BAD + _GOOD:
        args = _BASE | fields
        fn = {"name": "fetch_pod_logs", "arguments": json.dumps(args)}
        req = {"id": "test", "type": "function", "function": fn}
        msg = {"role": "assistant", "tool_calls": [req]}
        step = decision_drift.pending([msg], compacted=False)
        warned = bool(step and step.get("time_checks"))
        require(step and warned == (fields in _BAD))
        for rows in ([], [line]):
            try:
                mod.filter_logs(rows, mod.FetchPodLogsParams(**args))
            except ValueError as exc:
                require(warned and str(exc) == "Unknown string format: null")
                totals["time_error"] += 1
            else:
                require(not warned)
                totals["valid"] += 1
    return {"holmes": log_window_repro.SHA, "dateutil": version("python-dateutil"), **totals}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source)))
