"""Relate a Service's verified targetPort to ready members on that Service's own slice rows."""

from __future__ import annotations

from collections import Counter, defaultdict
from ipaddress import ip_address

from triage import (
    coach_feedback,
    endpoint_evidence,
    endpoint_overlap,
    endpoint_retry,
    grading_feedback,
    holmes_io,
    query_review,
    service_field_review,
    service_projection,
    trajectory,
    turn_replay,
)
from triage import endpoint_query as jq

_INVALID = (AttributeError, TypeError, ValueError, KeyError, IndexError, RecursionError, OverflowError)
_LABEL = "kubernetes.io/service-name="


def _mapping(name, services, cutoff):
    visible = [
        (event, items[name]) for event, items in services if event["visible_from"] <= cutoff and name in items
    ]
    visible.sort(key=lambda pair: (pair[0]["visible_from"], pair[0]["call"]))
    calls = [
        {"call": event["call"], "visible_from": event["visible_from"], "ports": item["ports"]}
        for event, item in visible
    ]
    if not visible:
        return "unknown", "no_service", calls
    apps = {item["selected_app"] for _, item in visible}
    if len(apps) != 1:
        return "conflict", "conflict", calls
    selector = "matches" if service_projection.expected_app(name) in apps else "different"
    ports = {item["ports"] for _, item in visible}
    if "different" in ports:
        mapping = "conflict" if "matches" in ports else "different"
    elif "unresolved" in ports:
        mapping = "unresolved"
    elif "matches" in ports:
        mapping = "verified"
    else:
        mapping = "incomplete"
    return selector, mapping, calls


def _group(shape, rows, service, address, selected):
    groups = defaultdict(list)
    for row in rows:
        name = row[service]
        jq._require(isinstance(name, str) and name in service_projection._PORTS)
        jq._require(selected is None or name == selected)
        # A returned port may be incomplete. Reject impossible projected keys,
        # contradictory aliases or malformed names before comparing tuples.
        endpoint_overlap._ports(shape, row, strict=True)
        members = row[shape.endpoint_key]
        jq._require(isinstance(members, list))
        for member in members:
            jq._require(isinstance(member, dict) and member.keys() == shape.endpoint_fields.keys())
            values = member[address]
            jq._require(isinstance(values, list))
            for value in values:
                jq._require(isinstance(value, str) and "%" not in value)
                ip_address(value)
        groups[name].append(row)
    return groups


def _item(name, shape, rows, services, visible_from):
    selector, mapping, calls = _mapping(name, services, visible_from)
    counts = None
    if mapping == "verified":
        # A matches row verified the complete Service tuple in one reply.
        # Never fall back to the manifest alone or compare the public Service port.
        title, _, target = service_projection._PORTS[name]
        counts = endpoint_evidence._count(shape, rows, (title, "TCP", target))
    return {
        "service": name,
        "selector": selector,
        "mapping": mapping,
        "service_calls": [item["call"] for item in calls],
        "service_checks": calls,
        "counts": counts,
    }


def assess(params, data, services, visible_from):
    """Consume linked, independently checked Service observations and one slice page."""
    try:
        params, data = query_review._object(params), query_review._object(data)
        if (
            not query_review._valid_query("jq", params)
            or params["namespace"] != "boutique"
            or params["kind"].lower() != endpoint_retry._RESOURCE
            or query_review._classify("jq", params, data) != "nonempty"
            or data["scope"]["api_version"] != endpoint_retry._VERSION
        ):
            return {"state": "unverified", "items": []}
        selected = params["label_selector"] or ""
        if selected:
            jq._require(selected.startswith(_LABEL) and selected[len(_LABEL) :] in service_projection._PORTS)
        shape, filtered, service, address, _ = endpoint_overlap._member_plan(params["jq_expr"])
    except _INVALID:
        return {"state": "unsupported", "items": []}
    try:
        rows = jq._rows(shape, data)
        jq._require(filtered or len(rows) == data["total_items_processed"])
        if shape.port_key:
            jq._empty_ports(shape, rows)
        groups = _group(shape, rows, service, address, selected[len(_LABEL) :] or None)
        items = [_item(name, shape, groups[name], services, visible_from) for name in sorted(groups)]
        return {"state": "checked", "items": items}
    except _INVALID:
        return {"state": "ambiguous", "items": []}


