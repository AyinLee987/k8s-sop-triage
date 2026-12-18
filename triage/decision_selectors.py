"""A bare field selector is independent of the label and text arguments.

Only use the two forms exercised by the pinned field selector tests.
Never remove a selector or issue a query. Match later diagnostics separately.
"""

from __future__ import annotations

from triage import decision_columns, tool_coach

# The pinned template translates "None" to an empty value. Do not infer a
# rejection for any other token based solely on the absence of an operator.
_FORMS = {"null": "literal_null", "metadata.name": "missing_operator"}
_RESOURCES = {
    "pods": "/v1, Resource=pods",
    "services": "/v1, Resource=services",
    "deployments": "apps/v1, Resource=deployments",
}


def _draft(req):
    sent = decision_columns.table_args(req)
    return sent if sent and sent.get("field_selector") in _FORMS else None


def _matches(req, reply, sent):
    params = {**decision_columns._OPTIONAL, **sent}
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
    return decision_columns.diagnostic(req, reply, sent, "selector") in (error, error + "\n", error + "\r\n")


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
