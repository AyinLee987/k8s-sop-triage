"""A bare field selector is independent of the label and text arguments.

Only use the two forms exercised by the pinned field selector tests.
Never remove a selector or issue a query. Match later diagnostics separately.
"""

from __future__ import annotations

from triage import (
    decision_columns,
    query_review,
    tool_coach,
    tool_retry_context,
    turn_replay,
)

# The pinned template translates "None" to an empty value. Do not infer a
# rejection for any other token based solely on the absence of an operator.
_FORMS = {"null": "literal_null", "metadata.name": "missing_operator"}
_RESOURCES = {
    "pods": "/v1, Resource=pods",
    "services": "/v1, Resource=services",
    "deployments": "apps/v1, Resource=deployments",
}


def _draft(req):
    fn = req["function"]
    if fn["name"] != decision_columns._TOOL or not tool_retry_context._plain(req, {}):
        return None
    sent = query_review._object(fn["arguments"])
    if not sent or not query_review._valid_query("table", {**decision_columns._OPTIONAL, **sent}):
        return None
    return sent if sent.get("field_selector") in _FORMS else None


def _matches(req, reply, sent):
    name = decision_columns._TOOL
    if reply.get("name") != name or not tool_retry_context._plain(req, reply):
        return False
    state, text = turn_replay.visible_body(sent, reply, name)
    if state != "verified":
        return False
    data = query_review._object(text)
    params = {**decision_columns._OPTIONAL, **sent}
    if query_review._classify("table", params, data) != "selector" or data["header"] is not None:
        return False
    resource = _RESOURCES.get(params["kind"])
    label = params["label_selector"] or ""
    if not resource or label not in ("", "null"):
        return False
    field = params["field_selector"]
    error = (
        f'Error from server (BadRequest): Unable to find "{resource}" '
        f'that match label selector "{label}", field selector "{field}": '
        f"invalid selector: '{field}'; can't understand '{field}'"
    )
    return data["stderr"] in (error, error + "\n", error + "\r\n")


def checks(history, turn, drafts):
    for pos, req, reply in tool_coach._arrivals(history):
        if pos["visible_from"] != turn or not (sent := _draft(req)):
            continue
        if _matches(req, reply, sent):
            yield {"stage": "reply", **pos, "field": "field_selector"}
    for n, req in drafts:
        if sent := _draft(req):
            yield {
                "stage": "draft",
                "turn": turn,
                "issued": n,
                "kind": "invalid_field_selector",
                "prior": [],
                "selector": _FORMS[sent["field_selector"]],
            }


def combine(columns, selectors):
    """Each dispatch has one location, including when both arguments are invalid."""
    locations = {(r["turn"], r["issued"]): r for r in columns}
    for row in selectors:
        if row["stage"] != "draft":
            continue
        key = (row["turn"], row["issued"])
        if key in locations:
            locations[key] = {**locations[key], "selector": row["selector"]}
        else:
            locations[key] = {k: v for k, v in row.items() if k != "stage"}
    return [locations[k] for k in sorted(locations)]
