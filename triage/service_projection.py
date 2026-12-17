"""Check a Service selector against the v0.10.3 manifest from a single verified jq result.

Never run an expression or trust a result alias in place of its source path.
No service address, free-form selector, resource identifier or query is exported.
"""

from __future__ import annotations

import json
import re
from collections import Counter

from triage import endpoint_query as jq
from triage import query_review
from triage.boutique import BOUTIQUE_DEPLOYMENTS

# The isolated reviewer does not load YAML. Tests compare this whitelist
# with ALL Service definitions including the public frontend alias.
_PORTS = {
    "adservice": ("grpc", 9555, 9555),
    "cartservice": ("grpc", 7070, 7070),
    "checkoutservice": ("grpc", 5050, 5050),
    "currencyservice": ("grpc", 7000, 7000),
    "emailservice": ("grpc", 5000, 8080),
    "frontend": ("http", 80, 8080),
    "frontend-external": ("http", 80, 8080),
    "paymentservice": ("grpc", 50051, 50051),
    "productcatalogservice": ("grpc", 3550, 3550),
    "recommendationservice": ("grpc", 8080, 8080),
    "redis-cart": ("tcp-redis", 6379, 6379),
    "shippingservice": ("grpc", 50051, 50051),
}
_FIELDS = {
    "name": ".metadata.name",
    "selector": ".spec.selector",
    "type": ".spec.type",
    "labels": ".metadata.labels",
    "created": ".metadata.creationTimestamp",
    "creationTimestamp": ".metadata.creationTimestamp",
    "clusterIP": ".spec.clusterIP",
}
_PORT_KEYS = {"name", "port", "targetPort", "protocol"}


def visible_jq(req, reply, *, replay_mode=None):
    """Read one unambiguous visible jq reply. Caller must first bind its tool call ID."""
    from triage import query_arguments, turn_replay

    fn = req["function"]
    name = fn["name"]
    if name != "kubernetes_jq_query" or reply.get("name") != name:
        return None
    if not query_arguments._unambiguous(req, reply) or any(
        x.get("images") not in (None, []) or x.get("data") not in (None, "") for x in (req, fn, reply)
    ):
        return None
    params = query_review._object(fn["arguments"])
    state, body = turn_replay.visible_body(params, reply, name, replay_mode=replay_mode)
    if state != "verified" or reply.get("status", "success") != "success":
        return None
    data = query_review._object(body)
    return query_review.service_scope_params(params, data), data


def expected_app(name):
    return "frontend" if name == "frontend-external" else name


def _projection(expr):
    text = jq._compact(expr)
    wrapped = text.startswith("[")
    if wrapped:
        jq._require(text.endswith("]"))
        text = text[1:-1]
    # Check the grammar here. Name constraints below can veto an impossible
    # row, but can never fill an absent name or execute a stored regex.
    prefix = re.match(
        r"^\.items(?:\[\]|\|\.\[\])\|"
        r"(select\((?:\.metadata\.name\|test\(@\)|\.metadata\.name==@(?:or\.metadata\.name==@)*)\)\|)?",
        text,
    )
    jq._require(prefix)
    fields = jq._fields(text[prefix.end() :])
    return jq._Shape(wrapped, fields), bool(prefix[1])


def _allowed_names(params, filtered):
    """Validate fixed field selectors and direct name equalities, never a regex or label expression."""
    allowed = set(_PORTS)
    single = False
    fields = params["field_selector"]
    if fields:
        for term in fields.split(","):
            match = re.fullmatch(r"metadata\.(name|namespace)(==|!=|=)([a-z0-9][a-z0-9.-]*)", term)
            jq._require(match)
            key, op, name = match.groups()
            if key == "namespace":
                matches = name == params["namespace"]
                if (op == "!=" and matches) or (op != "!=" and not matches):
                    allowed.clear()
            elif op == "!=":
                allowed.discard(name)
            else:
                single = True
                allowed.intersection_update((name,))
    if filtered:
        expr = params["jq_expr"]
        prefix = jq._compact(expr).partition("{")[0]
        if ".metadata.name==@" in prefix:
            literals = [json.loads(m[0]) for m in jq._LITERAL.finditer(expr)]
            jq._require(len(literals) == prefix.count("@"))
            allowed.intersection_update(literals)
    return allowed, single


def _port_columns(ports):
    jq._require({"port", "targetPort"} <= ports.keys() <= _PORT_KEYS)
    jq._require(all(path == "." + name for name, path in ports.items()))
    return ports


