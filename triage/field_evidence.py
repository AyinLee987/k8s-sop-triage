"""Assess visible field coverage independently of transport and root cause.

Use only the actual issued request and its immediate tool reply. Never
return resource names, raw fields, tool ids, or queries. No command execution.
"""

from __future__ import annotations

import re
from ipaddress import ip_address

from triage import (
    endpoint_dispatch,
    endpoint_overlap,
    endpoint_query,
    endpoint_retry,
    endpoint_scope,
    query_arguments,
    query_review,
    table_columns,
    tool_evidence,
    turn_replay,
)

_NAME = ".metadata.name"
_TYPE = ".spec.type"
_PORTS = table_columns._REPAIR[table_columns._PORTS]
_APP = table_columns._REPAIR[table_columns._APP]
_SERVICE = table_columns._REPAIR[table_columns._LABEL]
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,61}[A-Za-z0-9])?")
_INVALID = (ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError, OverflowError)


def _require(test):
    if not test:
        raise ValueError("unsupported field evidence")


def _issued(tool, params):
    """Compare equivalent EndpointSlice queries without changing the wire request."""
    return endpoint_retry._issue_params(params) if tool == "jq" else params


def _visible_params(tool, sent, data, *, original=None):
    """Call only after validating the actual echo. A previous query cannot prove this scope."""
    if _issued(tool, sent) is not sent:
        return query_review.service_scope_params(sent, data)
    # Other tools still need the explicit first query for an equivalent
    # follow-up with omitted nulls. The caller checks equivalence separately.
    return sent if original is None else _issued(tool, original)


def _verified(request, reply, tool, *, original=None):
    _require(query_arguments._plain(request, reply) and query_arguments._unambiguous(request, reply))
    fn = request["function"]
    _require(query_review.TOOLS[fn["name"]] == tool and type(fn["arguments"]) is str)
    params = query_review._object(fn["arguments"])
    state, body = turn_replay.visible_body(params, reply, fn["name"])
    _require(state == "verified")
    if original is not None:
        _require(tool_evidence.parameters_match(fn["name"], _issued(tool, original), params))
    data = query_review._object(body)
    params = _visible_params(tool, params, data, original=original)
    _require(query_review._classify(tool, params, data) == "nonempty" and params["namespace"] == "boutique")
    return params, data


def _summary(scope, checks):
    n = len(checks)
    complete = sum(checks)
    state = "absent" if not n else "missing" if not complete else "complete" if complete == n else "partial"
    return {"scope": scope, "state": state, "rows": n, "populated": complete}


def _populated(row):
    if _SERVICE in row:
        value = row[_SERVICE]
        if value == "<none>":
            return False
        _require(endpoint_scope._NAME.fullmatch(value))
        return True
    ports, app = row[_PORTS], row[_APP]
    if _TYPE in row:
        _require(row[_TYPE] in {"ClusterIP", "NodePort", "LoadBalancer", "ExternalName"})
    if ports != "<none>":
        for token in ports.split(","):
            _require(re.fullmatch(r"[1-9][0-9]{0,4}", token) and int(token) <= 65535)
    _require(app == "<none>" or _LABEL.fullmatch(app))
    return "<none>" not in (ports, app)


def _table(params, data, target):
    # Whitespace cannot delimit arbitrary values. Restrict the entire layout
    # to fields whose valid displayed values each occupy one token.
    _require(not params["filter_pattern"] and not params["label_selector"])
    _require(
        not params["field_selector"] or re.fullmatch(r"metadata\.name==?[a-z0-9.-]+", params["field_selector"])
    )
    if target is not None:
        endpoint_scope._name(target)
    paths = [part.partition(":")[2] for part in params["columns"].split(",")]
    layouts = {
        "services": ({_NAME, _PORTS, _APP}, {_NAME, _PORTS, _APP, _TYPE}),
        "endpointslices": ({_NAME, _SERVICE},),
    }
    _require(len(paths) == len(set(paths)) and set(paths) in layouts[params["kind"]])
    _require(re.fullmatch(r"[A-Za-z0-9_. \t-]+", data["header"]))
    names, _ = endpoint_scope._fields(params, len(data["rows"]))
    states = {}
    for text in data["rows"]:
        _require(re.fullmatch(r"[ -~\t]+", text))
        row = dict(zip(paths, text.split(), strict=True))
        name = endpoint_scope._name(row[_NAME])
        _require(name not in states and (not names or name in names))
        states[name] = _populated(row)
    if target is not None:
        return _summary("object", [states[target]] if target in states else [])
    return _summary("page", list(states.values()))


def table(request, reply, *, target=None):
    """Exact object name if supplied by the caller, else describe the whole page.

    Only inspect nonempty bound replies. A missing target, a visible placeholder
    and an unsupported layout are different outcomes. No fallback to a sibling.
    """
    try:
        params, data = _verified(request, reply, "table")
        return _table(params, data, target)
    except _INVALID:
        return {"state": "unverified"}


