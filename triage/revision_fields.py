"""Closed field vocabulary for before/after comparisons. No content or expressions leave this module."""

from __future__ import annotations

import re

from triage import decision_columns, revision_projection, table_columns

_NAME = ".metadata.name"
_COMMON = {_NAME: ("object_name", "single")}
_REPLICA = {
    **_COMMON,
    ".spec.replicas": ("replicas", "single"),
    ".status.readyReplicas": ("ready_replicas", "single"),
    ".metadata.creationTimestamp": ("created", "single"),
    revision_projection._REV: ("revision", "single"),
    revision_projection.ESCAPED_REV: ("revision", "single"),
    revision_projection._FIRST: ("image", "first"),
    revision_projection._ALL: ("image", "all"),
}
_SERVICE = {
    **_COMMON,
    ".spec.selector.app": ("selector_app", "single"),
    ".metadata.labels.app": ("object_label_app", "single"),
    ".spec.type": ("service_type", "single"),
    ".spec.clusterIP": ("cluster_ip", "single"),
    ".metadata.namespace": ("object_namespace", "single"),
    table_columns._PORTS: ("service_port", "unspecified"),
    table_columns._APP: ("selector_app", "single"),
}
for suffix, field in (("port", "service_port"), ("targetPort", "target_port")):
    for index, count in (("", "first"), ("0", "first"), ("*", "all")):
        _SERVICE[f".spec.ports[{index}].{suffix}"] = (field, count)

_TABLES = {
    "replicasets": _REPLICA,
    "services": _SERVICE,
    "pods": {**_COMMON, ".status.phase": ("phase", "single")},
}
_JQ = {value: _REPLICA[k] for k, value in revision_projection._FIELDS.items()}
_SIMPLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FIELDS = re.compile(r"\.items\[\][ \t\r\n]*\|[ \t\r\n]*\{([^{}]+)\}")


def projection(kind, params):
    """Recognize field identities, not equivalent formatting, row selection or evidence."""
    if kind == "table":
        body = params["columns"]
        vocabulary = _TABLES.get(params["kind"])
        if not vocabulary or decision_columns._projection(body, kind=params["kind"]) is None:
            return None
    else:
        expr = params["jq_expr"]
        if params["kind"] != "replicasets" or len(expr) > 4096:
            return None
        match = _FIELDS.fullmatch(expr.strip(" \t\r\n"))
        if not match:
            return None
        body, vocabulary = match[1], _JQ
    aliases, result = set(), {}
    for part in body.split(","):
        alias, sep, expr = part.partition(":")
        if kind == "jq":
            alias, expr = alias.strip(" \t\r\n"), expr.strip(" \t\r\n")
            if not _SIMPLE.fullmatch(alias):
                return None
        if not sep or alias in aliases or expr not in vocabulary:
            return None
        aliases.add(alias)
        field, count = vocabulary[expr]
        if field in result:
            return None
        result[field] = count
    return result
