"""Plan one explicit Service/EndpointSlice comparison from visible messages only.

The manifest supplies a reference, never a live mapping. Separate reads need
not be simultaneous and cannot identify the receiver of a business request.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from triage import (
    endpoint_evidence,
    endpoint_overlap,
    endpoint_scope,
    holmes_io,
    query_review,
    service_preview,
    service_projection,
    service_requirements,
    service_targets,
    tool_coach,
    tool_evidence,
)

_SIDES = {"service": "services", "slice": "endpointslices"}
_INVALID = (*service_targets._INVALID, StopIteration)


@dataclass(frozen=True)
class Plan:
    summary: dict
    queries: tuple[dict, ...] = field(repr=False)


def _requests(messages):
    return [req for m in messages if m["role"] == "assistant" for req in m.get("tool_calls") or ()]


def _same(req, draft, *, reserve=False):
    fn = req["function"]
    if fn["name"] != draft["name"]:
        return False
    sent = query_review._object(fn.get("arguments"))
    if reserve:
        # A historical call may omit a selector that our fixed read sets to null.
        # A newly dispatched batch must still match its actual plan exactly.
        return tool_evidence.parameters_match(fn["name"], draft["arguments"], sent)
    return holmes_io._same_json(sent, draft["arguments"])


def _readiness(shape, rows, name_key, address):
    # Scope verification has already bound names, rows and the Service
    # label. Keep names internal, comparing only the current evidence window.
    ready, unavailable = set(), set()
    all_flags = []
    for row in rows:
        members = row[shape.endpoint_key]
        flags = [endpoint_evidence._ready(shape.endpoint_fields, m) for m in members]
        all_flags.extend(flags)
        if name_key is None:
            continue
        if flags and all(v is False for v in flags):
            unavailable.add(row[name_key])
        elif any(flag is True and m[address] for m, flag in zip(members, flags, strict=True)):
            ready.add(row[name_key])
    return {
        "none_ready": bool(all_flags) and all(v is False for v in all_flags),
        "ready_names": ready,
        "unavailable_names": unavailable,
    }


def _projected_gaps(params, service, shape, filtered, rows):
    # Only a full service-scoped projection of the same three fields can
    # establish that the fixed read would see missing values again. Never
    # generalize a filtered subset or silently accept malformed port tuples.
    if (
        filtered
        or params["field_selector"] is not None
        or params["label_selector"] != "kubernetes.io/service-name=" + service
        or shape.port_key
        or shape.slice_access != "optional"
        or shape.slice_fields != {"name": ".name", "protocol": ".protocol", "port": ".port"}
    ):
        return False
    for row in rows:
        # _member_rows and _group already checked projected keys and arrays.
        for port in row[shape.slice_key]:
            name, protocol, number = port["name"], port["protocol"], port["port"]
            if (
                (name is not None and (type(name) is not str or not endpoint_overlap._DNS.fullmatch(name)))
                or protocol not in (None, "TCP", "UDP", "SCTP")
                or (number is not None and not (type(number) is int and 1 <= number <= 65535))
                or None not in (name, protocol, number)
            ):
                return False
    return True


def _slice(pos, service, params, data):
    # A result may have been selected by a label or name absent from its
    # projection. Do not let uncheckable predicates suppress a fresh read.
    shape, filtered, label, address, _ = endpoint_overlap._member_plan(params["jq_expr"])
    name_key = next((k for k, v in shape.fields.items() if v == ".metadata.name"), None)
    by_name = any(endpoint_scope._fields(params, data["total_items_processed"]))
    if name_key is None and by_name:
        return None
    if filtered:
        # The scope checker below validates each projected name and label.
        # Here require that it can check *all* branches of the disjunction.
        terms = endpoint_scope._predicates(params["jq_expr"], {service})
        if not terms or (terms[1] and name_key is None):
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
    members = endpoint_overlap._member_rows(params, data, shape, filtered, label)
    rows = [row for row in members if row[label] == service]
    facts = _readiness(shape, rows, name_key, address)
    # A scoped negative can veto a witness on that very slice. It cannot
    # supply a Service-wide review or suppress a missing full read by itself.
    veto_only = by_name and not ref["ready_addressed"]
    if veto_only and not facts["unavailable_names"]:
        return None
    if by_name:
        facts["none_ready"] = False
    # Preserve the existing reference counts. This flag cannot be used
    # unless the caller explicitly guarantees a stable snapshot.
    facts["projected_gaps"] = bool(
        ref["ready_addressed"]
        and ref["target_unresolved"] == ref["ready_addressed"]
        and _projected_gaps(params, service, shape, filtered, rows)
    )
    return {**ref, **facts, "veto_only": veto_only}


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
    ready_names = {name for _, ref in rows for name in ref["ready_names"]}
    if any(ready_names.intersection(ref["unavailable_names"]) for _, ref in rows):
        return None, None, True
    rows = [entry for entry in rows if not entry[1]["veto_only"]]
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


def _observe(messages, service, drafts, since_turn, stable_snapshot):
    arrivals = tool_coach._arrivals(messages, latest_only=False)
    turns = (m for m in messages if m["role"] == "assistant")
    issued, earlier = {}, set()
    for turn, msg in enumerate(turns, 1):
        for req in msg.get("tool_calls") or ():
            for side, draft in drafts.items():
                if _same(req, draft, reserve=True):
                    issued[req["id"]] = side
                    if since_turn is not None and turn < since_turn:
                        earlier.add(req["id"])
    waiting = set(issued)
    rows = {side: [] for side in _SIDES}
    unverified = set()
    for pos, req, reply in arrivals:
        cid = req["id"]
        waiting.discard(cid)
        # An old call can settle now without becoming a fresh observation.
        # Never slice the history: issue numbers and pending IDs must survive.
        if since_turn is not None and pos["turn"] < since_turn:
            continue
        result = _read(service, pos, req, reply)
        if result:
            side, item = result
            rows[side].append((pos, item))
        elif cid in issued:
            unverified.add(issued[cid])
    selector, mapping = _mapping(service, rows["service"])
    basis, ref, inconsistent = _reference(rows["slice"])
    conflict = mapping == "conflict" or inconsistent
    summary = {
        "need": "conflict" if conflict else _need(mapping, ref),
        "mapping": mapping,
        "selector": selector,
        "target_ready": ref["target_ready"] if ref and mapping == "verified" else None,
        "slice_basis": basis,
        "evidence": {side: [pos for pos, _ in records] for side, records in rows.items()},
        "unverified": [side for side in _SIDES if side in unverified],
        "pending": [side for side in _SIDES if any(issued[cid] == side for cid in waiting)],
    }
    if (
        stable_snapshot
        and summary["need"] == "slice"
        and mapping == "verified"
        and selector == "matches"
        and not unverified
        and len(arrivals) == len(_requests(messages))
        and len(rows["slice"]) == 1
        and ref
        and ref["projected_gaps"]
    ):
        summary["need"] = "review_port_values"
    if summary["need"] in ("review_partial", "review_port_values"):
        summary["ready_ports"] = {
            "members": ref["ready_addressed"],
            "matched": ref["target_ready"],
            "different": ref["target_other"],
            "unresolved": ref["target_unresolved"],
        }
    if since_turn is not None:
        old = {issued[cid] for cid in earlier}
        current = {issued[cid] for cid in issued.keys() - earlier}
        summary["window"] = {
            "since_turn": since_turn,
            "earlier_fixed": [s for s in _SIDES if s in old],
            "earlier_pending": [s for s in _SIDES if any(issued[cid] == s for cid in earlier & waiting)],
            "blocked_by_prior": [s for s in _SIDES if s in old - current and summary["need"] in (s, "both")],
        }
    return summary, issued


def _plan(messages, service, budget, since_turn, stable_snapshot):
    if type(stable_snapshot) is not bool or type(budget) is not int or not 0 <= budget <= 2:
        return None
    if since_turn is not None and (
        type(since_turn) is not int
        or not 1 <= since_turn <= 1 + sum(m["role"] == "assistant" for m in messages)
    ):
        return None
    drafts = {side: service_preview._request(service, kind) for side, kind in _SIDES.items()}
    summary, issued = _observe(messages, service, drafts, since_turn, stable_snapshot)
    already = [side for side in _SIDES if side in issued.values()]
    candidates = [side for side in _SIDES if summary["need"] in (side, "both") and side not in already]
    selected = candidates[:budget]
    summary.update(selected=selected, already_issued=already, deferred=candidates[budget:])
    return Plan(summary, tuple(drafts[side] for side in selected))


def preview(messages, service, *, budget, since_turn=None, stable_snapshot=False):
    """Offer up to two fixed reads. Optionally require observations issued from this assistant turn on.

    The next turn is a valid boundary. Older requests still reserve their
    fixed reads, including omitted null selectors. No clock-based turn inference.
    Opt into stable_snapshot only if the caller guarantees identical underlying
    objects for additional reads. A service label or namespace is not such a guarantee.
    """
    try:
        return _plan(messages, service, budget, since_turn, stable_snapshot)
    except _INVALID:
        return None


def link(messages, service, extra, *, budget, since_turn=None, stable_snapshot=False):
    """Verify a prefix in issuance order, including out-of-order or pending replies.

    selected, deferred and already_issued refer to the original decision.
    pending includes unspent selections. Only returns for those drafts or
    identical outstanding requests may extend this comparison. Supply the
    same since_turn and stable_snapshot as preview. Validate against the original prefix.
    """
    try:
        plan = _plan(messages, service, budget, since_turn, stable_snapshot)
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
        result, known = _observe([*messages, *extra], service, drafts, since_turn, stable_snapshot)
        if any(m["role"] == "tool" and m["tool_call_id"] not in known for m in extra):
            return None
        for key in ("selected", "already_issued", "deferred"):
            result[key] = plan.summary[key]
        remaining = result["selected"][len(issued) :]
        result["pending"] = [s for s in _SIDES if s in remaining or s in result["pending"]]
        return result
    except _INVALID:
        return None
