"""R327. Check the fixed ReplicaSet projections against blinded R324 replies."""

import re

from scripts import quota_signal_input as source

need, h = source.require, source.h
QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')
REPLICAS = re.compile(r"\.(spec|status)(\.replicas)?")
FILTER = re.compile(r"\.(?:spec|status)\.replicas\b")
FORMATTED = re.compile(r"^\S+ created=\S+ repl=(\d+) L\[")


def flatten(items):
    for item in items:
        if type(item) is list:
            yield from flatten(item)
        else:
            yield item


def fields(body):
    """Split only the outer jq object's named fields. Quotes are opaque."""
    closing = {"{": "}", "[": "]", "(": ")"}
    stack = []
    columns = {}
    start = 0
    for i, ch in enumerate(body + ","):
        if ch in closing:
            stack.append(closing[ch])
        elif ch in closing.values():
            need(stack and stack.pop() == ch)
        elif ch == "," and not stack:
            name, _, value = body[start:i].partition(":")
            name, value = name.strip(), value.strip()
            need(re.fullmatch(r"\w+", name) and name not in columns and value)
            columns[name] = value
            start = i + 1
    need(not stack and columns)
    return columns


def projection(jq):
    """Recognize the archived object, sorted array and formatted string forms only."""
    first, last = jq.find("{"), jq.rfind("}")
    need(0 < first < last)
    head = QUOTED.sub('""', jq[:first]).strip()
    tail = jq[last + 1 :].strip()
    need(head.endswith("|") and head.startswith((".items", "[.items")))
    filtered = bool(FILTER.search(head))
    if filtered:
        need(re.search(r"select\(\s*\.(?:spec|status)\.replicas\b", head))
    simple = not tail or tail == "] | sort_by(.created)"
    if not simple:
        need(tail.startswith('| "') and r" repl=\(.replicas) L[" in tail)
    columns = fields(QUOTED.sub('""', jq[first + 1 : last]))
    paths = {}
    for key, value in columns.items():
        match = REPLICAS.fullmatch(value)
        if match:
            paths[key] = (match[1], match[2] is None)
        else:
            # A nested template spec and readyReplicas do not give replica totals.
            need(not FILTER.search(value))
    if not simple:
        need(paths == {"replicas": ("spec", False)})
    return columns, paths, simple, filtered and not paths


def counts(row, keys, paths, jq):
    need(type(row) is dict and row.keys() == keys)
    values = {}
    for key, (basis, nested) in paths.items():
        value = row[key]
        if nested and value is not None:
            need(type(value) is dict)
            value = value.get("replicas")
        if value is not None:
            need(type(value) is int and value >= 0)
            need(basis not in values or values[basis] == value)
            values[basis] = value
    match = source.RS.fullmatch(row.get("name") or row.get("rs") or "")
    if match and match[1] in source.SERVICES:
        parsed = source.fields(row, jq)
        if parsed["copies"] is not None:
            need(values.get(parsed["basis"]) == parsed["copies"])
            return 1, 0
    return (1, 1) if values else (0, 0)


def project(pos, jq, items):
    fields_, paths, simple, filter_only = projection(jq)
    rows = found = unparsed = 0
    for row in flatten(items):
        rows += 1
        if simple:
            present, missed = counts(row, fields_.keys(), paths, jq)
        else:
            # The string preserves the count, but R324 accepts only object rows.
            need(type(row) is str and FORMATTED.match(row))
            present = missed = 1
        found += present
        unparsed += missed
    return {
        "pos": pos,
        "rows": rows,
        "columns": sorted({basis for basis, _ in paths.values()}),
        "simple": simple,
        "filter_only": filter_only,
        "counts": found,
        "unparsed": unparsed,
        "sha": h.digest(jq),
    }


def collect(masked):
    # R324 validates successful tool results, exact archive contents and turn bounds.
    rs, _, _ = source.base.calls(masked)
    history = source.logs.grades.follow.seal.messages(masked)
    calls = source.logs.grades.follow.tool_coach._arrivals(history, latest_only=False)
    positions = []
    for pos, req, reply in calls:
        if req["function"]["name"] != "kubernetes_jq_query":
            continue
        args = source.base.tr._arguments(req)
        if (args or {}).get("kind") == "replicasets":
            position = [pos["issued"], pos["turn"], pos["visible_from"]]
            body = source.base.tr._log_body(reply["content"])
            items = source.base.io.parse_object(body)["results"]
            positions.append((position, args["jq_expr"], items))
    output = []
    for (pos, items), (where, expr, received) in zip(rs, positions, strict=True):
        need(pos == where and items == received)
        output.append(project(pos, expr, items))
    return output


def recover():
    frozen = source.verified()
    output = {}
    for _, cases in source.priority.inputs():
        for name, raw in cases:
            masked = source.blinded(raw)
            need(name not in output and source.collect(masked) == frozen[name])
            output[name] = collect(masked)
    need(output.keys() == frozen.keys() and len(output) == 42)
    need(sum(map(len, output.values())) == 64)
    return output
