"""Distinguish an unsupported projection from known fields outside the original top-level map."""

from __future__ import annotations

import re

from scripts import drift_metadata_followup
from triage import endpoint_query, query_review
from triage.redecision import require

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


def _other(expr, kind):
    text = endpoint_query._compact(expr)
    require(text.startswith(_STREAM))
    head, sep, tail = text[len(_STREAM) :].partition("{")
    require(sep and (not head or _SELECTION.fullmatch(head)))
    fields = endpoint_query._fields("{" + tail)
    for path in fields.values():
        if path in _COMMON:
            continue
        require(kind == "replicasets" and (path in _REPLICA or _container_list(path)))
    return {"target": "not_projected", "selected": bool(head)}


def projection(args):
    """What the request projects. Never infer the returned values or the author's intention."""
    try:
        kind = args["kind"]
        require(kind in drift_metadata_followup._TARGETS)
        expanded = {"field_selector": None, "label_selector": None, **args}
        require(query_review._valid_query("jq", expanded))
        expr = args["jq_expr"]
        if shape := drift_metadata_followup._projection(expr, kind):
            _, whole, _, selected, _ = shape
            return {"target": "map" if whole else "key", "selected": selected}
        return _other(expr, kind)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return {"target": "unknown"}
