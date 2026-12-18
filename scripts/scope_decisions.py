"""Locate the next action after the first verified scope conflict in the FL learning cohort."""

from __future__ import annotations

import json
import sys
from argparse import Namespace
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_review as archive
from scripts import trajectory_cost
from triage import dispatch_review, monitor_log_scope, monitor_population

# Stage 686 first_merged.through_turn. Compare after detection, never substitute a new case.
_FIRST = {
    "FL02-r1": 19,
    "FL03-r2": 18,
    "FL03-r3": 12,
    "FL05-r1": 5,
    "FL05-r3": 3,
    "FL07-r1": 7,
    "FL07-r2": 8,
    "FL09-r3": 8,
    "FL10-r1": 10,
    "FL10-r2": 11,
    "FL10-r3": 6,
}
_require = dispatch_review._require


def _first(messages):
    """Stop before the next action's replies. Never use a final answer as a rationale."""
    steps = iter(messages)
    history, pending = [], set()
    turns = 0
    for msg in steps:
        role = msg["role"]
        if role == "assistant":
            _require(not pending)
            calls = msg.get("tool_calls")
            if calls in (None, []):
                _require(turns and next(steps, None) is None)
                return {"state": "no_verified_conflict"}
            pending = {call["id"] for call in calls}
            _require(len(pending) == len(calls))
            turns += 1
        elif role == "tool":
            pending.remove(msg["tool_call_id"])
        else:
            _require(not turns and role in ("system", "developer", "user"))
        history.append(msg)
        if role != "tool" or pending:
            continue
        if turns == 1:
            _require(monitor_log_scope._summary(history))
        note = monitor_population.inspect(history)
        _require(note["through_turn"] == turns)
        if note["state"] != "check_scope":
            _require(note["state"] in ("unavailable", "no_verified_excess"))
            continue

        point = {
            "through_turn": turns,
            "source_issued": [s["issued"] for s in note["sources"]],
            "unaccounted_min": note["unaccounted_min"],
        }
        action = next(steps, None)
        if (
            not action
            or action.get("role") != "assistant"
            or not action.get("tool_calls")
        ):
            return {**point, "state": "missing"}
        turn, issued = dispatch_review._inventory([*history, action])
        _require(turn == turns + 1)
        content = action.get("content")
        _require(content is None or isinstance(content, str))
        calls = action["tool_calls"]
        return {
            **point,
            "state": "visible_text"
            if content and content.strip()
            else "no_visible_text",
            "next_turn": turn,
            "next_issued": [issued[c["id"]] for c in calls],
            "batch_size": len(calls),
        }
    return {"state": "missing"}


def _read(run):
    try:
        ((label, messages),) = archive._inputs(Namespace(run=run, stdin=False))
        _require(label == run)
        row = _first(messages)
        _require(row.get("through_turn") == _FIRST.get(run))
        return row
    except (OSError, *dispatch_review._INVALID):
        return {"state": "missing"}


def report():
    runs = (Path(name).stem for name in trajectory_cost.FILES)
    rows = [{"run": run, **_read(run)} for run in runs]
    states = Counter(row["state"] for row in rows)
    return {
        "version": 1,
        "counts": {
            "runs": len(rows),
            "expected": len(_FIRST),
            "expected_missing": sum(
                r["run"] in _FIRST and r["state"] == "missing" for r in rows
            ),
            **{
                k: states[k]
                for k in (
                    "visible_text",
                    "no_visible_text",
                    "missing",
                    "no_verified_conflict",
                )
            },
        },
        "records": rows,
    }


if __name__ == "__main__":
    print(json.dumps(report(), allow_nan=False))
