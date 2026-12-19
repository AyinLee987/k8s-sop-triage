"""Read direct second-container fields from an already bound jq receipt. Never run jq."""

from __future__ import annotations

import re
from collections import Counter

from triage import (
    container_projection,
    endpoint_scope,
    holmes_io,
    query_review,
    tool_evidence,
)

_BASE = ".spec.template.spec.containers"
_PATHS = {
    ".metadata.name": "deployment",
    ".metadata.namespace": "namespace",
    _BASE + "[1].name": "second",
    _BASE + "[1].image": "image",
    _BASE + "[0].image": "first",
    ".spec.replicas": "desired",
    ".status.readyReplicas": "ready",
    "(.status.readyReplicas // 0)": "ready_default",
}
_SPACE = " \t\r\n"
_STREAM = re.compile(r"\.items\[\][ \t\r\n]*\|[ \t\r\n]*\{([^{}]+)\}")
_ALIAS = re.compile(r"[a-zA-Z_][a-zA-Z_0-9]*")


def _require(ok):
    if not ok:
        raise ValueError("unsupported Deployment fields")


def _projection(expr):
    # Whitelist exact value paths. Splitting is safe only for this flat grammar.
    _require(len(expr) <= 4096)
    match = _STREAM.fullmatch(expr.strip(_SPACE))
    _require(match)
    fields = {}
    for part in match[1].split(","):
        key, sep, path = part.partition(":")
        key = key.strip(_SPACE)
        _require(sep and _ALIAS.fullmatch(key) and key not in fields)
        field = _PATHS[path.strip(_SPACE)]
        if key in ("name", "namespace", "uid", "resourceVersion"):
            _require(path.strip(_SPACE) == ".metadata." + key)
        _require(field not in fields.values())
        fields[key] = field
    _require({"deployment", "second", "image"} <= set(fields.values()))
    _require(not {"ready", "ready_default"} <= set(fields.values()))
    return fields


def _state(values, namespace):
    _require(values.get("namespace", namespace) == namespace)
    for key in ("desired", "ready", "ready_default"):
        value = values.get(key, 0)
        if value is None and key != "ready_default":
            continue
        _require(holmes_io.valid_counter(value) and value < 2**31)
    if "first" in values:
        _require(container_projection._literal(values["first"]))
    name, image = values["second"], values["image"]
    if name is None:
        _require(image is None)
        # jq returns null for an out-of-bounds index and for absent keys.
        return "second_unknown"
    _require(isinstance(name, str) and endpoint_scope._NAME.fullmatch(name))
    if image is None:
        return "second_missing_image"
    _require(container_projection._literal(image))
    return "second_visible"


def _summary(sent, data):
    # visible_jq has already verified the original wire echo. Classification
    # additionally requires both selector keys in scope with matching values.
    params = {"label_selector": None, "field_selector": None, **sent}
    _require(query_review._classify("jq", params, data) in ("empty", "nonempty"))
    _require(tool_evidence.parameters_match("kubernetes_jq_query", params, sent))
    ns = params["namespace"]
    _require(isinstance(ns, str) and endpoint_scope._NAME.fullmatch(ns) and ns != "null")
    _require(params["kind"] == data["scope"]["resource"] == "deployments")
    _require(data["scope"]["api_version"] == "apps/v1" and data["stderr"] is None)
    _require(data["matches_found"] == data["total_items_processed"])
    fields = _projection(params["jq_expr"])
    selected, excluded = endpoint_scope._fields(params, data["matches_found"])
    _require(endpoint_scope._label_constraints(params["label_selector"], require_known=True) is not None)
    counts, seen = Counter(), set()
    for row in data["results"]:
        _require(isinstance(row, dict) and row.keys() == fields.keys())
        values = {field: row[alias] for alias, field in fields.items()}
        name = endpoint_scope._name(values["deployment"])
        _require(name not in seen and name not in excluded and (not selected or name in selected))
        seen.add(name)
        counts[_state(values, ns)] += 1
    return {
        "projection": "second_fields",
        "objects": len(seen),
        "second_visible": counts["second_visible"],
        "second_missing_image": counts["second_missing_image"],
        "second_unknown": counts["second_unknown"],
    }


def summarize(sent, data):
    """Count the fields on this receipt only. No object, version or array-length inference."""
    try:
        return _summary(sent, data)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        return None
