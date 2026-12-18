"""Measure missing payloads separately from wrong answers in historical report rows."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path

if __name__ == "__main__":
    sys.path[:0] = [str(Path.cwd()), str(Path.cwd() / "tests")]

from sop_dose_pairs_replay import row

from triage import report
from triage.experiments import overfit

MISSING = (
    "null",
    "empty",
    "string",
    "number",
    "array",
    "no_status",
    "bad_status",
    "bad_category",
    "bad_object",
    "missing_payload",
)
KEEP = ("short_legacy", "wrong", "pending", "limit", "unknown_cost", "minimal")


def make(case, correct):
    item = row(10, correct)
    payloads = {
        "null": None,
        "empty": {},
        "string": "broken",
        "number": 5,
        "array": [{}],
        "no_status": {"cause": "no status"},
        "bad_status": {"status": "good"},
        "bad_category": {"status": "undetermined", "cause_category": []},
        "bad_object": {"status": "root_cause_found", "object": "worker"},
        "pending": {"status": "undetermined", "cause_category": "other", "unknowns": ["unconfirmed"]},
        "minimal": {"status": "undetermined"},
        "limit": {"status": "budget_exhausted"},
    }
    if case in payloads:
        item["diagnosis"] = payloads[case]
    if case == "limit":
        item["stop_reason"] = "max_tool_calls"
    if case == "unknown_cost":
        item.update(cost_incomplete=True, unreported_model_calls=1)
    if case == "missing_payload":
        del item["diagnosis"]
        item.update(run_id="synthetic", stop_reason="submitted", trace=[])
    if case == "short_legacy":
        item = {
            k: v
            for k, v in item.items()
            if k in ("experiment", "dose", "arm", "scenario", "split", "grade", "usage", "cost_usd")
        }
    return item


def trial(case, correct):
    item = make(case, correct)
    zero = {**item, "dose": 0, "grade": {"correct": True}}
    if "diagnosis" in item or case == "missing_payload":
        zero = row(0, True)
    rows = [zero, item]
    saved = deepcopy(rows)
    try:
        matrix = report.render(rows)
    except (TypeError, AttributeError):
        matrix = ""
    try:
        doses = overfit.render_dose_report(rows)
    except (TypeError, AttributeError):
        doses = ""
    assert rows == saved
    return {
        "excluded": report._exclusion(item),
        "matrix": bool(matrix),
        "dose": bool(doses),
        "graded": report._cell([item]).startswith(("1/1", "0/1")),
        "regression": any(s.startswith("- code") and " / example" in s for s in doses.splitlines()),
        "cost": "0.00084" in matrix and "0.00042" in doses,
    }


def collect():
    return {key: [trial(key, correct) for correct in (True, False)] for key in (*MISSING, *KEEP)}


if __name__ == "__main__":
    print(json.dumps(collect(), sort_keys=True, ensure_ascii=True))
