"""Static output paths only. No evaluation or disclosure of expressions, aliases or predicates."""

from __future__ import annotations

import json
import re

from triage import endpoint_query, endpoint_scope, query_review
from triage.endpoint_query import _require as require

NAME_CONFLICT = (
    "这条请求中，jq 要求的 ReplicaSet 名称与 API 字段选择器不同，两个条件无法同时命中。"
    "请核对两个名称，不能据此断定对象或发布序号不存在。"
)

_TARGETS = {
    "replicasets": ("apps/v1", "annotations", "deployment.kubernetes.io/revision"),
    "endpointslices": ("discovery.k8s.io/v1", "labels", "kubernetes.io/service-name"),
}


def _projection(expr, kind):
    """Bind complete output fields in a final object. String occurrences alone never count."""
    _, field, key = _TARGETS[kind]
    if not isinstance(expr, str) or len(expr) > 4096 or "@" in expr or "~" in expr:
        return None

    def mark(m):
        return "~" if json.loads(m[0]) == key else "@"

    try:
        text = endpoint_query._LITERAL.sub(mark, expr)
        if not re.fullmatch(r"[a-zA-Z0-9_@~.,:{}()|\[\]?!=/ \t\r\n]+", text) or re.search(
            r"[\w.]\s+\w", text
        ):
            return None
        text = re.sub(r"\s+", "", text)
        if not text.startswith(".items[]|"):
            return None
        tail = text.removeprefix(".items[]|")
        selected = tail.startswith("select(")
        if selected:
            condition, sep, tail = tail.partition(")|")
            if not sep or not re.fullmatch(
                r"select\((?:\.metadata\.name\|test\(@\)|\.metadata\.name==@(?:or\.metadata\.name==@)*)",
                condition,
            ):
                return None
        fields = endpoint_query._fields(tail)
    except (ValueError, RecursionError):
        return None
    base = ".metadata." + field
    aliases = [name for name, path in fields.items() if path in (base, base + "[~]")]
    names = [name for name, path in fields.items() if path == ".metadata.name"]
    if len(aliases) != 1 or len(names) > 1:
        return None
    value = aliases[0]
    return value, fields[value] == base, names[0] if names else None, selected, fields


_STREAM = ".items[]|"
_SELECTION = re.compile(
    r"select\((?:\.metadata\.name\|test\(@\)|\.metadata\.name==@(?:or\.metadata\.name==@)*)\)\|"
)
_COMMON = {
    ".metadata." + k
    for k in ("name", "namespace", "creationTimestamp", "uid", "resourceVersion", "ownerReferences")
}
_REPLICA = {
    ".metadata.labels",
    ".spec.template",
    ".spec.template.spec",
    ".spec.replicas",
    ".status.replicas",
    ".status.readyReplicas",
    ".status.availableReplicas",
    ".spec.template.spec.containers[0].image",
}
_CONTAINERS = re.compile(r"\[\.spec\.template\.spec\.containers\[\]\??\|(\{.+\})\]")
_ENV = re.compile(r"\[\.env\[\]\??\|(?:select\(\.name(?:\|test\(@\)|==@)\)\|)?(\{.+\})\]")


def _container_list(path):
    # Names refer only to the local container or environment entry. No variables,
    # jq source functions, computed keys, fallback paths or access to the input root.
    if not (match := _CONTAINERS.fullmatch(path)):
        return False
    fields = endpoint_query._fields(match[1], shorthand=True)
    for value in fields.values():
        if re.fullmatch(r"\.[A-Za-z_][A-Za-z_0-9]*", value) or value == "(.image|split(@)|last)":
            continue
        if not (env := _ENV.fullmatch(value)):
            return False
        entries = endpoint_query._fields(env[1], shorthand=True)
        if not set(entries.values()) <= {".name", ".value", ".valueFrom"}:
            return False
    return True


def _outside(path, kind):
    return path in _COMMON or kind == "replicasets" and (path in _REPLICA or _container_list(path))


def _other_fields(expr, kind):
    text = endpoint_query._compact(expr)
    require(text.startswith(_STREAM))
    head, sep, tail = text[len(_STREAM) :].partition("{")
    require(sep and (not head or _SELECTION.fullmatch(head)))
    fields = endpoint_query._fields("{" + tail)
    for path in fields.values():
        require(_outside(path, kind))
    return fields, bool(head)


def _other(expr, kind):
    _, selected = _other_fields(expr, kind)
    return {"target": "not_projected", "selected": selected}


def revision_request(args):
    """At draft time require all siblings to be understood, even with a direct key."""
    try:
        require(args["kind"] == "replicasets")
        expanded = {"field_selector": None, "label_selector": None, **args}
        require(query_review._valid_query("jq", expanded))
        kind, expr = args["kind"], args["jq_expr"]
        if not (shape := _projection(expr, kind)):
            return _other(expr, kind)
        value, whole, _, selected, fields = shape
        # An arbitrary sibling could use empty, change the row count or read another root.
        endpoint_query._compact(expr)
        require(all(_outside(path, kind) for alias, path in fields.items() if alias != value))
        return {"target": "map" if whole else "key", "selected": selected}
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def single_name(params):
    """An optional singleton in a parsed Kubernetes request, never an object ID."""
    if params.get("label_selector") or not isinstance(params.get("field_selector"), str):
        return None
    match = re.fullmatch(r"metadata\.name==?([a-z0-9.-]+)", params.get("field_selector") or "")
    if not match:
        return None
    name = match[1]
    kind = params["kind"].lower()
    if kind == "services":
        return name if name[0].isalpha() and endpoint_scope._NAME.fullmatch(name) else None
    if kind in ("replicasets", "endpointslices"):
        try:
            return endpoint_scope._name(name)
        except ValueError:
            return None
    return None


def name_conflict(args):
    """The API cannot admit this literal jq equality. Never evaluate the jq expression."""
    try:
        if not isinstance(args, dict) or args.get("kind") != "replicasets":
            return False
        name = single_name(args)
        if not name or not endpoint_scope._NAME.fullmatch(args["namespace"]) or args["namespace"] == "null":
            return False
        shape = revision_request(args)
        if not shape or not shape["selected"]:
            return False
        expr = args["jq_expr"]
        head = endpoint_query._compact(expr).partition("{")[0]
        if head != ".items[]|select(.metadata.name==@)|":
            return False
        # The one literal before the object constructor is the selected name.
        # Ignore all aliases and any revision key occurring later in the expression.
        match = endpoint_query._LITERAL.search(expr)
        return name != endpoint_scope._name(json.loads(match[0]))
    except (KeyError, TypeError, ValueError, RecursionError):
        return False
