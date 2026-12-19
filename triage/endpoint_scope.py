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
        return None
    fixed = None
    for term in selector.split(","):
        m = re.fullmatch(r"kubernetes\.io/service-name\s*(==|!=|=)\s*([A-Za-z0-9._-]+)", term.strip())
        jq._require(m)
        op, name = m.groups()
        jq._require(all((s == name) == (op != "!=") for s in services))
        if op != "!=":
            fixed = name
    return fixed


def _branches(pattern):
    """Decode just literal alternatives and optional edge anchors. Never run the pattern."""
    terms = []
    for branch in pattern.split("|"):
        m = re.fullmatch(r"(\^?)((?:[a-zA-Z0-9_-]|\[\.\]|\\\.)+)(\$?)", branch)
        jq._require(m)
        # [.] and \. are literal periods. A bare period is a wildcard.
        terms.append((m[1], m[2].replace("[.]", ".").replace(r"\.", "."), m[3]))
    return terms


def _matches(terms, name):
    for start, word, end in terms:
        if start and end:
            ok = name == word
        elif start:
            ok = name.startswith(word)
        elif end:
            ok = name.endswith(word)
        else:
            ok = word in name
        if ok:
            return True
    return False


def _alternatives(pattern, services):
    terms = _branches(pattern)
    jq._require(all(_matches(terms, name) for name in services))


def _test_filter(pattern, rules, total, count):
    """A known label value makes the predicate constant across the API page."""
    key, expression = pattern
    terms = _branches(expression)
    path = ("label", key)
    fixed, excluded, _, domains = rules
    if path in domains:
        outcomes = {_matches(terms, v) for v in domains[path]}
        if len(outcomes) == 1:
            jq._require(count == (total if True in outcomes else 0))
    elif path in fixed:
        value = fixed[path]
        # An explicitly absent label cannot be a verified string input to test().
        jq._require(isinstance(value, str))
        jq._require(count == (total if _matches(terms, value) else 0))
    elif count:
        # An exclusion rules out an exact alternative only. A prefix or
        # substring could match another value not listed in the exclusions.
        jq._require(any(not start or not end or (path, word) not in excluded for start, word, end in terms))
    return terms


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
    required = _labels(params["label_selector"], services)
    single, excluded = _fields(params, total)
    if shape.port_service:
        # The only supported conditional suffix changes the output columns,
        # never the selection. The membership parser rejects inline filters.
        jq._require(params["field_selector"] is None and params["label_selector"] is None)
        jq._require(len(rows) == total and shape.service_key == service)
        predicate = None
    else:
        predicate = _predicates(params["jq_expr"], services)
    if predicate and required in predicate[0]:
        # The API already requires this label. No input can be filtered
        # out by an OR containing the same equality, even in a wrapped list.
        jq._require(len(rows) == total)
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


def _metadata_paths(expr, shape):
    # _projection has validated the closed grammar. Walk literals in source
    # order. A predicate literal, a label key and a formatted port are distinct.
    prefix = jq._compact(expr).partition("{")[0]
    literals = iter(json.loads(m[0]) for m in jq._LITERAL.finditer(expr) if m[0] != r'"\(.port)"')
    predicate = prefix.partition("select(")[2].removesuffix(")|")
    choices, pattern = [], None
    if predicate == ".metadata.labels[@]|test(@)":
        pattern = (next(literals), next(literals))
    elif predicate:
        for term in predicate.split("or"):
            field = ("name",) if term == ".metadata.name==@" else ("label", next(literals))
            choices.append((field, next(literals)))
    paths = {}
    for output, path in shape.fields.items():
        if path == ".metadata.labels[@]":
            paths[output] = ("label", next(literals))
        elif path in (".metadata.name", ".metadata.namespace", ".metadata.labels"):
            paths[output] = (path.rsplit(".", 1)[1],)
    jq._require(next(literals, None) is None)
    return paths, choices, pattern


