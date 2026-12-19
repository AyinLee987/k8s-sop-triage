"""Show changes in requested EndpointSlice field coverage using only visible messages.

All numbers refer to issued requests, never archive order. A page persists as
historical evidence, not as a claim about freshness or current cluster state.
No further action or report change is authorized here.
"""

from __future__ import annotations

from triage import (
    endpoint_groups,
    endpoint_port_fields,
    endpoint_repair,
    endpoint_retry,
    endpoint_scope,
    query_arguments,
    tool_coach,
    tool_evidence,
)


def _packet(position, req, reply, *, observe_counts=False):
    if (
        req["function"]["name"] != endpoint_retry._TOOL
        or not query_arguments._plain(req, reply)
        or not query_arguments._unambiguous(req, reply)
    ):
        return None
    n, turn = position["issued"], position["turn"]
    action = endpoint_retry._request(req, n, turn)
    if not action or action.params["namespace"] != "boutique":
        return None
    # A bare historical body is insufficient to match a live observation.
    issue, _ = tool_evidence.unpack(
        reply.get("content"), action.params, req["id"], endpoint_retry._TOOL, require_echo=True
    )
    if issue or not (pair := endpoint_retry._reply(action, reply)):
        return None
    observation = endpoint_retry._observation(action, reply, position["visible_from"])
    if observation.get("inconsistent"):
        return None
    data, category = pair
    if category == "nonempty":
        return action, observation, data, None
    if category not in ("jq_index", "jq_iterate"):
        return None
    plan = endpoint_repair._candidate(
        {
            "call": n,
            "turn": turn,
            "visible_from": position["visible_from"],
            "kind": "jq",
            "category": category,
        },
        action.params,
        data,
    )
    if (
        plan is None
        and observe_counts is True
        and (
            action.shape is not None
            and action.shape.length_key
            and action.selection is not None
            and observation.get("issue") in ("address_index", "port_iteration")
            and not endpoint_scope.pending_issue(action.params, action.shape, require_known=True)
        )
    ):
        # Already verified by the reply reader. No proposed rewrite, hence
        # no exact edited binding: only an ordinary same-scope page can match.
        return action, observation, data, None
    if plan is None or plan.summary["issue"] not in ("address_index", "port_iteration"):
        return None
    return action, observation, data, plan


def _updates(messages, latest, *, observe_counts=False):
    origins = {}
    source, observations, plans, responses, originals = {}, {}, {}, {}, {}
    for pos, req, reply in tool_coach._arrivals(messages, latest_only=False):
        try:
            packet = _packet(pos, req, reply, observe_counts=observe_counts)
        except tool_coach._INVALID:
            continue
        if not packet:
            continue
        action, observation, data, plan = packet
        n = pos["issued"]
        source[n], observations[n] = action, observation
        if observation["category"] == "nonempty":
            responses[n] = (action.params, data)
        else:
            origins[n] = {"call": n, "turn": pos["turn"], "visible_from": pos["visible_from"]}
        if plan is not None:
            plans[n] = plan
            originals[n] = action.params["jq_expr"]

    inputs = (None, observations, plans, responses, originals)
    groups = {}
    for n, origin in origins.items():
        entry = source[n]
        shape = entry.shape
        broad = []
        if endpoint_retry._address_mode(shape) != "not_read":
            broad.append("addresses")
        if endpoint_retry._port_mode(shape) != "not_read":
            broad.append("ports")
        targets = endpoint_port_fields.targets(shape, broad)
        pages = endpoint_groups._pages(n, targets, inputs, source, detailed=True)
        groups.setdefault((endpoint_groups._scope(entry), targets, pages), []).append(origin)

    changes = []
    for (_, targets, pages), errors in groups.items():
        added = [e["call"] for e in errors if e["call"] in latest]
        received = [issued for _, _, issued, _, _ in pages if issued in latest]
        if not added and not received:
            continue
        group = endpoint_groups._summarize(targets, pages, errors)
        for item in (*group["errors"], *group["pages"]):
            item["issued"] = item.pop("call")
        group.update(new_errors=added, new_pages=received)
        changes.append(group)
    return changes


def at_decision(messages, *, observe_counts=False):
    """One update per touched group at a decision boundary. Never inspect the next assistant turn."""
    try:
        latest = tool_coach._arrivals(messages)
        if not any(req["function"]["name"] == endpoint_retry._TOOL for _, req, _ in latest):
            return []
        return _updates(messages, {pos["issued"] for pos, _, _ in latest}, observe_counts=observe_counts)
    except tool_coach._INVALID:
        return []
