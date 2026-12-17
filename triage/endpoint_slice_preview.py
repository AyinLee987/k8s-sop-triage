"""Offer a second, slice-level port layout after a verified iteration failure.

No execution. This changes the output shape and can add the slice name.
Only summary is suitable for local display. Parameters remain private.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field

from triage import (
    endpoint_dispatch as dispatch,
)
from triage import (
    endpoint_progress,
    endpoint_repair,
    endpoint_retry,
    tool_coach,
    tool_retry_context,
)
from triage import (
    endpoint_query as jq,
)

_ID = "sliceName"


@dataclass(frozen=True)
class Preview:
    summary: dict
    params: dict | None = field(default=None, repr=False)


def _move(expr, shape):
    """Move one original projection. Do not regenerate selectors or member bodies."""
    mask = jq._LITERAL.sub(lambda m: "X" * len(m[0]), expr)
    outer = mask.index("{")
    last = mask.rindex("}")
    start, end, _ = endpoint_repair._member(mask, outer, shape.endpoint_key)
    inner = mask.index("{", start, end)
    key = shape.port_key
    lo, hi, short = endpoint_repair._member(mask, inner, key)
    source = expr[lo:hi]
    jq._require(not short and jq._compact(source) == shape.endpoint_fields[key])
    match = re.search(r"([,{])\s*" + re.escape(key) + r"\s*:\s*\Z", mask[inner:lo])
    jq._require(match)
    # Delete the following comma for a first member, otherwise the preceding one.
    left = inner + match.start()
    if match[1] == "{":
        left += 1
        comma = re.match(r"\s*,", mask[hi:end])
        jq._require(comma)
        hi += comma.end()
    prefix = expr[:left] + expr[hi:last] + ","
    add_name = ".metadata.name" not in shape.fields.values()
    if add_name:
        jq._require(_ID not in shape.fields and _ID != key)
        prefix += _ID + ":.metadata.name,"
    prefix += key + ":"
    ordinary = prefix + source + expr[last:]
    changed = prefix + "if (.ports == null) then (null) else " + source + " end" + expr[last:]
    return changed, ordinary, add_name


def _candidate(action):
    before = action.shape
    if (
        not before
        or before.port_access != "required"
        or before.slice_key
        or before.address_key
        or before.address_index
        or len(before.endpoint_fields) < 2
        or before.port_key in before.fields
        or dispatch._misleading_ready(before)
        or endpoint_retry._possible_iterators(before) != ["nested_ports"]
    ):
        return None
    try:
        original = action.params["jq_expr"]
        source = before.endpoint_fields[before.port_key]
        _, number, fields = jq._port_query(source)
        jq._require(number or fields)
        revised, ordinary, added = _move(original, before)
        after = jq._projection(revised)
        jq._require(not dispatch._misleading_ready(after))
        jq._require(after.wrapped == before.wrapped and endpoint_retry._selection(revised) == action.selection)
        jq._require(after.endpoint_key == before.endpoint_key and after.port_key is None)
        jq._require(
            after.endpoint_fields == {k: v for k, v in before.endpoint_fields.items() if k != before.port_key}
        )
        expected = {k: v for k, v in before.fields.items() if k != before.endpoint_key}
        if added:
            expected[_ID] = ".metadata.name"
        expected[before.port_key] = jq._PORT_GUARD + source + "end"
        jq._require({k: v for k, v in after.fields.items() if k != after.endpoint_key} == expected)
        jq._require(after.slice_key == before.port_key and after.slice_access == "guarded")
        jq._require((after.slice_number, after.slice_fields) == (number, fields))
        return dict(action.params, jq_expr=revised), dict(action.params, jq_expr=ordinary), added
    except (ValueError, RecursionError):
        return None


def _plan(messages):
    arrivals = tool_coach._arrivals(messages)
    issues = []
    for position, request, reply in arrivals:
        packet = endpoint_progress._packet(position, request, reply)
        if not packet:
            continue
        action, _, _, repair = packet
        if repair and repair.summary["issue"] == "port_iteration" and repair.params:
            issues.append((position, request, _candidate(action)))
    if not issues:
        return ()
    turns = (m for m in messages if m["role"] == "assistant")
    requests = [(t, r) for t, m in enumerate(turns, 1) for r in m.get("tool_calls") or ()]
    replies = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
    ids = {r["id"]: n for n, (_, r) in enumerate(requests, 1)}
    slices, seen, _, _ = dispatch._inventory(messages, ids)
    # The exact/near comparison below also checks ambiguous jq parameters.
    # A parse failure can be ruled out only if the response proves
    # that the malformed request targeted a different resource.
    # Do not veto the whole session because of that unrelated diagnostic.
    routes = tool_retry_context.at_decision(messages)
    counts = Counter(dispatch._key(draft[0]) for _, _, draft in issues if draft)
    decisions = []
    for pos, request, draft in issues:
        key = pos["issued"], pos["turn"], pos["visible_from"], "jq_iterate"
        route = routes.get(key, {}).get("route")
        if not draft:
            reason = "layout"
        elif slices.keys() - seen or route == "compare_requests":
            reason = "incomplete_batch"
        elif any(tool_retry_context._observe(request, params, requests, replies) for params in draft[:2]):
            reason = "already_issued"
        elif counts[dispatch._key(draft[0])] != 1:
            reason = "shared"
        elif route not in ("review_preview", "inspect_fields", "check_missing"):
            reason = "review_original"
        else:
            reason = "preview"
        summary = {**pos, "decision": reason}
        if reason == "preview":
            summary.update(added_name=draft[2], first_check=route)
            decisions.append(Preview(summary, draft[0]))
        else:
            decisions.append(Preview(summary))
    return tuple(decisions)


def at_decision(messages):
    """Only after fresh visible replies, never with an archive or hidden next turn."""
    try:
        return _plan(messages)
    except tool_coach._INVALID:
        return ()