def _metadata(row, paths):
    values = {}
    for key, path in paths.items():
        value = row[key]
        if path == ("labels",):
            jq._require(value is None or isinstance(value, dict))
        else:
            jq._require(isinstance(value, str) or (value is None and path[0] == "label"))
        jq._require(values.setdefault(path, value) == value)
    if ("labels",) in values:
        labels = values[("labels",)] or {}
        for key, value in labels.items():
            jq._require(isinstance(value, str))
            jq._require(values.setdefault(("label", key), value) == value)
        for path, actual in values.items():
            if path[0] == "label":
                jq._require(labels.get(path[1]) == actual)
    return values


def _possible(values, path, wanted):
    # An unprojected disjunct may explain this row. Never give it a value.
    if path in values:
        return values[path] == wanted
    return path[0] != "label" or ("labels",) not in values


def _set_term(term):
    # Closed subset only. Set members are literal, nonempty label values.
    # Reject empty members instead of guessing whether they mean absence.
    match = re.fullmatch(r"([A-Za-z0-9./_-]+)\s+(in|notin)\s*\(([^()]*)\)", term)
    if not match:
        return None
    values = {v.strip() for v in match[3].split(",")}
    if not all(re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,61}[A-Za-z0-9])?", v) for v in values):
        return None
    return ("label", match[1]), match[2], values


def _label_constraints(selector, *, require_known=False):
    fixed, excluded, present, domains = {}, set(), set(), {}
    # Split only at top-level commas. A value inside a set expression is
    # never the name of an independently required label. Skip unsupported
    # expressions without attempting to evaluate their predicates.
    depth = start = 0
    for pos, char in enumerate((selector or "") + ","):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            jq._require(depth >= 0)
        elif char == "," and not depth:
            term = selector[start:pos].strip() if selector else ""
            start = pos + 1
            m = re.fullmatch(r"(!?)([A-Za-z0-9./_-]+)(?:\s*(==|!=|=)\s*([A-Za-z0-9._-]*))?", term)
            if not m:
                if parsed := _set_term(term):
                    path, op, values = parsed
                    if op == "notin":
                        excluded.update((path, v) for v in values)
                    else:
                        if path in domains:
                            domains[path].intersection_update(values)
                        else:
                            domains[path] = values
                    continue
                if require_known and selector:
                    return None
                continue
            path = ("label", m[2])
            if m[3]:
                jq._require(not m[1])
                if m[3] == "!=":
                    excluded.add((path, m[4]))
                else:
                    jq._require(fixed.setdefault(path, m[4]) == m[4])
            elif m[1]:
                jq._require(fixed.setdefault(path, None) is None)
            else:
                present.add(path)
    jq._require(not depth)
    # An empty value is present. A missing key satisfies != but cannot
    # satisfy an equality, including equality to the empty string.
    jq._require(not any(item in excluded for item in fixed.items()))
    jq._require(not any(path in present and value is None for path, value in fixed.items()))
    for path, values in domains.items():
        values.difference_update({v for v in values if (path, v) in excluded})
        if path in fixed:
            values.intersection_update({fixed[path]})
        jq._require(values)
        if len(values) == 1:
            fixed[path] = next(iter(values))
    return fixed, excluded, present, domains


def _check_labels(values, rules):
    fixed, excluded, present, domains = rules
    complete = ("labels",) in values
    for path, allowed in domains.items():
        if complete or path in values:
            jq._require(values.get(path) in allowed)
    for path, expected in fixed.items():
        if complete or path in values:
            jq._require(values.get(path) == expected)
    for path, unwanted in excluded:
        jq._require(values.get(path) != unwanted)
    for path in present:
        if complete or path in values:
            jq._require(values.get(path) is not None)


