"""Recheck localized draft edits against the same visible decision, without dispatching."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cached_property

from triage import (
    decision_columns,
    decision_drift,
    dispatch_arguments,
    dispatch_draft,
    dispatch_review,
    drift_prompt,
    endpoint_dispatch,
    endpoint_retry,
    holmes_io,
    revision_projection,
    table_columns,
)
from triage.dispatch_review import _require


def _step(history):
    _require(type(history) is list and history and history[-1].get("tool_calls"))
    _require(drift_prompt._clean(history) and drift_prompt._plain_replies(history))
    step = decision_drift.pending(history, compacted=False)
    _require(step)
    return step


class _Batch:
    """Private checks for one fixed draft during one synchronous inspection only."""

    def __init__(self, history, *, edit=None):
        self.history = history
        self.edit = edit

    @cached_property
    def step(self):
        return _step(self.history)

    @cached_property
    def review(self):
        result = dispatch_review.plan(self.history, address_states=True)
        _require(result.state == "ready")
        return result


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


def _recheck(source, row, draft, text, keys):
    history, step = source.history, source.step
    position = row["position"]
    _require(draft.state == "ready" and draft.positions == (position,))
    dispatch_draft._verify_delta(history[-1], draft.message, {position: text})
    name = history[-1]["tool_calls"][position - 1]["function"]["name"]
    edited = _Batch([*history[:-1], draft.message], edit=(row["issued"], position, name, text))
    # The dispatcher checks duplicates, peer notices and every argument. Cross-check
    # the separate detector too: making a value parseable can reveal another fault.
    after = edited.step
    expected = _remaining(step, row["issued"], keys)
    _require(expected != step and holmes_io._same_json(expected, after))
    dispatch_draft._check_remaining(source.review, edited.review, {position})
    return edited


def _regular(source, row, draft):
    history, step = source.history, source.step
    req = history[-1]["tool_calls"][row["position"] - 1]
    fn = req["function"]
    if row["kind"] == "invalid_arguments":
        issue = dispatch_arguments.diagnose(fn)
        _require(issue and issue.quoted and len(issue.quoted) == len(fn["arguments"]) + 2)
        return "quotes", _recheck(source, row, draft, issue.quoted, ("syntax",))
    _require(row["kind"] == "repeated_address_access")
    action = endpoint_retry._request(req, row["issued"], step["turn"])
    expr = endpoint_dispatch._address_edit(action)
    _require(expr)
    text = dispatch_draft._replace(fn["arguments"], "jq_expr", {**action.params, "jq_expr": expr})
    return "address", _recheck(source, row, draft, text, ("events", "address_checks"))


def _moving(source, row):
    history = source.history
    # A different intent. Never count this as a regular correction.
    position = row["position"]
    draft = dispatch_draft.preview_open_log_end(history, position=position)
    if draft.state != "ready":
        return None
    raw = history[-1]["tool_calls"][position - 1]["function"]["arguments"]
    params = holmes_io.parse_object(raw)
    text = dispatch_draft._replace(raw, "end_time", {**params, "end_time": None})
    return _recheck(source, row, draft, text, ("time_checks",))


def _unique_table(history, params):
    # The table tool can treat omitted, null and empty optionals identically.
    def key(p):
        return {k: v for k, v in p.items() if v not in (None, "")}

    for msg in history:
        for call in msg.get("tool_calls") or ():
            if other := decision_columns.table_args(call):
                _require(key(params) != key(other))


def _service(source, row):
    history = source.history
    position = row["position"]
    request = history[-1]["tool_calls"][position - 1]
    params = decision_columns.table_args(request)
    if not params or params.get("kind") != "services" or params.get("filter_pattern"):
        return None
    if not (plan := table_columns._columns(params)) or plan[0] != "service_columns":
        return None
    if not decision_drift._namespace(params.get("namespace")):
        return None
    field = params.get("field_selector")
    if field and not (
        field.startswith("metadata.name=") and decision_drift._namespace(field.removeprefix("metadata.name="))
    ):
        return None
    if params.get("label_selector"):
        return None
    if sum(c.endswith(":.metadata.name") for c in params["columns"].split(",")) != 1:
        return None
    review = source.review
    note = next((v.summary for v in review.items if v.summary["issued"] == row["issued"]), None)
    # The older preflight requires every optional field and one particular namespace.
    # The drift detector independently checks omitted fields and other named namespaces.
    if note is None:
        note = {"position": position, "issued": row["issued"], "reason": "service_columns"}
    _require(note["position"] == position and note["reason"] == "service_columns")
    revised = plan[2]
    _unique_table(history, revised)
    preview = dispatch_review.Notice({**note, "action": "preview", "category": "table_columns"}, revised)
    draft = dispatch_draft._build(history, review, [preview], True, address_states=True)
    text = dispatch_draft._replace(request["function"]["arguments"], "columns", revised)
    return _recheck(source, row, draft, text, ("column_checks",))


def preview_all_service_ports(history, *, compacted, issued):
    """Private proposal for an explicit all-ports and selector.app intent. No dispatch."""
    try:
        _require(compacted is False and type(issued) is int and issued > 0)
        source = _Batch(history)
        step = source.step
        _, indexes = dispatch_review._inventory(history)
        positions = {indexes[c["id"]]: i for i, c in enumerate(history[-1]["tool_calls"], 1)}
        _require(issued in positions)
        if not any(item["issued"] == issued for item in decision_drift.column_actions(step)):
            return dispatch_draft.Draft("unchanged")
        row = {"issued": issued, "position": positions[issued]}
        if edited := _service(source, row):
            return dispatch_draft.Draft("ready", (row["position"],), edited.history[-1])
        return dispatch_draft.Draft("unchanged")
    except dispatch_review._INVALID:
        return dispatch_draft.Draft("held")


@dataclass(frozen=True)
class RevisionTable:
    """Detached, review-only function, not a new assistant message."""

    state: str
    issued: int | None = None
    position: int | None = None
    column: int | None = None
    replacement: dict | None = field(default=None, repr=False)

    def summary(self):
        if self.replacement is None:
            return {"state": self.state}
        return {"state": self.state, "issued": self.issued, "position": self.position, "column": self.column}


def _revision_table(source, issued):
    from triage import revision_fields

    history = source.history
    turn, indexes = dispatch_review._inventory(history)
    calls = history[-1]["tool_calls"]
    position = issued - (len(indexes) - len(calls))
    _require(1 <= position <= len(calls))
    request = calls[position - 1]
    _require(indexes[request["id"]] == issued and source.step["turn"] == turn)
    matches = [v for v in source.step.get("metadata_checks", ()) if v["issued"] == issued]
    if not matches:
        return RevisionTable("unchanged")
    (row,) = matches
    params = decision_columns.table_args(request)
    _require(params and params["kind"] == "replicasets")
    _require(decision_drift._namespace(params.get("namespace")) and params["namespace"] != "null")
    fields = revision_fields.projection("table", params)
    _require(fields and {"revision", "object_name"} <= fields.keys())
    (problem,) = row["metadata"]
    column = problem["column"]
    cols = params["columns"].split(",")
    alias, _, path = cols[column - 1].partition(":")
    _require(problem["map"] == "annotations" and path == revision_projection._REV)
    cols[column - 1] = alias + ":" + revision_projection.ESCAPED_REV
    revised = {**params, "columns": ",".join(cols)}
    # Neither duplicate an earlier valid read nor issue two identical fixes in this batch.
    _unique_table(history, revised)
    _unique_table([{"tool_calls": calls[: position - 1] + calls[position:]}], params)
    _require(not any(n.summary["issued"] == issued for n in source.review.items))
    notice = dispatch_review.Notice(
        {"issued": issued, "position": position, "action": "preview", "category": "table_columns"}, revised
    )
    draft = dispatch_draft._build(history, source.review, [notice], True, address_states=True)
    text = dispatch_draft._replace(request["function"]["arguments"], "columns", revised)
    _recheck(source, {"issued": issued, "position": position}, draft, text, ("metadata_checks",))
    state = "review_row_filter" if params.get("filter_pattern") else "confirm_revision_table"
    return RevisionTable(
        state, issued, position, column, {"name": request["function"]["name"], "arguments": text}
    )


def preview_revision_table(history, *, compacted, issued):
    """Escape both dots on one fixed ReplicaSet key. Recheck the full visible draft.

    An unchanged row filter may still remove or admit different objects.
    Never treat this proposal as equivalent data or as a dispatch authorization.
    """
    try:
        _require(compacted is False and type(issued) is int and issued > 0)
        return _revision_table(_Batch(history), issued)
    except dispatch_review._INVALID:
        return RevisionTable("held")


def preview_revision_query(history, *, compacted, issued):
    """Review a separate tool's inputs, never a replacement message or approval."""
    try:
        _require(compacted is False and type(issued) is int and issued > 0)
        step = _step(history)
        _, indexes = dispatch_review._inventory(history)
        calls = {indexes[c["id"]]: c for c in history[-1]["tool_calls"]}
        _require(issued in calls)
        proposals = revision_projection._parallel(history, step, indexes)
        return proposals.get(issued, revision_projection.Proposal("unchanged"))
    except dispatch_review._INVALID:
        return revision_projection.Proposal("invalid")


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


