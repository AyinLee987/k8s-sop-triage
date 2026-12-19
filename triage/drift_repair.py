"""Recheck localized draft edits against the same visible decision, without dispatching."""

from __future__ import annotations

from triage import (
    decision_drift,
    dispatch_arguments,
    dispatch_draft,
    dispatch_review,
    drift_prompt,
    endpoint_dispatch,
    endpoint_retry,
    holmes_io,
)
from triage.dispatch_review import _require


def _step(history):
    _require(type(history) is list and history and history[-1].get("tool_calls"))
    _require(drift_prompt._clean(history) and drift_prompt._plain_replies(history))
    step = decision_drift.pending(history, compacted=False)
    _require(step)
    return step


def _remaining(step, number, keys):
    """Remove only the original draft finding(s), keeping all receipts and sibling details."""
    expected = dict(step)
    for key in keys:
        rows = [
            row
            for row in step.get(key, ())
            if not (row.get("stage", "draft") == "draft" and row["issued"] == number)
        ]
        if rows or key in ("syntax", "events"):
            expected[key] = rows
        else:
            expected.pop(key, None)
    return expected


def _recheck(history, step, row, draft, text, keys):
    position = row["position"]
    _require(draft.state == "ready" and draft.positions == (position,))
    dispatch_draft._verify_delta(history[-1], draft.message, {position: text})
    edited = [*history[:-1], draft.message]
    # The dispatcher checks duplicates, peer notices and every argument. Cross-check
    # the separate detector too: making a value parseable can reveal another fault.
    after = _step(edited)
    expected = _remaining(step, row["issued"], keys)
    _require(expected != step and holmes_io._same_json(expected, after))
    original = dispatch_review.plan(history, address_states=True)
    _require(original.state == "ready")
    dispatch_draft._check_remaining(original, dispatch_review.plan(edited, address_states=True), {position})


def _regular(history, step, row, draft):
    req = history[-1]["tool_calls"][row["position"] - 1]
    fn = req["function"]
    if row["kind"] == "invalid_arguments":
        issue = dispatch_arguments.diagnose(fn)
        _require(issue and issue.quoted and len(issue.quoted) == len(fn["arguments"]) + 2)
        _recheck(history, step, row, draft, issue.quoted, ("syntax",))
        return "quotes"
    _require(row["kind"] == "repeated_address_access")
    action = endpoint_retry._request(req, row["issued"], step["turn"])
    expr = endpoint_dispatch._address_edit(action)
    _require(expr)
    text = dispatch_draft._replace(fn["arguments"], "jq_expr", {**action.params, "jq_expr": expr})
    _recheck(history, step, row, draft, text, ("events", "address_checks"))
    return "address"


def _moving(history, step, row):
    # A different intent. Never count this as a regular correction.
    position = row["position"]
    draft = dispatch_draft.preview_open_log_end(history, position=position)
    if draft.state != "ready":
        return False
    raw = history[-1]["tool_calls"][position - 1]["function"]["arguments"]
    params = holmes_io.parse_object(raw)
    text = dispatch_draft._replace(raw, "end_time", {**params, "end_time": None})
    _recheck(history, step, row, draft, text, ("time_checks",))
    return True


def _preview_positions(original, draft):
    _require(draft.state in ("ready", "unchanged", "held"))
    if draft.state != "ready":
        _require(draft.positions == () and draft.message is None)
        return ()
    calls = draft.message["tool_calls"]
    _require(type(draft.positions) is tuple and draft.positions)
    _require(all(type(p) is int and 1 <= p <= len(calls) for p in draft.positions))
    changes = {p: calls[p - 1]["function"]["arguments"] for p in draft.positions}
    _require(len(changes) == len(draft.positions))
    dispatch_draft._verify_delta(original, draft.message, changes)
    return draft.positions


def _inspect(history):
    step = _step(history)
    turn, issued = dispatch_review._inventory(history)
    _require(turn == step["turn"])
    batch = history[-1]["tool_calls"]
    positions = {issued[c["id"]]: p for p, c in enumerate(batch, 1)}
    regular = dispatch_draft.prepare(history, static_checks=True)
    locations = _preview_positions(history[-1], regular)
    previews = [issued[batch[p - 1]["id"]] for p in locations]
    actions = []
    for item in decision_drift.verified_actions(step):
        if item["turn"] != turn:
            continue
        number = item["issued"]
        _require(item["verified_by"] == "draft" and number in positions)
        row = {"issued": number, "position": positions[number], "kind": item["kind"]}
        check = "review"
        try:
            if number in previews:
                check = "multiple" if len(previews) > 1 else _regular(history, step, row, regular)
            elif item["kind"] == "literal_log_time" and _moving(history, step, row):
                check = "confirm_window"
        except dispatch_review._INVALID:
            check = "held"
        actions.append({**row, "check": check})
    return {"state": "ready", "turn": turn, "previews": previews, "actions": actions}


def inspect(history, *, compacted):
    """Return only coordinates and check outcomes for this original draft. No authorization."""
    try:
        _require(compacted is False)
        return _inspect(history)
    except dispatch_review._INVALID:
        return {"state": "invalid"}
