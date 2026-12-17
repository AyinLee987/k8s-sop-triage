"""A one-batch Service comparison after an adopted address or service label projection.

Only for a trusted unsigned stream. An error is a trigger, never a
configuration witness. Do not merge pages or draw conclusions about traffic.
"""

from __future__ import annotations

from triage import (
    decision_pair,
    dispatch_review,
    endpoint_retry,
    service_decision,
    service_preview,
    service_projection,
    tool_coach,
)

_require = dispatch_review._require


def _target(req, pos):
    item = endpoint_retry._request(req, pos["issued"], pos["turn"])
    if not item or not item.shape or item.selection != () or item.params.get("field_selector") is not None:
        return None
    for name in service_projection._PORTS:
        if item.scope == ("boutique", "kubernetes.io/service-name=" + name, None):
            return name
    return None


def _trigger(history, name):
    end = max(i for i, m in enumerate(history) if m["role"] == "assistant")
    prior = history[:end]
    note = decision_pair.inspect(prior)
    paired = {
        m["issued"] for m in note["matches"] if m["support"] == "specific" and m["diagnostic"] == "jq_index"
    }
    arrivals = tool_coach._arrivals(prior)
    matches = [
        pos["issued"] for pos, req, _ in arrivals if pos["issued"] in paired and _target(req, pos) == name
    ]
    _require(len(matches) == 1)
    return matches[0]


def _observed(state, turn, issued):
    # Do not let an old service observation or a different successful slice
    # read stand in for a new result. A partial comparison stays in review.
    observations = state["evidence"]
    services = observations["service"]
    mapping = services[0]["issued"] if len(services) == 1 and services[0]["turn"] == turn - 1 else None
    slices = [pos["issued"] for pos in observations["slice"]]
    return mapping, slices == [issued]


def _check(history, adoption, receipt, *, include_mixed=True):
    # The first synthetic reader comparison freezes the older, count-less
    # view of conflicting tuples. The host always requests the current view.
    _require(type(include_mixed) is bool)
    turn, _ = dispatch_review._inventory(history, complete=True)
    _require(adoption["turn"] == turn and turn >= 2)
    _require(adoption["kind"] in ("address_field", "service_label"))
    _require(receipt in ("nonempty", "empty", "diagnostic", "unverified"))
    issued = adoption["issued"]
    ((pos, req, reply),) = [item for item in tool_coach._arrivals(history) if item[0]["issued"] == issued]
    name = _target(req, pos)
    _require(name and pos["turn"] == turn)
    trigger = _trigger(history, name)
    plan = service_decision.preview(history, name, budget=0, since_turn=turn - 1)
    _require(plan and not plan.queries)
    state = plan.summary
    service, slice_visible = _observed(state, turn, issued)
    note = {
        "version": 1,
        "through_turn": turn,
        "service": name,
        "trigger": trigger,
        "checked": issued,
        "receipt": receipt,
        "state": "review",
        "basis": [],
    }
    conflict = state["need"] == "conflict"
    if service is None or state["pending"] or state["unverified"]:
        return note
    if conflict and not include_mixed:
        return note
    previous = next(
        row for point, row, _ in tool_coach._arrivals(history, latest_only=False) if point["issued"] == service
    )
    fixed = service_preview._request(name, "services")
    if not service_decision._same(previous, fixed, reserve=True):
        return note
    # Service-only evidence remains independently useful, even if a retry fails.
    if not conflict and state["selector"] == "different":
        return {**note, "state": "selector_difference", "basis": [service]}
    if not conflict and state["mapping"] == "different":
        return {**note, "state": "service_port_difference", "basis": [service]}
    if (
        receipt != "nonempty"
        or not slice_visible
        or (not conflict and state["slice_basis"] != issued)
        or state["mapping"] != "verified"
        or state["selector"] != "matches"
    ):
        return note
    side, ref = service_decision._read(name, pos, req, reply)
    _require(side == "slice")
    ports = {
        "members": ref["ready_addressed"],
        "matched": ref["target_ready"],
        "different": ref["target_other"],
        "unresolved": ref["target_unresolved"],
    }
    _require(ports["members"] == ports["matched"] + ports["different"] + ports["unresolved"])
    if conflict:
        # Cross-query conflicts do not establish any within-page mixture.
        # Only this one verified response can provide the two distinct witnesses.
        if ports["matched"] and ports["different"]:
            note.update(ready_ports=ports, basis=[service, issued], reason="mixed_ready_ports")
        return note
    note.update(ready_ports=ports, basis=[service, issued])
    if ports["members"] and not ports["unresolved"]:
        if state["need"] == "matched" and ports["matched"] == ports["members"]:
            note["state"] = "ready_ports_match"
        elif state["need"] == "review_difference" and ports["different"] == ports["members"]:
            note["state"] = "slice_port_difference"
    return note
