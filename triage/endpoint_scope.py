"""Veto EndpointSlice rows inconsistent with verified field paths and simple selectors.

Only use filters as constraints. Never fill missing labels or object names
from the query, or evaluate an archived expression or regular expression.
"""

from __future__ import annotations

import json
import re

from triage import endpoint_query as jq

_SERVICE = "kubernetes.io/service-name"
_NAME = re.compile(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?")


def _name(value):
    jq._require(
        isinstance(value, str) and len(value) <= 253 and all(_NAME.fullmatch(k) for k in value.split("."))
    )
    return value


def _fields(params, total):
    single, excluded = set(), set()
    if selector := params["field_selector"]:
        for term in selector.split(","):
            m = re.fullmatch(r"metadata\.(name|namespace)(==|!=|=)([a-z0-9.-]+)", term)
            jq._require(m)
            key, op, value = m.groups()
            _name(value)
            if key == "namespace":
                jq._require((value == params["namespace"]) == (op != "!="))
            elif op == "!=":
                excluded.add(value)
            else:
                single.add(value)
    # The API selector precedes jq. Even if select() keeps only one
    # object, a single name cannot admit two objects in one namespace.
    jq._require(not single or (len(single) == total == 1 and not single & excluded))
    return single, excluded


def _labels(selector, services):
    if not selector or selector == _SERVICE:
        return
    for term in selector.split(","):
        m = re.fullmatch(r"kubernetes\.io/service-name\s*(==|!=|=)\s*([A-Za-z0-9._-]+)", term.strip())
        jq._require(m)
        op, name = m.groups()
        jq._require(all((s == name) == (op != "!=") for s in services))


def _alternatives(pattern, services):
    """Check literal alternatives and optional edge anchors by string comparison."""
    matches = set()
    for branch in pattern.split("|"):
        m = re.fullmatch(r"(\^?)([a-zA-Z0-9_-]+)(\$?)", branch)
        jq._require(m)
        start, word, end = m.groups()
        for name in services:
            if start and end:
                ok = name == word
            elif start:
                ok = name.startswith(word)
            elif end:
                ok = name.endswith(word)
            else:
                ok = word in name
            if ok:
                matches.add(name)
    jq._require(matches == services)


def _predicates(expr, services):
    # _projection has already validated the grammar. Parse the masked
    # predicate only, so an alias or key in the constructor cannot qualify it.
    prefix = jq._compact(expr).partition("{")[0]
    _, sep, tail = prefix.partition("select(")
    if not sep:
        return None
    condition = tail.removesuffix(")|")
    values = iter(json.loads(m[0]) for m in jq._LITERAL.finditer(expr))
    if condition == ".metadata.labels[@]|test(@)":
        if next(values) == _SERVICE:
            _alternatives(next(values), services)
        return None
    labels, names = set(), set()
    for term in condition.split("or"):
        if term == ".metadata.name==@":
            names.add(_name(next(values)))
        else:
            jq._require(term == ".metadata.labels[@]==@")
            if next(values) != _SERVICE:
                # An unprojected label may satisfy this OR. Never reinterpret
                # its value as a restriction on the projected Service.
                return None
            labels.add(next(values))
    return labels, names


def verify(params, total, shape, rows, service):
    """Require each row to be possible, including slices without ready members."""
    services = set()
    for row in rows:
        jq._require(isinstance(row[service], str))
        services.add(row[service])
    _labels(params["label_selector"], services)
    single, excluded = _fields(params, total)
    predicate = _predicates(params["jq_expr"], services)
    keys = [key for key, path in shape.fields.items() if path == ".metadata.name"]
    if keys:
        seen = set()
        for row in rows:
            name = _name(row[keys[0]])
            jq._require(all(row[k] == name for k in keys))
            jq._require(name not in seen and name not in excluded and (not single or name in single))
            seen.add(name)
            if predicate:
                labels, names = predicate
                jq._require(row[service] in labels or name in names)
    elif predicate:
        # A name-only disjunct can explain at most one slice of that name.
        labels, names = predicate
        possible = (names - excluded) & single if single else names - excluded
        jq._require(sum(row[service] not in labels for row in rows) <= len(possible))