def _inspect(source, *, candidates=None):
    history, step = source.history, source.step
    turn, issued = dispatch_review._inventory(history)
    _require(turn == step["turn"])
    batch = history[-1]["tool_calls"]
    positions = {issued[c["id"]]: p for p, c in enumerate(batch, 1)}
    regular = dispatch_draft.prepare(history, static_checks=True)
    locations = _preview_positions(history[-1], regular)
    previews = [issued[batch[p - 1]["id"]] for p in locations]
    proposals = revision_projection._parallel(history, step, issued)
    actions = []
    for item in decision_drift.verified_actions(step):
        if item["turn"] != turn:
            continue
        number = item["issued"]
        _require(item["verified_by"] == "draft" and number in positions)
        row = {"issued": number, "position": positions[number], "kind": item["kind"]}
        check, candidate = "review", None
        try:
            if number in previews:
                if len(previews) > 1:
                    check = "multiple"
                else:
                    check, candidate = _regular(source, row, regular)
            elif item["kind"] == "literal_log_time" and (candidate := _moving(source, row)):
                check = "confirm_window"
            elif item["kind"] == "invalid_column_path" and (candidate := _service(source, row)):
                check = "confirm_all_ports"
            elif item["kind"] == "metadata_path":
                proposal = proposals[number]
                check = proposal.state
                if proposal.same_as_issued is not None:
                    row["same_as_issued"] = proposal.same_as_issued
                if proposal.params is not None:
                    candidate = proposal
        except dispatch_review._INVALID:
            check = "held"
        else:
            if candidates is not None and candidate is not None:
                candidates[number] = candidate
        actions.append({**row, "check": check})
    return {"state": "ready", "turn": turn, "previews": previews, "actions": actions}


def inspect(history, *, compacted):
    """Return only coordinates and check outcomes for this original draft. No authorization."""
    try:
        _require(compacted is False)
        return _inspect(_Batch(history))
    except dispatch_review._INVALID:
        return {"state": "invalid"}
