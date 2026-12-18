"""Bound the incremental value of an eligible cart preflight without assuming its result.

Freeze the first eligible decision per history. For every supported caller
independently, count the evidence already visible and the additional reads
that would be needed if that service alone were selected by a future lookup.
No future reply supplies a decision. Do not execute any queries.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cart_recovery_preflight as pf
from triage import cart_preflight_note

audit = pf.audit
_require = pf._require
_SERVICES = cart_preflight_note._SERVICES
_state = cart_preflight_note.scenarios


def _at(messages):
    arrivals = audit.tool_coach._arrivals(messages, latest_only=False)
    for turn, current, end in audit._completed(messages, arrivals):
        if not any(req["function"]["name"] == audit.log_retry.TOOL for _, req, _ in current):
            continue
        h = messages[:end]
        if not audit.cart_gap_coach.advise(h):
            continue
        ready = pf.cart_recovery_assist.preview(h, budget=3)
        if ready.state == "ready":
            return h, turn, ready.selected


def _freeze(record):
    _require(not audit.grading_feedback.FIELDS.intersection(record))
    _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
    history = audit.holmes_io.evidence_history(record)
    _require(history and audit.holmes_io.terminal_problem(record, record.get("result")) is None)
    messages = history[:-1]
    turns, issued = audit.dispatch_review._inventory(messages, complete=True)
    first = _at(messages)
    stats = Counter(investigations=1)
    out = {}
    if first:
        prefix, turn, n = first
        bindings = {c["tool_call_id"]: c for c in record["tool_calls"]}
        _require(len(bindings) == len(record["tool_calls"]) and bindings.keys() == issued.keys())
        out = _state(prefix, turn, bindings)
        visible = len(audit.tool_coach._arrivals(prefix, latest_only=False))
        stats.update(
            eligible=1,
            targets=n,
            visible=visible,
            later_calls=len(issued) - visible,
            later_batches=turns - turn,
            already_paired=sum(r["any_pair_seen"] for r in out.values()),
        )
    usage, _ = audit.trajectory_cost.audit(record)
    return {"counts": stats, "options": out, "total_tokens": usage["total_tokens"]}


def collect():
    screens, _, checks = audit.dispatch_coverage._checked(_freeze)
    counts = Counter()
    scenarios = {k: Counter() for k in _SERVICES}
    for row in screens.values():
        counts.update(row["counts"])
        for name, values in row["options"].items():
            scenarios[name].update(values)
    return {"version": 1, "requests_sent": 0, "counts": counts, "if_selected": scenarios, **checks}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - do not disclose the original investigation
        raise SystemExit("Could not verify cart prefix evidence.") from None
