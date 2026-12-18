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
from triage import cart_decision_review, cart_slice_fields, service_decision

audit = pf.audit
_require = pf._require
_SERVICES = tuple(cart_slice_fields.SERVICES.values())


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


def _state(prefix, turn, bindings):
    arrivals = audit.tool_coach._arrivals(prefix, latest_only=False)
    used = {}
    for pos, req, reply in arrivals:
        if pf.cart_request_review._page(req, reply, fill_log_default=True):
            _require(cart_decision_review._confirmed(bindings[req["id"]], req, reply))
        used[pos["issued"]] = req, reply
    rows = pf.cart_request_review.review(prefix)["requests"]
    out = {}
    for name in _SERVICES:
        counts = Counter()
        for row in rows:
            if cart_slice_fields.SERVICES.get(row["outcome"]) != name:
                continue
            first = min(r["turn"] for r in row["references"] if "rpc" in r)
            counts["prior_pairs" if first < turn else "same_batch_pairs"] += 1
        plan = service_decision.preview(prefix, name, budget=2)
        _require(plan is not None)
        state = plan.summary
        _require(not state["pending"])
        for side, refs in state["evidence"].items():
            for ref in refs:
                req, reply = used[ref["issued"]]
                _require(cart_decision_review._confirmed(bindings[req["id"]], req, reply))
            counts[side + "_observations"] += len(refs)
        fresh = service_decision.preview(prefix, name, budget=2, since_turn=turn + 1)
        _require(fresh is not None)
        # A what-if boundary, not a claim of a deployment or elapsed time.
        counts.update(
            if_new_window_reads=len(fresh.queries),
            if_new_window_blocked=len(fresh.summary["window"]["blocked_by_prior"]),
            matching_selector=int(state["selector"] == "matches"),
            mapping_verified=int(state["mapping"] == "verified"),
            different_selector=int(state["selector"] == "different"),
            checked_ports=int(state["need"] == "matched"),
            prior_pair_seen=int(counts["prior_pairs"] > 0),
            any_pair_seen=int(counts["prior_pairs"] + counts["same_batch_pairs"] > 0),
            service_read=int("service" in state["selected"]),
            slice_read=int("slice" in state["selected"]),
            additional_reads=len(plan.queries),
        )
        out[name] = counts
    return out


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