def _columns(fields):
    ports = None
    for key, path in fields.items():
        if key == "ports":
            if path == ".spec.ports":
                continue
            part = re.fullmatch(r"\[\.spec\.ports\[\]\??\|(\{.*\})\]", path)
            jq._require(part)
            ports = _port_columns(jq._fields(part[1], shorthand=True))
        else:
            jq._require(_FIELDS.get(key) == path)
    return ports


def _port_state(name, ports, selected):
    if not isinstance(ports, list) or len(ports) != 1 or not isinstance(port := ports[0], dict):
        return "unresolved"
    if (
        (not selected and not _PORT_KEYS <= port.keys())
        or not all(type(port[k]) is int and 1 <= port[k] <= 65535 for k in ("port", "targetPort"))
        or "name" in port
        and (not isinstance(port["name"], str) or not port["name"])
        or "protocol" in port
        and port["protocol"] not in ("TCP", "UDP", "SCTP")
    ):
        return "unresolved"
    title, number, target = _PORTS[name]
    if (port["port"], port["targetPort"]) != (number, target):
        return "different"
    if port.get("protocol", "TCP") != "TCP" or port.get("name", title) != title:
        return "different"
    return "matches" if _PORT_KEYS <= port.keys() else "partial"


def assess(params, data):
    """Require both fields in one result row of a verified v1 Service query."""
    if (
        not query_review._valid_query("jq", params)
        or params["kind"].lower() != "services"
        or params["namespace"] != "boutique"
        or not isinstance(data, dict)
        or query_review._classify("jq", params, data) != "nonempty"
        or data["scope"]["api_version"] != "v1"
    ):
        return "scope", None
    try:
        shape, filtered = _projection(params["jq_expr"])
        if not all(shape.fields.get(k) == _FIELDS[k] for k in ("name", "selector")):
            return "missing_pair", None
        selected = _columns(shape.fields)
        allowed, single = _allowed_names(params, filtered)
    except (RecursionError, ValueError):
        return "unsupported", None
    try:
        rows = jq._rows(shape, data)
    except (RecursionError, ValueError):
        return "ambiguous", None
    return _check_rows(rows, selected, allowed, single, filtered, data["total_items_processed"])


def _check_rows(rows, selected, allowed, single, filtered, total):
    """Validate complete rows only after the request, original keys and source paths were checked."""
    if single and total != 1:
        return "ambiguous", None
    if not filtered and len(rows) != total:
        return "ambiguous", None
    items = {}
    for row in rows:
        name, selector = row["name"], row["selector"]
        if (
            not isinstance(name, str)
            or name not in allowed
            or name in items
            or not isinstance(selector, dict)
            or selector.keys() != {"app"}
            or selector["app"] not in BOUTIQUE_DEPLOYMENTS
        ):
            return "ambiguous", None
        # A mapped object constructor always emits all requested keys (null
        # when absent). A different key set cannot come from this projection.
        if selected and (
            not isinstance(row["ports"], list)
            or any(not isinstance(p, dict) or p.keys() != selected.keys() for p in row["ports"])
        ):
            return "ambiguous", None
        expected = expected_app(name)
        items[name] = {
            "service": name,
            "expected_app": expected,
            "selected_app": selector["app"],
            "changed": selector["app"] != expected,
            "ports": _port_state(name, row["ports"], selected) if "ports" in row else "not_projected",
        }
    return "checked", {"items": [items[name] for name in sorted(items)]}


def summarize(params, data):
    """Expose only field pairs whose source and orientation can be checked."""
    return assess(params, data)[1]


def evidence(view):
    """Keep differences only. Counts include the other rows in this single response."""
    records = view["items"]
    return {
        "rows": len(records),
        "ports": dict(sorted(Counter(r["ports"] for r in records).items())),
        "differences": [dict(r) for r in records if r["changed"] or r["ports"] == "different"],
    }


def _live_callers(messages, calls, turn):
    """Check cross-page conflicts strictly before the Service request.

    The request index uses issuance order. The projection uses archive slots.
    Only call IDs connect the two coordinate systems, never archived results.
    """
    from triage import cart_request_review

    issued = []
    decision = 0
    for cutoff, message in enumerate(messages):
        if message["role"] == "assistant":
            decision += 1
            if decision == turn:
                break
            issued.extend(req["id"] for req in message.get("tool_calls") or ())
    else:
        return {}
    index = cart_request_review.review(messages[:cutoff])
    if not index:
        return {}
    slots = {entry["tool_call_id"]: i for i, entry in enumerate(calls, 1)}
    live = {}
    for request in index["requests"]:
        for ref in request["references"]:
            if "rpc" not in ref:
                continue
            call = slots[issued[ref["issued"] - 1]]
            key = (call, ref["visible_from"], ref["rpc"], ref["code"])
            live.setdefault(key, []).append((ref["error_line"], ref["completion_line"]))
    return live


