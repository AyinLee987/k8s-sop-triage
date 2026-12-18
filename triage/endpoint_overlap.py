"""Compare explicitly ready EndpointSlice witnesses inside one visible result.

Only report manifest Service names and counts. A shared targetRef.name and
address do not establish Pod identity or delivery of a client request.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from ipaddress import ip_address
from itertools import combinations

from triage import (
    cart_slice_fields,
    endpoint_retry,
    endpoint_scope,
    query_review,
    service_projection,
)
from triage import endpoint_evidence as evidence
from triage import endpoint_query as jq

_LABEL = ".metadata.labels[@]"
_TARGET = {".targetRef.name", "[.targetRef.name]"}
_READY = {".conditions", ".conditions.ready"}
_DNS = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")


def _one(fields, choices):
    (key,) = [k for k, path in fields.items() if path in choices]
    return key


def _member_plan(expr):
    expr, port_service = cart_slice_fields.split(expr)
    shape = jq._projection(expr, target_list=True)
    before, _, projection = jq._compact(expr).partition("{")
    # _compact masks all string literals. Check the one in the output
    # constructor, never one earlier in a predicate or inside a regex.
    jq._require(projection.count("@") == 1 and "~" not in projection)
    literals = [json.loads(m[0]) for m in jq._LITERAL.finditer(expr)]
    jq._require(len(literals) == before.count("@") + 1 and literals[-1] == "kubernetes.io/service-name")
    service = _one(shape.fields, {_LABEL})
    jq._require(shape.endpoint_key and not shape.address_key and not shape.address_index)
    for key, path in shape.fields.items():
        if key not in {service, shape.slice_key, shape.endpoint_key}:
            jq._require(path in {".metadata.name", ".metadata.creationTimestamp"})
    address = _one(shape.endpoint_fields, endpoint_retry._ADDRESS)
    ready = _one(shape.endpoint_fields, _READY)
    if port_service is not None:
        jq._require("select(" not in before and shape.slice_access == "guarded")
        jq._require(shape.slice_key == cart_slice_fields.ALIAS)
        shape.port_service = port_service
        shape.service_key = service
    return shape, "select(" in before, service, address, ready


def _plan(expr):
    shape, filtered, service, address, ready = _member_plan(expr)
    fields = shape.endpoint_fields
    target = _one(fields, _TARGET)
    jq._require(not (fields.keys() - {target, address, ready, shape.port_key}))
    return shape, filtered, service, target, address


def _ports(shape, row, *, strict=False):
    if not shape.slice_key or (shape.port_service and row[shape.service_key] != shape.port_service):
        return set()
    if shape.slice_access == "guarded" and row[shape.slice_key] is None:
        # Only the checked parent guard may return null for this array
        # constructor. Preserve member facts without claiming a port.
        return set()
    if shape.slice_fields:
        # Constructing an object per port always emits all projected keys.
        # Do not accept an unrelated response even for the non-port checks.
        values = row[shape.slice_key]
        jq._require(isinstance(values, list))
        for port in values:
            jq._require(isinstance(port, dict) and port.keys() == shape.slice_fields.keys())
            observed = {}
            for key, path in shape.slice_fields.items():
                value = port[key]
                other = observed.setdefault(path, value)
                jq._require(type(value) is type(other) and value == other)
    if not jq._has_numbers(shape, row):
        return set()
    ports = set()
    for port in row[shape.slice_key]:
        item = evidence._port_tuple(shape, port)
        if item and item[1] in ("TCP", "UDP", "SCTP") and _DNS.fullmatch(item[0]):
            ports.add(item)
        elif item and strict:
            raise ValueError("invalid slice port")
    return ports


def _shared(sites):
    pairs = []
    for a, b in combinations(sorted(sites), 2):
        shared = sites[a].keys() & sites[b].keys()
        if not shared:
            continue
        same_port = {k[0] for k in shared if sites[a][k] & sites[b][k]}
        pairs.append(
            {
                "services": [a, b],
                "expected_same_app": service_projection.expected_app(a) == service_projection.expected_app(b),
                "shared_targets": len({k[0] for k in shared}),
                "with_equal_slice_port": len(same_port),
            }
        )
    return pairs


def _member_rows(params, data, shape, filtered, service):
    rows = jq._slice_rows(shape, data)
    jq._require(filtered or len(rows) == data["total_items_processed"])
    endpoint_scope.verify(params, data["total_items_processed"], shape, rows, service)
    if shape.port_key:
        # These projections address a nonexistent nested port field.
        # Its missing value can never substitute for the slice's own port.
        jq._empty_ports(shape, rows)
    return rows


def _count(params, data, shape, filtered, service, target, address):
    rows = _member_rows(params, data, shape, filtered, service)
    sites = defaultdict(lambda: defaultdict(set))
    count = 0
    for row in rows:
        name = row[service]
        jq._require(isinstance(name, str) and name in service_projection._PORTS)
        ports = _ports(shape, row)
        members = row[shape.endpoint_key]
        jq._require(isinstance(members, list))
        for member in members:
            jq._require(isinstance(member, dict) and member.keys() == shape.endpoint_fields.keys())
            if evidence._ready(shape.endpoint_fields, member) is not True:
                continue
            ref = member[target]
            if shape.endpoint_fields[target] == "[.targetRef.name]":
                jq._require(isinstance(ref, list) and len(ref) == 1)
                ref = ref[0]
            jq._require(
                isinstance(ref, str) and len(ref) <= 253 and all(_DNS.fullmatch(k) for k in ref.split("."))
            )
            addresses = member[address]
            jq._require(isinstance(addresses, list) and addresses)
            for value in addresses:
                jq._require(isinstance(value, str) and "%" not in value)
                ip_address(value)
                # Compare exact source strings. Never pair independently flattened lists.
                sites[name][ref, value].update(ports)
            count += 1
    return {"slices": len(rows), "ready_members": count, "pairs": _shared(sites)}


def assess(params, data):
    """Only a direct field from this page can identify a service or target."""
    if (
        not query_review._valid_query("jq", params)
        or params["kind"].lower() != "endpointslices"
        or params["namespace"] != "boutique"
        or not isinstance(data, dict)
        or query_review._classify("jq", params, data) != "nonempty"
        or data["scope"]["api_version"] != "discovery.k8s.io/v1"
    ):
        return "scope", None
    try:
        plan = _plan(params["jq_expr"])
    except (ValueError, RecursionError):
        return "unsupported", None
    try:
        return "checked", _count(params, data, *plan)
    except (ValueError, RecursionError):
        return "ambiguous", None


def summarize(params, data):
    return assess(params, data)[1]


def _selector_checks(pair, row, services):
    """Do not infer the second Service's selector from a shared target or a filter."""
    checks = []
    for event, items in services:
        observed = event["visible_from"]
        if observed > row["visible_from"]:
            continue
        timing = "while_pending"
        if observed <= row["turn"]:
            timing = "prior"
        elif observed == row["visible_from"]:
            timing = "same_decision"
        a, b = pair["services"]
        for name, other in ((a, b), (b, a)):
            if name not in items or not items[name]["changed"]:
                continue
            app = items[name]["selected_app"]
            if app != service_projection.expected_app(other):
                continue
            peer = "not_observed"
            if other in items:
                peer = "same_app" if items[other]["selected_app"] == app else "other_app"
            checks.append(
                {
                    "call": event["call"],
                    "visible_from": observed,
                    "timing": timing,
                    "service": name,
                    "selected_app": app,
                    "peer_selector": peer,
                }
            )
    return sorted(checks, key=lambda r: (r["visible_from"], r["call"], r["service"]))


def link_selectors(page, row, services):
    """Only pair observations available by this decision, with timing made explicit."""
    for pair in page["pairs"]:
        if not pair["expected_same_app"]:
            pair["selector_checks"] = _selector_checks(pair, row, services)
    names = {name for pair in page["pairs"] for name in pair["services"]}
    service_projection.link_conflicts(page, names, row["visible_from"], services)