def _slices(request, reply):
    return _validate_slices(*_verified(request, reply, "jq"))


def _validate_slices(params, data):
    _require(
        params["kind"].lower() == "endpointslices" and data["scope"]["api_version"] == endpoint_retry._VERSION
    )
    return params, data


def _addresses(shape, row):
    if shape.address_key:
        _require(not shape.endpoint_key)
        groups = [row[shape.address_key]]
    else:
        (key,) = [k for k, v in shape.endpoint_fields.items() if v in endpoint_retry._ADDRESS]
        members = row[shape.endpoint_key]
        _require(type(members) is list)
        groups = []
        for member in members:
            _require(type(member) is dict and member.keys() == shape.endpoint_fields.keys())
            groups.append(member[key])
    n = 0
    for values in groups:
        _require(type(values) is list)
        for value in values:
            _require(type(value) is str and "%" not in value and len(value) <= 45)
            ip_address(value)
            n += 1
    return n


def addresses(request, reply):
    """Count slices with at least one visible IP, never infer readiness or reachability."""
    try:
        return _address_coverage(*_slices(request, reply))
    except _INVALID:
        return {"state": "unverified"}


def _named_ports(shape, row):
    ports = row[shape.slice_key]
    if ports is None or ports == []:
        return False
    _require(type(ports) is list)
    known = set()
    missing = False
    for port in ports:
        _require(type(port) is dict and port.keys() == {"name", "protocol", "port"})
        name, protocol, number = port["name"], port["protocol"], port["port"]
        if name is not None and name != "":
            _require(type(name) is str and endpoint_overlap._DNS.fullmatch(name) and name not in known)
            known.add(name)
        _require(protocol is None or protocol in ("TCP", "UDP", "SCTP"))
        _require(number is None or (type(number) is int and 1 <= number <= 65535))
        missing |= not (name and protocol and number)
    return not missing and len(endpoint_overlap._ports(shape, row, strict=True)) == len(ports)


def caller_ports(request, reply):
    """Count only the caller's projected slices with complete named port lists.

    This is independent of readiness and of any separate Service read.
    """
    try:
        return _caller_ports(*_slices(request, reply))
    except _INVALID:
        return {"state": "unverified"}


def _address_coverage(params, data):
    expr = params["jq_expr"]
    shape = endpoint_query._projection(expr)
    _require(not shape.address_index and not shape.port_key and not endpoint_dispatch._misleading_ready(shape))
    _require(endpoint_retry._address_mode(shape) == "strings")
    filtered = endpoint_retry._selection(expr)
    if shape.wrapped:
        # The pinned runner emits one array per API page for this projection.
        # Combine only this reply, before applying identity and scope checks.
        # The outer match count and original page layout remain untouched.
        pages = data["results"]
        _require(pages and all(type(page) is list for page in pages))
        _require(sum(map(len, pages)) <= data["total_items_processed"])
        visible = [row for page in pages for row in page]
        if not visible and filtered:
            if data["total_items_processed"]:
                endpoint_scope.projected(expr, data, shape, [])
            return _summary("slices", [])
        rows = endpoint_query._validate_rows(shape, data, visible, expr)
    else:
        rows = endpoint_query._rows(shape, data, expr=expr)
    _require(filtered or len(rows) == data["total_items_processed"])
    counts = [_addresses(shape, row) for row in rows]
    if sum(counts):
        _require(endpoint_retry._address_count(shape, rows) == sum(counts))
    return _summary("slices", [n > 0 for n in counts])


def _caller_ports(params, data):
    shape, filtered, service, _, _ = endpoint_overlap._member_plan(params["jq_expr"])
    _require(shape.port_service and not filtered and not endpoint_dispatch._misleading_ready(shape))
    rows = endpoint_overlap._member_rows(params, data, shape, filtered, service)
    selected = []
    for row in rows:
        members = row[shape.endpoint_key]
        _require(
            type(members) is list
            and all(type(m) is dict and m.keys() == shape.endpoint_fields.keys() for m in members)
        )
        if row[service] == shape.port_service:
            selected.append(_named_ports(shape, row))
    return _summary("caller_slices", selected)


def _coverage(kind, request, params, data):
    """Apply an adopted layout to an independently verified nonempty response."""
    try:
        fn = request["function"]
        _require(type(fn["arguments"]) is str and params["namespace"] == "boutique")
        _require(query_review.TOOLS[fn["name"]] == ("table" if kind == "table_fields" else "jq"))
        if kind == "table_fields":
            return _table(params, data, None)
        check = {"address_field": _address_coverage, "caller_ports": _caller_ports}[kind]
        return check(*_validate_slices(params, data))
    except _INVALID:
        return {"state": "unverified"}
