"""Exercise omitted log parameters through the pinned dispatcher with only synthetic data."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from itertools import product
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

from log_time_counterfactual import _session

from scripts import log_window_repro
from triage import decision_drift, holmes_io
from triage.redecision import require

_TOOL = "fetch_pod_logs"
_SOURCE = {"namespace": "boutique", "pod_name": "frontend-synthetic"}
_VALUES = {
    "filter": "synthetic",
    "exclude_filter": "ignore",
    "limit": 10,
    "start_time": "-120",
    "end_time": "2025-01-01T01:00:00Z",
}


def _cases():
    for key in ("start_time", "end_time"):
        peers = [k for k in _VALUES if k != key]
        for flags in product((False, True), repeat=len(peers)):
            selected = {k: _VALUES[k] for k, present in zip(peers, flags, strict=True) if present}
            for bad in (True, False):
                yield key, bad, {**_SOURCE, **selected, key: "null" if bad else _VALUES[key]}


def _assistant(cid, sent):
    fn = {"name": _TOOL, "arguments": json.dumps(sent)}
    return {"role": "assistant", "tool_calls": [{"id": cid, "type": "function", "function": fn}]}


def run(source):
    invoke = _session(source)
    totals = Counter()
    for field, bad, sent in _cases():
        req, call, reads = invoke(json.dumps(sent), "2025-01-01T00:59:59Z synthetic\n")
        require(sorted(reads) == [False, True])
        saved = call.to_client_dict()["result"]
        require(holmes_io._same_json(saved["params"], {**dict.fromkeys(_VALUES), **sent}))
        require(saved["status"] == ("error" if bad else "success"))
        require(call.result.error == ("Error fetching logs: Unknown string format: null" if bad else None))
        totals["failed" if bad else "valid"] += 1
        # No simulated second response. It cannot be the evidence for this repeat.
        second = {**_SOURCE, **_VALUES, field: sent[field]}
        history = [_assistant(req.id, sent), call.to_llm_message(), _assistant("next", second)]
        report = decision_drift.locate(history, compacted=False)
        require(report is not None)
        checks = report.get("time_checks", [])
        if not bad:
            require(not checks and "first_with_time" not in report)
            continue
        if len(sent) == 7:
            totals["seven_fields"] += 1
        if sent.keys() | {"exclude_filter"} == _SOURCE.keys() | _VALUES.keys():
            totals["with_exclusion_default"] += 1
        if report["first_with_time"][0]["turn"] == 1:
            totals["first_correct"] += 1
        if any(c["stage"] == "reply" and c["visible_from"] == 2 for c in checks):
            totals["matched"] += 1
        if checks[-1].get("prior") == [1] and checks[-1].get("prior_visible_from") == 2:
            totals["cited"] += 1
    require(totals["failed"] == totals["valid"] == 32)
    require(totals["first_correct"] == totals["matched"] == totals["cited"] == totals["failed"])
    return {"holmes": log_window_repro.SHA, **totals}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    print(json.dumps(run(parser.parse_args().source), sort_keys=True))
