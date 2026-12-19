"""Validate visible ReplicaSet revisions or EndpointSlice labels. No archive or jq evaluation."""

from __future__ import annotations

import json

from triage import (
    decision_columns,
    decision_metadata,
    endpoint_query,
    endpoint_scope,
    metadata_projection,
    query_preflight,
    query_review,
    turn_replay,
)
from triage.endpoint_query import _require as require
from triage.metadata_projection import _TARGETS, _projection


def _selection(expr, names):
    """After _projection has checked the grammar, compare names without running jq or a supplied regex."""
    head = endpoint_query._compact(expr).partition("{")[0]
    literals = [json.loads(m[0]) for m in endpoint_query._LITERAL.finditer(expr)]
    terms = literals[: head.count("@")]
    if head == ".items[]|select(.metadata.name|test(@))|":
        branches = endpoint_scope._branches(terms[0])
        require(all(endpoint_scope._matches(branches, name) for name in names))
        # With both anchors every branch admits at most one name, even
        # when the output row omits it. Repeated alternatives are one name.
        if all(start and end for start, _, end in branches):
            return "pattern", {endpoint_scope._name(word) for _, word, _ in branches}
        return "pattern", None
    require(terms and head == ".items[]|select(" + "or".join([".metadata.name==@"] * len(terms)) + ")|")
    targets = {endpoint_scope._name(term) for term in terms}
    require(names <= targets)
    return "names", targets


def _label_paths(expr, fields):
    """Map direct projections back to labels. The last object follows all selection literals."""
    literals = list(endpoint_query._LITERAL.finditer(expr))
    # The checked grammar replaces each literal with one @ or ~. Walk
    # backwards so predicates and arbitrary sibling strings cannot shift
    # a key. Aliases contain neither quotes nor placeholders.
    end = len(literals)
    paths = {}
    for alias, path in reversed(fields.items()):
        end -= path.count("@") + path.count("~")
        require(end >= 0)
        if path == ".metadata.labels":
            paths[alias] = ("labels",)
        elif path in (".metadata.labels[@]", ".metadata.labels[~]"):
            paths[alias] = ("label", json.loads(literals[end][0]))
        elif path.startswith(".metadata.labels."):
            key = path.removeprefix(".metadata.labels.")
            if endpoint_query._KEY.fullmatch(key):
                paths[alias] = ("label", key)
    return paths


def _rows(args, reply, tool, version, fields, name, selected):
    state, body = turn_replay.visible_body(args, reply, tool)
    data = query_review._object(body) if state == "verified" else None
    # The request must match its own echo before considering a null selector in scope.
    params = query_review.service_scope_params(args, data)
    if query_review._classify("jq", params, data) != "nonempty" or data["scope"]["api_version"] != version:
        return None
    rows = data["results"]
    # Even an anonymous projection cannot evade a namespace/name constraint.
    # Validate both the number of objects admitted by Kubernetes and the
    # smaller set that can survive a static jq name selection.
    required, excluded = set(), set()
    try:
        if params.get("namespace") and params.get("field_selector"):
            required, excluded = endpoint_scope._fields(params, data["total_items_processed"])
        if selected and not name:
            _, targets = _selection(args["jq_expr"], required)
            if targets is not None and len(rows) > len(targets - excluded):
                return None
    except (ValueError, RecursionError):
        return None
    if not selected and len(rows) != data["total_items_processed"]:
        return None
    if not all(type(row) is dict and row.keys() == fields.keys() for row in rows):
        return None
    try:
        rules = endpoint_scope._label_constraints(params.get("label_selector"))
        paths = _label_paths(args["jq_expr"], fields)
        for row in rows:
            endpoint_scope._check_labels(endpoint_scope._metadata(row, paths), rules)
    except (ValueError, RecursionError):
        return None
    # Scope in the envelope cannot override an explicit contradictory row.
    # Check every direct projection, including aliases and anonymous results.
    namespaces = [key for key, path in fields.items() if path == ".metadata.namespace"]
    if namespaces:
        namespace = params["namespace"]
        if not isinstance(namespace, str) or not endpoint_scope._NAME.fullmatch(namespace):
            return None
        if any(row[key] != namespace for row in rows for key in namespaces):
            return None
    if name:
        try:
            names = {endpoint_scope._name(row[name]) for row in rows}
            if len(names) != len(rows):
                return None
            if names & excluded or (required and names != required):
                return None
            if selected:
                _selection(args["jq_expr"], names)
        except (ValueError, RecursionError):
            return None
    return rows


def other_revision_rows(args, reply, tool):
    """Check the visible shape of a narrow non-revision request, never infer the author's goal."""
    if args["kind"] != "replicasets":
        return False
    try:
        fields, selected = metadata_projection._other_fields(args["jq_expr"], args["kind"])
        names = [k for k, path in fields.items() if path == ".metadata.name"]
        name = names[0] if names else None
        rows = _rows(args, reply, tool, _TARGETS["replicasets"][0], fields, name, selected)
        return bool(rows) and all(row[k] == row[name] for row in rows for k in names[1:])
    except (TypeError, ValueError, KeyError, RecursionError):
        return False


def values(args, reply, tool, status):
    """Count visible strings, not the correctness of a service association or the provenance of an object."""
    kind = args["kind"]
    version, _, key = _TARGETS[kind]
    if status != "nonempty" or not (shape := _projection(args["jq_expr"], kind)):
        return None
    alias, whole, name, selected, fields = shape
    rows = _rows(args, reply, tool, version, fields, name, selected)
    if not rows:
        return None
    values = []
    for row in rows:
        val = row[alias]
        if whole:
            if val is not None and (
                not isinstance(val, dict) or not all(type(v) is str for v in val.values())
            ):
                return None
            val = (val or {}).get(key)
        if val is not None and not isinstance(val, str):
            return None
        values.append(val)
    return {
        "mode": "map" if whole else "key",
        "named": name is not None,
        "selected": selected,
        "rows": len(values),
        "nonblank": sum(bool(v and v.strip()) for v in values),
    }


def issue(pos, req):
    args = decision_columns.table_args(req)
    if not args or (kind := args["kind"]) not in _TARGETS:
        return None
    if query_preflight.risk(req, pos["issued"], pos["turn"]) == "service_label":
        return "quoted_key"
    if not list(decision_metadata.checks(pos["turn"], [(pos["issued"], req)])):
        return None
    _, field, key = _TARGETS[kind]
    if any(part.partition(":")[2] == ".metadata." + field + "." + key for part in args["columns"].split(",")):
        return "metadata_path"
    return None


def projection(args):
    """What the request projects. Never infer the returned values or the author's intention."""
    try:
        kind = args["kind"]
        require(kind in metadata_projection._TARGETS)
        expanded = {"field_selector": None, "label_selector": None, **args}
        require(query_review._valid_query("jq", expanded))
        expr = args["jq_expr"]
        if shape := metadata_projection._projection(expr, kind):
            _, whole, _, selected, _ = shape
            return {"target": "map" if whole else "key", "selected": selected}
        return metadata_projection._other(expr, kind)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return {"target": "unknown"}
