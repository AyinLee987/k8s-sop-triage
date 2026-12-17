"""Plan one explicit Service/EndpointSlice comparison from visible messages only.

The manifest supplies a reference, never a live mapping. Separate reads need
not be simultaneous and cannot identify the receiver of a business request.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from triage import (
    endpoint_evidence,
    endpoint_overlap,
    endpoint_query,
    endpoint_scope,
    holmes_io,
    query_review,
    service_preview,
    service_projection,
    service_requirements,
    service_targets,
    tool_coach,
)

_SIDES = {"service": "services", "slice": "endpointslices"}
_INVALID = (*service_targets._INVALID, StopIteration)


@dataclass(frozen=True)
class Plan:
    summary: dict
    queries: tuple[dict, ...] = field(repr=False)


def _requests(messages):
    return [req for m in messages if m["role"] == "assistant" for req in m.get("tool_calls") or ()]


def _same(req, draft):
    fn = req["function"]
    return fn["name"] == draft["name"] and holmes_io._same_json(
        query_review._object(fn.get("arguments")), draft["arguments"]
    )


def _slice(pos, service, params, data):
    # A result may have been selected by a label or name absent from its
    # projection. Do not let uncheckable predicates suppress a fresh read.
    shape, filtered, label, _, _ = endpoint_overlap._member_plan(params["jq_expr"])
    names = ".metadata.name" in shape.fields.values()
    by_name = any(endpoint_scope._fields(params, data["total_items_processed"]))
    if not names and by_name:
        return None
    if filtered:
        # The scope checker below validates each projected name and label.
        # Here require that it can check *all* branches of the disjunction.
        terms = endpoint_scope._predicates(params["jq_expr"], {service})
        if not terms or (terms[1] and not names):
            return None
        # A disjunction which already includes every slice of the target
        # service cannot narrow that service by adding a name alternative.
        labels, slice_names = terms
        by_name = by_name or (service not in labels and bool(slice_names))
    event = {"call": pos["issued"], "turn": pos["turn"], "visible_from": pos["visible_from"]}
    page = service_requirements._page(event, (params, data), [])
    ref = next((row["reference"] for row in page["items"] if row["service"] == service), None)
    if not ref:
        return None
    # A single named slice without a ready member does not cover the Service.
    # Only an unambiguous full result with all flags explicitly false can
    # contradict positive readiness on a previous page.
    if by_name and not ref["ready_addressed"]:
        return None
    members = [
        endpoint_evidence._ready(shape.endpoint_fields, member)
        for row in endpoint_query._rows(shape, data)
        if row[label] == service
        for member in row[shape.endpoint_key]
    ]
    return {**ref, "none_ready": not by_name and bool(members) and all(v is False for v in members)}


def _read(service, pos, req, reply):
    try:
        pair = service_projection.visible_jq(req, reply)
        if pair:
            params, data = pair
            kind = params["kind"].lower()
            if kind == "services":
                for item, facts in service_projection._comparisons(params, data):
                    if item["service"] == service:
                        return "service", (item, facts)
            elif kind == "endpointslices":
                ref = _slice(pos, service, params, data)
                if ref:
                    return "slice", ref
    except _INVALID:
        pass
    return None


def _mapping(service, rows):
    # A partial tuple can contradict a later tuple even when neither row
    # has all four fields. Agreement never completes a missing field.
    observations, seen = [], {}
    conflict = False
    for pos, (item, facts) in rows:
        for key, value in facts.items():
            if seen.setdefault(key, value) != value:
                conflict = True
        # The historical comparison can flag a difference from just a
        # public port. That is insufficient to waive the full Service read.
        if item["ports"] == "different" and not service_projection._PORT_KEYS <= facts.keys():
            item = {**item, "ports": "partial"}
        event = {"call": pos["issued"], "visible_from": pos["visible_from"]}
        observations.append((event, {service: item}))
    cutoff = max((event["visible_from"] for event, _ in observations), default=0)
    selector, mapping, _ = service_targets._mapping(service, observations, cutoff)
    return selector, "conflict" if conflict else mapping


def _reference(rows):
    # Never sum counts or let two pages supply parts of a single witness.
    # Retain a concrete positive or different tuple ahead of an incomplete page.
    matches = [entry for entry in rows if entry[1]["target_ready"]]
    others = [entry for entry in rows if entry[1]["target_other"]]
    if (
        matches
        and others
        or (
            any(entry[1]["none_ready"] for entry in rows) and any(entry[1]["ready_addressed"] for entry in rows)
        )
    ):
        return None, None, True
    if not rows:
        return None, None, False
    pos, ref = max(matches or others or rows, key=lambda x: (x[0]["visible_from"], x[0]["issued"]))
    return pos["issued"], ref, False


def _need(mapping, ref):
    # A discrepancy with the manifest on only one side is a reason to
    # inspect the other side, not evidence of a live disagreement.
    if ref is None:
        return "slice" if mapping in ("verified", "different") else "both"
    if mapping in ("no_service", "incomplete", "unresolved"):
        if ref["ready_addressed"] and not (ref["target_ready"] or ref["target_other"]):
            return "both"
        return "service"
    return service_requirements._need(mapping, ref)


def _observe(messages, service, drafts):
    arrivals = tool_coach._arrivals(messages, latest_only=False)
    issued = {
        req["id"]: side for req in _requests(messages) for side, draft in drafts.items() if _same(req, draft)
    }
    waiting = set(issued)
    rows = {side: [] for side in _SIDES}
    unverified = set()
    for pos, req, reply in arrivals:
        cid = req["id"]
        waiting.discard(cid)
        result = _read(service, pos, req, reply)
        if result:
            side, item = result
            rows[side].append((pos, item))
        elif cid in issued:
            unverified.add(issued[cid])
    selector, mapping = _mapping(service, rows["service"])
    basis, ref, inconsistent = _reference(rows["slice"])
    conflict = mapping == "conflict" or inconsistent
    return {
        "need": "conflict" if conflict else _need(mapping, ref),
        "mapping": mapping,
        "selector": selector,
        "target_ready": ref["target_ready"] if ref and mapping == "verified" else None,
        "slice_basis": basis,
        "evidence": {side: [pos for pos, _ in records] for side, records in rows.items()},
        "unverified": [side for side in _SIDES if side in unverified],
        "pending": [side for side in _SIDES if any(issued[cid] == side for cid in waiting)],
    }, issued


def _plan(messages, service, budget):
    if type(budget) is not int or not 0 <= budget <= 2:
        return None
    drafts = {side: service_preview._request(service, kind) for side, kind in _SIDES.items()}
    summary, issued = _observe(messages, service, drafts)
    already = [side for side in _SIDES if side in issued.values()]
    candidates = [side for side in _SIDES if summary["need"] in (side, "both") and side not in already]
    selected = candidates[:budget]
    summary.update(selected=selected, already_issued=already, deferred=candidates[budget:])
    return Plan(summary, tuple(drafts[side] for side in selected))


def preview(messages, service, *, budget):
    """Return only fixed single-service drafts. Budget counts new calls, from zero to two."""
    try:
        return _plan(messages, service, budget)
    except _INVALID:
        return None


def link(messages, service, extra, *, budget):
    """Verify a prefix in issuance order, including out-of-order or pending replies.

    selected, deferred and already_issued refer to the original decision.
    pending includes unspent selections. Only returns for those drafts or
    identical outstanding requests may extend this comparison.
    """
    try:
        plan = _plan(messages, service, budget)
        if not plan or not isinstance(extra, (list, tuple)):
            return None
        if any(m["role"] != "tool" and not (m["role"] == "assistant" and m.get("tool_calls")) for m in extra):
            return None
        issued = _requests(extra)
        if len(issued) > len(plan.queries) or not all(
            _same(req, draft) for req, draft in zip(issued, plan.queries)
        ):
            return None
        drafts = {side: service_preview._request(service, kind) for side, kind in _SIDES.items()}
        result, known = _observe([*messages, *extra], service, drafts)
        if any(m["role"] == "tool" and m["tool_call_id"] not in known for m in extra):
            return None
        for key in ("selected", "already_issued", "deferred"):
            result[key] = plan.summary[key]
        remaining = result["selected"][len(issued) :]
        result["pending"] = [s for s in _SIDES if s in remaining or s in result["pending"]]
        return result
    except _INVALID:
        return None
