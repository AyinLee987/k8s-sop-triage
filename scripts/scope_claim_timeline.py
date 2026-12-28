"""Map public assistant prose to contemporaneous monitor checks on the 24 FL histories.

python -B -I -S scripts/scope_claim_timeline.py
Only positions, counts and presence flags leave the audit.
"""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_review as archive
from scripts import scope_decisions
from triage import (
    dispatch_review,
    monitor_log_scope,
    monitor_population,
    population,
    population_ranks,
    request_sample,
    symptom_scope,
    tool_coach,
)

_require = dispatch_review._require


def timeline(messages):
    prefix, pending = [], set()
    rows = []
    first = None
    minimum = 0
    end = False
    for msg in messages:
        _require(not end)
        role = msg["role"]
        if role == "assistant":
            _require(not pending)
            turn = len(rows) + 1
            calls = msg.get("tool_calls")
            end = calls in (None, [])
            text = msg.get("content")
            _require(text is None or isinstance(text, str))
            rows.append(
                {
                    "turn": turn,
                    "terminal": end,
                    "public": bool(text and text.strip()),
                    "minimum": minimum,
                }
            )
            if end:
                _require(turn > 1 and rows[-1]["public"])
                continue
            _require(isinstance(calls, list))
            pending = {c["id"] for c in calls}
            _require(pending and len(pending) == len(calls))
            prefix.append({"role": "assistant", "tool_calls": calls})
        elif role == "tool":
            _require(msg["tool_call_id"] in pending)
            pending.remove(msg["tool_call_id"])
            prefix.append(msg)
            if pending:
                continue
            note = monitor_population.inspect(prefix)
            _require(note["state"] != "invalid" and note["through_turn"] == len(rows))
            minimum = note.get("unaccounted_min", 0)
            if minimum and first is None:
                first = len(rows)
        else:
            _require(not rows and role in ("user", "developer", "system"))
            if role == "user":
                prefix.append({"role": "user", "content": msg["content"]})
    _require(end and not pending)
    return {"first_batch": first, "decisions": rows}


def selected_bound(prefix, claimed):
    """Only a numeric compatibility test. Durations need not identify requests."""
    tally = Counter(claimed)
    arrivals = tool_coach._arrivals(prefix, latest_only=False)
    available = Counter()
    for _, _, row in monitor_log_scope._distinct(arrivals):
        item = request_sample.completion(row)
        group = request_sample.category(item)
        if group:
            available[group, item.ms] += 1
    _require(tally and tally <= available)
    record = {"messages": prefix}
    stats = monitor_log_scope._summary(prefix)
    _, checkout = symptom_scope.monitor_bounds(record)
    view = population._summary(tally, stats, checkout, population_ranks.read(record))
    return {"selected": sum(tally.values()), "minimum": view["unmatched_min"]}


# Manual readings of the four concordant decisions in SCOPE_CLAIMS.csv.
# For a single refusal use the unique observed failed checkout. In FL10
# test the explicitly named fast checkout alongside that refusal.
_SELECTED = {
    ("FL03-r1", 27): [("order_5xx", 405)],
    ("FL05-r1", 17): [("order_5xx", v) for v in (8, 9, 10, 10, 10, 10, 11, 11, 25, 61)],
    ("FL09-r2", 16): [("order_5xx", 298)],
    ("FL10-r1", 23): [("order_ok", 178), ("order_5xx", 260)],
}


def collect():
    for key, messages in archive._inputs(Namespace(run=None, stdin=False)):
        result = timeline(messages)
        _require(result["first_batch"] == scope_decisions._FIRST.get(key))
        if claimed := _SELECTED.get((key, len(result["decisions"]))):
            result["numeric_check"] = selected_bound(messages[:-1], claimed)
        yield key, result


if __name__ == "__main__":
    try:
        print(json.dumps(dict(collect()), allow_nan=False))
    except (OSError, *dispatch_review._INVALID):
        sys.exit("Unable to check archived claim coverage.")
