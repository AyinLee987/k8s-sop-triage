"""One same-batch comparison following a caller-specific field correction.

The selected query itself names the service. Use the returned Service tuple,
not the reference manifest, for the EndpointSlice comparison. Never join older
observations or return names, addresses, arguments or raw port values.
"""

from __future__ import annotations

from triage import (
    dispatch_review,
    endpoint_evidence,
    endpoint_overlap,
    field_evidence,
    service_projection,
    service_targets,
    tool_coach,
)


def _target(request, reply, service):
    pair = field_evidence._verified(request, reply, "jq")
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


def compare(history, *, issued):
    """Compare a selected slice read only with the other request in its completed batch."""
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
        params, data = field_evidence._slices(request, reply)
        if field_evidence._caller_ports(params, data)["state"] != "complete":
            return None
        shape, filtered, key, address, _ = endpoint_overlap._member_plan(params["jq_expr"])
        rows = endpoint_overlap._member_rows(params, data, shape, filtered, key)
        selected = service_targets._group(shape, rows, key, address)[shape.port_service]
        item, target = _target(peer, result, shape.port_service)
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
        return {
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
    except dispatch_review._INVALID:
        return None
