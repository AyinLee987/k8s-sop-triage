"""Freeze optional address previews on FL pending batches, then verify original diagnostics only.

A known discovery/v1 binding is a hypothetical input here. Nothing is sent or
executed. The original reply never measures what an unissued edit would return.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import (
    dispatch_draft,
    dispatch_review,
    endpoint_dispatch,
    endpoint_retry,
    first_address_draft,
    holmes_io,
    query_arguments,
    query_outcome,
    query_preflight,
)


def _require(ok):
    if not ok:
        raise ValueError("incomplete pending address audit")


def _limits(prefix, issued, number, turn, request):
    """Overlapping constraints. Never fit a new exception to a past outcome."""
    entry = endpoint_retry._request(request, number, turn)
    _require(entry and entry.shape and entry.shape.address_index)
    shape = entry.shape
    return {
        "other_or_unclear_request": first_address_draft._first(prefix, issued, number) is None,
        "nested_ports": bool(shape.port_access),
        "required_slice_ports": shape.slice_access == "required",
        "misleading_ready": endpoint_dispatch._misleading_ready(shape),
        "no_single_edit": endpoint_dispatch._address_edit(entry) is None,
        "nonempty_filter": any(entry.params.get(k) is not None for k in ("field_selector", "label_selector")),
        "regex_predicate": bool(entry.selection and "test(" in entry.selection[0]),
    }


def _freeze(messages, counts, limits):
    frozen = []
    prefix = []
    issued = {}
    turn = 0
    for msg in messages:
        prefix.append(msg)
        if msg["role"] != "assistant":
            continue
        turn += 1
        batch = msg.get("tool_calls") or []
        if not batch:
            continue
        counts["batches"] += 1
        selected = {}
        for position, req in enumerate(batch, 1):
            cid = req["id"]
            _require(cid not in issued)
            issued[cid] = number = len(issued) + 1
            counts["calls"] += 1
            if query_preflight.risk(req, number, turn) == "address_index":
                selected[position] = req
        base = dispatch_draft.prepare(prefix, static_checks=True)
        other = first_address_draft.prepare(prefix, api_version="discovery.k8s.io/v1")
        _require(base.state != "invalid" and other.state != "invalid")
        extra = set(other.positions) - set(base.positions)
        _require(len(extra) <= 1 and extra <= selected.keys() and set(base.positions) <= set(other.positions))
        if not extra:
            _require(other.summary() == base.summary() and holmes_io._same_json(other.message, base.message))
        else:
            (position,) = extra
            original = base.message if base.message is not None else msg
            _require(other.state == "ready" and base.state != "held")
            old = original["tool_calls"][position - 1]["function"]["arguments"]
            new = other.message["tool_calls"][position - 1]["function"]["arguments"]
            dispatch_draft._verify_delta(original, other.message, {position: new})
            sent, revised = holmes_io.parse_object(old), holmes_io.parse_object(new)
            _require(holmes_io._same_json({**sent, "jq_expr": revised["jq_expr"]}, revised))
            _require(len(sent["jq_expr"]) - len(revised["jq_expr"]) == 3)
            counts["changed_batches"] += 1
        if not selected:
            continue
        review = dispatch_review.plan(prefix, static_checks=True)
        _require(review.state == "ready" and review.turn == turn)
        rows = {n.summary["position"]: n.summary for n in review.items}
        for pos, req in selected.items():
            number = issued[req["id"]]
            row = rows[pos]
            _require(number == row["issued"])
            if pos in base.positions:
                _require(row["reason"] == "drop_ip")
                choice = "prior_preview"
            elif pos in extra:
                _require(row["reason"] == "address_index")
                choice = "added_preview"
            else:
                choice = "review_only"
                for key, value in _limits(prefix, issued, number, turn, req).items():
                    limits[key] += value
            counts[choice] += 1
            frozen.append((req["id"], number, turn, choice))
    return frozen


def _score(raw, messages, frozen, outcomes):
    requests, replies = holmes_io.completed_tools(messages)
    calls = {c["tool_call_id"]: c for c in raw["tool_calls"]}
    _require(len(calls) == len(raw["tool_calls"]) and calls.keys() == requests.keys() == replies.keys())
    for cid, number, turn, choice in frozen:
        req, reply, call = requests[cid], replies[cid], calls[cid]
        _require(query_arguments.receipt_consistent(call, req, reply))
        result = query_outcome.assess(req, reply, call, issued=number, turn=turn, reason="address_index")
        _require(
            result
            in ("exact", "category_only", "unverified", "untested_address", "no_diagnostic", "different_error")
        )
        outcomes[choice][result] += 1


def audit():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    counts = Counter(changed_batches=0)
    limits = Counter()
    outcomes = {key: Counter() for key in ("prior_preview", "added_preview", "review_only")}
    frozen = []
    for path in paths:
        raw = holmes_io.read_response(path)
        messages = holmes_io.evidence_history(raw)
        decisions = _freeze(messages, counts, limits)
        counts["investigations"] += 1
        counts["with_risk"] += bool(decisions)
        frozen.append((raw, messages, decisions))
    for raw, messages, decisions in frozen:
        _score(raw, messages, decisions, outcomes)
    _require(all(counts[key] == sum(value.values()) for key, value in outcomes.items()))
    return {
        "version": 1,
        "counts": counts,
        "review_only_constraints": limits,
        "original_outcomes": outcomes,
        "historical_edits_executed": 0,
        "assumed_api": "discovery.k8s.io/v1",
    }


def main():
    try:
        result = audit()
    except Exception:  # noqa: BLE001 - no private messages, proposals or file paths
        raise SystemExit("Could not verify historical address controls.") from None
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
