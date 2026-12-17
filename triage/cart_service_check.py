"""Follow verified cart call sites with a budget of single-Service comparisons.

No execution. Only recoveries from the specified log decision are in
scope. A selector observation does not identify the original receiver.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from triage import (
    cart_decision,
    cart_request_review,
    holmes_io,
    query_review,
    service_preview,
    service_projection,
    tool_coach,
)

_SERVICES = {
    "cartservice.GetCart": "cartservice",
    "shippingservice.GetQuote": "shippingservice",
    "currencyservice.Convert": "currencyservice",
}
_INVALID = cart_request_review._INVALID


@dataclass(frozen=True)
class Plan:
    summary: dict
    queries: tuple[dict, ...] = field(repr=False)


def _same_request(req, draft):
    fn = req["function"]
    return fn["name"] == draft["name"] and holmes_io._same_json(
        query_review._object(fn.get("arguments")), draft["arguments"]
    )


def _items(req, reply):
    try:
        source = service_projection.visible_jq(req, reply)
        return service_projection._comparisons(*source) if source else []
    except _INVALID:
        return []


def _conflict(observations):
    seen = {}
    for _, _, facts in observations:
        for key, val in facts.items():
            if seen.setdefault(key, val) != val:
                return True
    return False


def _prior(messages, rows, service, draft):
    """Prefer version review to silently selecting the latest snapshot."""
    references = [pos["issued"] for pos, _, _ in rows]
    if _conflict(rows):
        return {"state": "conflict", "prior": references}
    for _, item, _ in rows:
        if item["ports"] in ("matches", "different"):
            return {
                "state": "observed",
                "prior": references,
                **_fields(service, item["selected_app"], item["ports"]),
            }
    if any(
        _same_request(req, draft)
        for msg in messages
        if msg["role"] == "assistant"
        for req in msg.get("tool_calls") or ()
    ):
        return {"state": "already_issued", "prior": references}
    return {"state": "pending", "prior": references}


def _fields(service, app, ports):
    return {
        "selector": "matches" if app == service_projection.expected_app(service) else "different",
        "selected_app": app,
        "ports": ports,
    }


def _plan(history, extra, log_budget, service_budget, observations):
    if type(service_budget) is not int or service_budget < 0:
        return None
    evidence = cart_decision.link(history, extra, budget=log_budget)
    if not evidence:
        return None
    messages = [*history, *extra]
    arrivals = tool_coach._arrivals(messages, latest_only=False)
    for pos, req, reply in arrivals:
        for item, facts in _items(req, reply):
            observations.setdefault(item["service"], []).append((pos, item, facts))
    groups = {}
    for record in evidence["recovered"]:
        service = _SERVICES[record["later"]["rpc"]]
        groups.setdefault(service, []).append(record)
    queries = []
    summary = {
        "logs": {k: len(v) for k, v in evidence.items()},
        "groups": [],
        "receiver": "unknown",
        "method_entry": "unknown",
    }
    # Stable sort breaks ties in original target order, not reply order.
    for service, records in sorted(groups.items(), key=lambda pair: -len(pair[1])):
        draft = service_preview._request(service, "services")
        row = {"service": service, "pairs": len(records), "witnesses": records}
        row.update(_prior(messages, observations.get(service, []), service, draft))
        if row["state"] == "pending" and len(queries) < service_budget:
            row["state"] = "selected"
            queries.append(draft)
        summary["groups"].append(row)
    return Plan(summary, tuple(queries))


def preview(history, extra, *, log_budget, service_budget):
    """Rebuild caller evidence from an initial prefix and its completed log follow-ups."""
    try:
        return _plan(history, extra, log_budget, service_budget, {})
    except _INVALID:
        return None


def _steps(history, extra, followup, plan, observations):
    if not isinstance(followup, (list, tuple)):
        return None
    pages = cart_decision._completed([*history, *extra], followup, len(plan.queries))
    if pages is None:
        return None
    selected = [row for row in plan.summary["groups"] if row["state"] == "selected"]
    for row in selected:
        row["state"] = "pending"
    for idx, (pos, req, reply) in enumerate(pages):
        if not _same_request(req, plan.queries[idx]):
            return None
        row = selected[idx]
        row.update(state="unverified", observation=pos)
        items = _items(req, reply)
        if len(items) != 1 or items[0][0]["service"] != row["service"]:
            continue
        item, facts = items[0]
        if _conflict([*observations.get(row["service"], ()), (pos, item, facts)]):
            row["state"] = "conflict"
            continue
        if item["ports"] not in ("matches", "different"):
            continue
        row.update(state="checked", **_fields(row["service"], item["selected_app"], item["ports"]))
    return plan.summary


def link(history, extra, followup, *, log_budget, service_budget):
    """Check only returned, in-plan Service replies, allowing a shorter completed prefix."""
    try:
        observations = {}
        plan = _plan(history, extra, log_budget, service_budget, observations)
        if not plan:
            return None
        return _steps(history, extra, followup, plan, observations)
    except _INVALID:
        return None
