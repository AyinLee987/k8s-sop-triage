"""Assess visible field coverage independently of transport and root cause.

Use only the actual issued request and its immediate tool reply. Never
return resource names, raw fields, tool ids, or queries. No command execution.
"""

from __future__ import annotations

import re

from triage import (
    endpoint_scope,
    query_arguments,
    query_review,
    table_columns,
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


def _verified(request, reply, tool):
    _require(query_arguments._plain(request, reply) and query_arguments._unambiguous(request, reply))
    fn = request["function"]
    _require(query_review.TOOLS[fn["name"]] == tool and type(fn["arguments"]) is str)
    params = query_review._object(fn["arguments"])
    state, body = turn_replay.visible_body(params, reply, fn["name"])
    _require(state == "verified")
    data = query_review._object(body)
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