def _linked(raw, *, review_fields=False):
    """Bind both kinds of pages once. Callers must still apply the observation cutoff."""
    if raw.get("record_only") or holmes_io.problem(raw):
        raise ValueError("unverified history")
    grading_feedback.verified_assignment(raw)
    trace = trajectory.review(raw)
    projection = turn_replay.project(raw, trace)
    if not projection.get("available"):
        raise ValueError("unverified chronology")
    services, slices = [], []
    for row, pair, valid in _pages(raw, trace, projection):
        params, data = pair
        resource = params["kind"].lower()
        if resource == "services" and valid:
            if review_fields:
                _, view, reasons = service_field_review.assess(params, data)
                if reasons:
                    row = {**row, "supplemental": reasons}
            else:
                view = service_projection.summarize(params, data)
            if view:
                services.append((row, {item["service"]: item for item in view["items"]}))
        elif resource == endpoint_retry._RESOURCE:
            slices.append((row, pair if valid else None))
    return services, slices, trace["turns"]


def _pages(raw, trace, projection):
    """Yield private query data and the independent response binding decision."""
    messages = holmes_io.evidence_history(raw)
    requests = {r["id"]: r for m in messages if m["role"] == "assistant" for r in m.get("tool_calls") or ()}
    replies = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
    for row, pair in query_review._linked_queries(raw, trace):
        if row["kind"] != "jq" or row["category"] != "nonempty" or not pair:
            continue
        call = raw["tool_calls"][row["call"] - 1]
        cid = call["tool_call_id"]
        event = projection["events"][row["call"] - 1]
        valid = event["response"] == "verified" and coach_feedback.bound(requests[cid], replies[cid], call)
        yield row, pair, valid


def _inspect(raw, *, with_members):
    services, slices, _ = _linked(raw)
    results = []
    for row, pair in slices:
        position = {key: row[key] for key in ("call", "turn", "visible_from")}
        view = assess(*pair, services, row["visible_from"]) if pair else {"state": "unverified", "items": []}
        if with_members:
            # Keep generic page counts separate from the stricter per-Service groups.
            view["page_counts"] = endpoint_evidence.summarize(*pair) if pair else None
        results.append({**position, **view})
    return sorted(results, key=lambda item: (item["visible_from"], item["call"]))


def inspect(raw, *, with_members=False):
    """Check nonempty linked pages in one dialogue. Zero witnesses never establishes failure."""
    try:
        return {"version": 1, "state": "ready", "rows": _inspect(raw, with_members=with_members)}
    except _INVALID:
        return {"version": 1, "state": "abstain", "rows": []}


def cohort(reviews):
    """Count pages, Service names per page, and individual member witnesses separately."""
    rows = [row for view in reviews.values() for row in view["rows"]]
    groups = [item for row in rows for item in row["items"]]
    checked = [g for g in groups if g["counts"] is not None]
    matched = [g for g in checked if g["counts"]["target_ready"]]
    return {
        "summary": {
            "investigations": dict(sorted(Counter(v["state"] for v in reviews.values()).items())),
            "linked_nonempty": len(rows),
            "pages": dict(sorted(Counter(row["state"] for row in rows).items())),
            "service_groups": len(groups),
            "mappings": dict(sorted(Counter(g["mapping"] for g in groups).items())),
            "members": {
                key: sum(g["counts"][key] for g in checked)
                for key in ("ready_addressed", "target_ready", "target_other", "target_unresolved")
            },
            "pages_with_target": sum(
                any(g["counts"] and g["counts"]["target_ready"] for g in row["items"]) for row in rows
            ),
            "groups_with_target": len(matched),
            "groups_with_target_and_different_selector": sum(g["selector"] == "different" for g in matched),
        },
        "runs": reviews,
    }
