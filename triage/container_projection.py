"""Recognize a small family of ordered Deployment projections without evaluating jq."""

from __future__ import annotations

import re
from collections import Counter

from triage import endpoint_scope, query_review

ORDERED = (
    ".items[] | {deployment:.metadata.name,namespace:.metadata.namespace,"
    "uid:.metadata.uid,resourceVersion:.metadata.resourceVersion,"
    'containers:(.spec.template.spec.containers | if type == "array" then map({name,image}) else null end)}'
)
_WORD = r"[A-Za-z_][A-Za-z_0-9]*"
_TOKEN = re.compile(rf"[ \t\r\n]*((?:\.{_WORD})+|{_WORD}|\[\]\??|[][{{}}:|,])")
_FIELDS = ("no_second", "second_missing_image", "second_visible", "unknown_array")


def _require(ok):
    if not ok:
        raise ValueError("unsupported container projection")


def _tokens(text):
    # Contiguous tokens only. No comments, strings, variable expansion or hidden operators.
    pos = 0
    for _ in range(512):
        if pos == len(text):
            return
        match = _TOKEN.match(text, pos)
        _require(match)
        pos = match.end()
        yield match[1]
    _require(pos == len(text))


def _object(tokens, depth):
    """Only direct paths and nested array projections. No sorting, filtering, merging or fallback."""
    _require(depth <= 2 and next(tokens) == "{")
    fields = {}
    while True:
        key = next(tokens)
        _require(key not in fields and re.fullmatch(_WORD, key))
        sep = next(tokens)
        if sep != ":":
            value = "." + key
        else:
            value = next(tokens)
            if value == "[":
                path, each = next(tokens), next(tokens)
                _require(path.startswith(".") and each in ("[]", "[]?") and next(tokens) == "|")
                value = (path + each, _object(tokens, depth + 1))
                _require(next(tokens) == "]")
            else:
                _require(value.startswith("."))
            sep = next(tokens)
        fields[key] = value
        if sep == "}":
            return fields
        _require(sep == ",")


def named_fields(text):
    """Direct projections over every listed object that preserve metadata.name."""
    _require(isinstance(text, str) and len(text) <= 8192)
    tokens = _tokens(text.strip(" \t\r\n"))
    _require([next(tokens) for _ in range(3)] == [".items", "[]", "|"])
    fields = _object(tokens, 0)
    _require(next(tokens, None) is None and fields.get("name") == ".metadata.name")
    return fields


def _shape(text):
    _require(isinstance(text, str) and len(text) <= 8192)
    text = text.strip(" \t\r\n")
    if text == ORDERED:
        return (
            "deployment",
            {"deployment", "namespace", "uid", "resourceVersion", "containers"},
            {"name", "image"},
            {key: (key,) for key in ("namespace", "uid", "resourceVersion")},
        )
    fields = named_fields(text)
    # The stream in the brackets must enumerate ordinary containers exactly once, in order.
    containers = fields.get("containers")
    _require(isinstance(containers, tuple) and containers[0] == ".spec.template.spec.containers[]")
    inner = containers[1]
    _require(inner.get("name") == ".name" and inner.get("image") == ".image")
    for key in ("uid", "namespace", "resourceVersion"):
        _require(key not in fields or fields[key] == ".metadata." + key)
    # Match the input paths, regardless of the output aliases. Only known
    # direct projections can contradict a request. Never infer unshown labels.
    paths = {}
    for key, expr in fields.items():
        if not isinstance(expr, str):
            continue
        if expr in (
            ".metadata.name",
            ".metadata.namespace",
            ".metadata.uid",
            ".metadata.resourceVersion",
            ".metadata.labels",
        ):
            paths[key] = (expr.rsplit(".", 1)[1],)
        elif expr.startswith(".metadata.labels."):
            label = expr.removeprefix(".metadata.labels.")
            _require("." not in label)
            paths[key] = ("label", label)
        elif expr == ".metadata":
            # The enclosing metadata object could carry additional scope facts.
            _require(False)
    return "name", set(fields), set(inner), paths


def _literal(value):
    return isinstance(value, str) and value and not any(c.isspace() or ord(c) < 32 for c in value)


def _state(entries, keys, *, guarded):
    if entries is None:
        _require(guarded)
        return "unknown_array"
    _require(isinstance(entries, list))
    names = set()
    for item in entries:
        _require(isinstance(item, dict) and item.keys() == keys)
        name, image = item["name"], item["image"]
        _require(_literal(name) and name not in names and (image is None or _literal(image)))
        names.add(name)
    if len(entries) < 2:
        return "no_second"
    return "second_missing_image" if entries[1]["image"] is None else "second_visible"


def _summary(params, data):
    _require(query_review._classify("jq", params, data) in ("empty", "nonempty"))
    _require(params["kind"] == "deployments" and params["namespace"] == "boutique")
    scope = data["scope"]
    _require(scope["api_version"] == "apps/v1" and scope["resource"] == "deployments")
    _require(data["stderr"] is None and data["matches_found"] == data["total_items_processed"])
    identity, keys, container_keys, paths = _shape(params["jq_expr"])
    rules = endpoint_scope._label_constraints(params["label_selector"], require_known=True)
    _require(rules is not None)
    projected = set(paths.values())
    field = params["field_selector"]
    if field:
        selected = re.fullmatch(r"metadata\.name(==|!=|=)([a-z0-9.-]+)", field)
        _require(selected)
    names, uids, counts = set(), set(), Counter()
    for row in data["results"]:
        _require(isinstance(row, dict) and row.keys() == keys)
        name = row[identity]
        _require(_literal(name) and name not in names)
        if field:
            _require((name == selected[2]) == (selected[1] != "!="))
        names.add(name)
        values = endpoint_scope._metadata(row, paths)
        endpoint_scope._check_labels(values, rules)
        if ("namespace",) in projected:
            _require(values[("namespace",)] == scope["namespace"])
        if ("uid",) in projected:
            uid = values[("uid",)]
            _require(_literal(uid) and uid not in uids)
            uids.add(uid)
        if ("resourceVersion",) in projected:
            _require(_literal(values[("resourceVersion",)]))
        counts[_state(row["containers"], container_keys, guarded=identity == "deployment")] += 1
    return {
        "objects": len(names),
        "with_versions": {("uid",), ("resourceVersion",)} <= projected,
        **{k: counts[k] for k in _FIELDS},
    }


def summarize(params, data):
    """Return only counts. Identity fields and unrelated projected values remain private."""
    try:
        return _summary(params, data)
    except (
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        StopIteration,
        IndexError,
        RecursionError,
        OverflowError,
    ):
        return None
