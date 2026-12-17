"""One same-batch comparison following a caller-specific field correction.

The selected query itself names the service. Use the returned Service tuple,
not the reference manifest, for the EndpointSlice comparison. Never join older
observations or return names, addresses, arguments or raw port values.
"""

from __future__ import annotations

from dataclasses import dataclass

from triage import (
    dispatch_review,
    endpoint_evidence,
    endpoint_overlap,
    field_evidence,
    query_review,
    service_decision,
    service_projection,
    service_targets,
    tool_coach,
)


def _target(request, reply, service, *, original=None):
    pair = field_evidence._verified(request, reply, "jq", original=original)
    ((item, facts),) = [row for row in service_projection._comparisons(*pair) if row[0]["service"] == service]
    # Comparing with a reference is separate from comparing two reads. A
    # different but complete Service targetPort is still an observed value.
    dispatch_review._require(
        item["ports"] in ("matches", "different")
        and facts["count"] == 1
        and service_projection._PORT_KEYS <= facts.keys()
        and endpoint_overlap._DNS.fullmatch(facts["name"])
    )
    return item, (facts["name"], facts["protocol"], facts["targetPort"])


@dataclass(frozen=True, repr=False)
class _Observation:
    """Never store raw tuples or slice names on the observer."""

    summary: dict
    target: tuple[str, str, int]
    by_slice: dict[str, frozenset[tuple[str, str, int]]] | None


def _by_slice(shape, selected):
    # endpoint_scope verifies name aliases and uniqueness within this namespace.
    # A nameless projection supports a batch verdict but not per-name tracking.
    key = next((k for k, path in shape.fields.items() if path == ".metadata.name"), None)
    if key is None:
        return None
    return {row[key]: frozenset(endpoint_overlap._ports(shape, row, strict=True)) for row in selected}


def compare(history, *, issued):
    """Compare a selected slice read only with the other request in its completed batch."""
    observation = _observe(history, issued=issued)
    return observation.summary if observation else None


def _observe(history, *, issued, original_slice=None, original_service=None):
    try:
        if type(issued) is not int or issued < 1:
            return None
        turn, _ = dispatch_review._inventory([*history, {"role": "assistant"}])
        first, second = tool_coach._arrivals(history)
        (pos, request, reply), (other, peer, result) = (
            (first, second) if first[0]["issued"] == issued else (second, first)
        )
        if pos["issued"] != issued or pos["turn"] != other["turn"] or pos["turn"] != turn - 1:
            return None
        pair = field_evidence._verified(request, reply, "jq", original=original_slice)
        params, data = field_evidence._validate_slices(*pair)
        if field_evidence._caller_ports(params, data)["state"] != "complete":
            return None
        shape, filtered, key, address, _ = endpoint_overlap._member_plan(params["jq_expr"])
        rows = endpoint_overlap._member_rows(params, data, shape, filtered, key)
        selected = service_targets._group(shape, rows, key, address)[shape.port_service]
        item, target = _target(peer, result, shape.port_service, original=original_service)
        counts = endpoint_evidence._count(shape, selected, target)
        same, different = counts["target_ready"], counts["target_other"]
        if not selected or same + different != counts["ready_addressed"]:
            return None
        if same and different:
            state = "mixed"
        elif same:
            state = "matched"
        elif different:
            state = "different"
        else:
            state = "no_witness"
        summary = {
            "turn": pos["turn"],
            "visible_from": turn,
            "service_issued": other["issued"],
            "slice_issued": issued,
            "state": state,
            "member_rows": counts["member_rows"],
            "ready_addressed_rows": counts["ready_addressed"],
            "matched_rows": same,
            "different_rows": different,
            "selector_differs": item["changed"],
            "mapping_differs": item["ports"] == "different",
        }
        return _Observation(summary, target, _by_slice(shape, selected))
    except dispatch_review._INVALID:
        return None


def context(messages, *, issued):
    """Describe an adopted request before any new reply. Earlier reads stay separate."""
    try:
        if type(issued) is not int or issued < 1:
            return None
        turn, numbers = dispatch_review._inventory(messages)
        calls = messages[-1]["tool_calls"]
        (current,) = [req for req in calls if numbers[req["id"]] == issued]
        params = _params(current)
        if (
            not query_review._valid_query("jq", params)
            or params["kind"] != "endpointslices"
            or params["namespace"] != "boutique"
            or params["field_selector"] is not None
            or params["label_selector"] is not None
        ):
            return None
        shape = endpoint_overlap._member_plan(params["jq_expr"])[0]
        service = shape.port_service
        if not service:
            return None
        candidate = None
        if len(calls) == 2:
            (sibling,) = [q for q in calls if q is not current]
            if service_projection.projects_mapping(_params(sibling), service):
                candidate = numbers[sibling["id"]]
        summary = service_decision.preview(messages[:-1], service, budget=0).summary
        return {
            "turn": turn,
            "slice_issued": issued,
            "service_requested": candidate,
            "earlier": {
                "reads": summary["evidence"]["service"],
                "selector": summary["selector"],
                "mapping": summary["mapping"],
            },
        }
    except dispatch_review._INVALID:
        return None


def _params(request):
    fn = request["function"]
    if fn["name"] == dispatch_review._JQ:
        return query_review._object(fn["arguments"])
    return None