def link_callers(page, events, turn, *, messages, calls):
    """Use a same-page witness still supported when the query was issued."""
    live = None
    for row in page["differences"]:
        earlier = []
        for event in events:
            if event["visible_from"] > turn or "cart_reply" not in event:
                continue
            for group in event["cart_reply"]["groups"]:
                if group["state"] == "caller" and group["rpc"].split(".")[0] == row["service"]:
                    if live is None:
                        live = _live_callers(messages, calls, turn)
                    key = (event["call"], event["visible_from"], group["rpc"], group["code"])
                    if not (pairs := live.get(key)):
                        continue
                    prior = {
                        "call": event["call"],
                        "visible_from": event["visible_from"],
                        "rpc": group["rpc"],
                        "code": group["code"],
                    }
                    # Never rewrite the original page or silently reuse its
                    # first example if a different request is now the witness.
                    if (group["error_line"], group["completion_line"]) not in pairs:
                        error, done = min(pairs, key=lambda pair: pair[1])
                        prior.update(error_line=error, completion_line=done)
                    earlier.append(prior)
        row["prior_cart_calls"] = earlier


def link_conflicts(page, names, cutoff, services):
    """Show every already-visible app for a disputed Service. Reply order cannot resolve it."""
    conflicts = []
    for name in sorted(names):
        observations = [
            {
                "call": event["call"],
                "visible_from": event["visible_from"],
                "selected_app": items[name]["selected_app"],
            }
            for event, items in services
            if event["visible_from"] <= cutoff and name in items
        ]
        if len({item["selected_app"] for item in observations}) > 1:
            observations.sort(key=lambda item: (item["visible_from"], item["call"]))
            conflicts.append({"service": name, "observations": observations})
    if conflicts:
        page["selector_conflicts"] = conflicts


def _names_verified(expr, filtered, names):
    if filtered and ".metadata.name==@" not in jq._compact(expr).partition("{")[0]:
        # The verified Service grammar admits only name test() here.
        # Check every returned name by literal comparison, including anchors.
        from triage import endpoint_scope

        try:
            pattern = json.loads(next(jq._LITERAL.finditer(expr))[0])
            endpoint_scope._alternatives(pattern, names)
        except (ValueError, StopIteration):
            return False
    return True


def projects_mapping(params, service):
    """Can this request return a complete mapping? Nothing has been observed yet."""
    try:
        if (
            not query_review._valid_query("jq", params)
            or params["namespace"] != "boutique"
            or params["kind"].lower() != "services"
            or params["label_selector"]
        ):
            return False
        expr = params["jq_expr"]
        shape, filtered = _projection(expr)
        required = {"name": ".metadata.name", "selector": ".spec.selector"}
        if not required.items() <= shape.fields.items() or "ports" not in shape.fields:
            return False
        columns = _columns(shape.fields)
        if columns is not None and set(columns) != _PORT_KEYS:
            return False
        allowed, _ = _allowed_names(params, filtered)
        return service in allowed and _names_verified(expr, filtered, {service})
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError, OverflowError):
        return False


def _comparisons(params, data):
    """Transient comparable facts for local deduplication. Never export raw port fields.

    Only let name predicates we can check and direct field projections
    suppress a lookup. In particular, do not run test() on archived input.
    """
    view = summarize(params, data)
    if not view or params["label_selector"]:
        return []
    shape, filtered = _projection(params["jq_expr"])
    rows = {row["name"]: row for row in jq._rows(shape, data)}
    if not _names_verified(params["jq_expr"], filtered, set(rows)):
        return []
    result = []
    for item in view["items"]:
        ports = rows[item["service"]].get("ports")
        facts = {"selector": item["selected_app"]}
        if isinstance(ports, list):
            facts["count"] = len(ports)
            if len(ports) == 1 and isinstance(port := ports[0], dict):
                for field in _PORT_KEYS:
                    value = port.get(field)
                    if (field in ("port", "targetPort") and type(value) is int and 1 <= value <= 65535) or (
                        field != "port" and isinstance(value, str) and value
                    ):
                        facts[field] = value
        result.append((item, facts))
    return result
