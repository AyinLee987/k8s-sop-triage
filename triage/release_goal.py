"""One predeclared release deliverable on one upcoming batch. No tool dispatch or intent inference."""

from __future__ import annotations

from triage import (
    cart_stream,
    decision_drift,
    dispatch_review,
    drift_prompt,
    endpoint_scope,
    query_review,
    revision_fields,
    revision_projection,
)
from triage.redecision import require

_GOALS = ("revision", "first_image")
_MARKERS = {"[[release:" + g + "]]": g for g in _GOALS}


def _projection(fn, namespace):
    tool = query_review.TOOLS.get(fn["name"])
    if not tool or not (args := query_review._object(fn["arguments"])):
        return None
    optional = {"label_selector": None, "field_selector": None}
    if tool == "table":
        optional["filter_pattern"] = None
    params = {**optional, **args}
    if not query_review._valid_query(tool, params) or any(params[k] not in (None, "") for k in optional):
        return None
    if params["kind"] != "replicasets" or params["namespace"] != namespace:
        return None
    fields = revision_fields.projection(tool, params)
    if not fields or "object_name" not in fields:
        return None
    # The known table spelling for this dotted annotation is itself faulty.
    # Never use its intended column as proof that a revision was requested correctly.
    if tool == "table" and any(
        col.partition(":")[2] == revision_projection._REV for col in params["columns"].split(",")
    ):
        return None
    return fields


def _check(prefix, namespace, required):
    turn, issued = dispatch_review._inventory(prefix)
    last = prefix[-1]
    require(last.get("tool_calls"))
    content = (last.get("content") or "").strip()
    public = _MARKERS.get(content)
    note = {"turn": turn, "required": required, "declared": public}
    if required is None:
        return {**note, "state": "unassigned"}
    # A single call may omit a field covered by its neighbour. Never classify
    # individual omissions as errors when evaluating the entire batch.
    members, requested, unsupported = [], [], []
    for call in last["tool_calls"]:
        n = issued[call["id"]]
        members.append(n)
        fields = _projection(call["function"], namespace)
        if not fields:
            unsupported.append(n)
        elif (required == "revision" and fields.get("revision") == "single") or (
            required == "first_image" and fields.get("image") in ("first", "all")
        ):
            requested.append(n)
    if requested:
        state = "requested"
    elif unsupported:
        state = "unknown"
    else:
        state = "missing"
    return {**note, "state": state, "issued": members, "requested_by": requested, "unverified": unsupported}


def begin(history, *, namespace, required, compacted):
    """Bind a trusted job requirement before generating the next assistant message.

    required is revision, first_image or None. Only use for a job asking for
    fresh name + field reads across this namespace in this single batch.
    The optional public marker is descriptive only. Call the returned function
    once on the original prefix plus the next draft, before its tools run.
    None signals an invalid boundary, not a missing field.
    """
    try:
        require(compacted is False and type(history) is list and history)
        require(type(namespace) is str and namespace != "null" and endpoint_scope._NAME.fullmatch(namespace))
        require(required is None or (type(required) is str and required in _GOALS))
        require(drift_prompt._clean(history) and drift_prompt._plain_replies(history))
        if history[-1]["role"] == "tool":
            drift_prompt._checked_history(history)
        else:
            require(all(m["role"] in ("system", "user", "developer") for m in history))
        snapshot = cart_stream._digest(history)
    except dispatch_review._INVALID:
        return None
    used = False

    def check(prefix, *, compacted):
        nonlocal used
        if used:
            return None
        used = True
        try:
            decision_drift._prefix(prefix, compacted)
            require(drift_prompt._clean(prefix) and cart_stream._digest(prefix[:-1]) == snapshot)
            return _check(prefix, namespace, required)
        except dispatch_review._INVALID:
            return None

    return check