def _selection(choices, rules, single, total, count):
    """Constrain an OR by the API filter, without populating a projected field."""
    fixed, excluded, _, domains = rules
    labels = set()
    for path, wanted in choices:
        if path == ("name",):
            implied = wanted in single
        else:
            if path in domains and wanted not in domains[path]:
                continue
            if (path, wanted) in excluded or (path in fixed and fixed[path] != wanted):
                continue
            labels.add((path, wanted))
            implied = path in fixed
        if implied:
            # All objects admitted by the API satisfy this disjunct.
            jq._require(count == total)
    for path, allowed in domains.items():
        if all((path, v) in labels for v in allowed):
            jq._require(count == total)
    return labels


def _possible_names(choices, single, excluded):
    # A stored EndpointSlice must have a DNS subdomain name. Keep other
    # disjuncts viable, including equality with an empty *label* value.
    # The API checks 253 bytes overall, not 63 for each component here.
    return {
        value
        for path, value in choices
        if path == ("name",)
        and value not in excluded
        and (not single or value in single)
        and len(value) <= 253
        and all(re.fullmatch(r"[a-z0-9](?:[-a-z0-9]*[a-z0-9])?", part) for part in value.split("."))
    }


def pending_issue(params, shape, *, require_known=False):
    """Could *one* slice survive both filters? Never infer that any slice exists."""
    try:
        _, choices, pattern = _metadata_paths(params["jq_expr"], shape)
        if pattern:
            _branches(pattern[1])
        single, excluded = _fields({"field_selector": None, **params}, 1)
    except ValueError:
        return "selector_unverified"
    try:
        rules = _label_constraints(params.get("label_selector"), require_known=require_known)
        if rules is None:
            return "selector_unverified"
        # A single matching object is a necessary condition for an address
        # property error. No count, label or identity enters the evidence.
        if pattern:
            _test_filter(pattern, rules, 1, 1)
        if (
            choices
            and not _selection(choices, rules, single, 1, 1)
            and not _possible_names(choices, single, excluded)
        ):
            return "selector_conflict"
    except ValueError:
        return "selector_conflict"
    return None


def projected(expr, data, shape, rows):
    """Veto contradictions only. This never supplies an unprojected name or service."""
    paths, choices, pattern = _metadata_paths(expr, shape)
    scope = data["scope"]
    fixed = scope["namespace"]
    has_name = ("name",) in paths.values()
    # A projection may omit the identity entirely. The API filter and
    # the number of distinct names allowed by select() still constrain it.
    single, excluded = _fields(scope, data["total_items_processed"]) if fixed or has_name else (set(), set())
    rules = _label_constraints(scope["label_selector"])
    total = data["total_items_processed"]
    viable = _selection(choices, rules, single, total, len(rows))
    terms = _test_filter(pattern, rules, total, len(rows)) if pattern else None
    names = _possible_names(choices, single, excluded)
    needed = {}
    seen = set()
    for row in rows:
        values = _metadata(row, paths)
        if ("namespace",) in values and scope["namespace"]:
            jq._require(values[("namespace",)] == scope["namespace"])
        if ("name",) in values:
            name = values[("name",)]
            jq._require(name and name not in excluded and (not single or name in single))
            namespace = values.get(("namespace",)) or scope["namespace"]
            if namespace:
                # This projection emits exactly one row per selected slice.
                # The name is unique only inside its observed namespace.
                identity = (namespace, name)
                jq._require(identity not in seen)
                seen.add(identity)
        if choices and not any(_possible(values, path, wanted) for path, wanted in viable):
            # Only a name can explain this row. Unknown label disjuncts
            # consume no name, and a name can recur in another namespace.
            if has_name:
                jq._require(values[("name",)] in names)
            else:
                jq._require(names)
                if namespace := values.get(("namespace",)) or fixed:
                    needed[namespace] = needed.get(namespace, 0) + 1
                    jq._require(needed[namespace] <= len(names))
        if pattern and (("label", pattern[0]) in values or ("labels",) in values):
            value = values.get(("label", pattern[0]))
            jq._require(isinstance(value, str) and _matches(terms, value))
        _check_labels(values, rules)
