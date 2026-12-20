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
    query_review,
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


@dataclass(frozen=True, repr=False)
class _Layout:
    params: dict
    added: bool
    alternatives: tuple[dict, ...]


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
        or jq._possible_iterators(before) != ["nested_ports"]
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
        jq._require(
            after.wrapped == before.wrapped and endpoint_retry._selection(revised) == action.selection
        )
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
        return _Layout(dict(action.params, jq_expr=revised), added, (dict(action.params, jq_expr=ordinary),))
    except (ValueError, RecursionError):
        return None


def _joint_candidate(action):
    """A second layout for a confirmed bad address access with a latent port scope error."""
    before = action.shape
    if (
        not before
        or before.address_index != "nested"
        or before.port_access not in ("plain", "optional")
        or before.slice_key
        or before.length_key
        or before.address_key
        or before.endpoint_key.lower() not in dispatch._MEMBER_KEYS
        or before.port_key not in ("port", "ports")
        or any(k.lower() in ("port", "ports") for k in before.fields)
        or any(k.lower() in ("port", "ports") and k != before.port_key for k in before.endpoint_fields)
        or (
            ".metadata.name" not in before.fields.values()
            and any(k.lower() == _ID.lower() for k in before.fields)
        )
        or dispatch._misleading_ready(before)
        or any(not jq._METADATA.fullmatch(v) for k, v in before.fields.items() if k != before.endpoint_key)
    ):
        return None
    try:
        source = before.endpoint_fields[before.port_key]
        jq._require(source in (".ports", "[.ports[]?|.port]"))
        (address,) = [k for k, v in before.endpoint_fields.items() if v == "[.addresses[]?.ip]"]
        jq._require(address.lower() in dispatch._ADDRESS_KEYS)
        jq._require(not endpoint_retry._ADDRESS.intersection(before.endpoint_fields.values()))
        original = action.params["jq_expr"]
        mask = jq._LITERAL.sub(lambda m: "X" * len(m[0]), original)
        (match,) = endpoint_repair._ADDRESS.finditer(mask)
        start, end = match.span("suffix")
        fixed = original[:start] + original[end:]
        clean = jq._projection(fixed)
        expected = {**before.endpoint_fields, address: "[.addresses[]?]"}
        jq._require(clean.endpoint_fields == expected and not clean.address_index)
        guarded, ordinary, added = _move(fixed, clean)
        alternatives = ()
        if source == ".ports":
            revised = ordinary
            top = source
        else:
            # The v1 field is a list when present. Preserve missing/null before
            # iteration and use the existing checked guard grammar on that list.
            prefix, delimiter, last = guarded.rpartition("if (.ports == null) then (null) else ")
            jq._require(delimiter)
            updated, n = re.subn(r"(\.ports\s*\[\s*\]\s*)\?", r"\1", last)
            jq._require(n == 1)
            revised = prefix + delimiter + updated
            required, suffix, tail = updated.rpartition(" end")
            jq._require(suffix)
            alternatives = (
                dict(action.params, jq_expr=ordinary),
                dict(action.params, jq_expr=prefix + required + tail),
            )
            top = jq._PORT_GUARD + "[.ports[]|.port]end"
        after = jq._projection(revised)
        jq._require(not dispatch._misleading_ready(after) and after.wrapped == before.wrapped)
        jq._require(endpoint_retry._selection(revised) == action.selection)
        jq._require(after.endpoint_key == before.endpoint_key and after.port_key is None)
        jq._require(after.endpoint_fields == {k: v for k, v in expected.items() if k != before.port_key})
        outer = {k: v for k, v in before.fields.items() if k != before.endpoint_key}
        if added:
            outer[_ID] = ".metadata.name"
        outer[before.port_key] = top
        jq._require({k: v for k, v in after.fields.items() if k != before.endpoint_key} == outer)
        jq._require(after.slice_key == before.port_key)
        return _Layout(dict(action.params, jq_expr=revised), added, alternatives)
    except (ValueError, RecursionError):
        return None


def _binding_key(params):
    """Veto only. Compare generated bindings without expanding jq's accepted grammar."""
    expr = params["jq_expr"]
    tokens = re.findall(r'"(?:\\.|[^"\\])*"|\$?[a-zA-Z_][a-zA-Z_0-9]*|==|!=|\S', expr)
    return dispatch._key(params)[:3], tokens


def _seen_binding(params, requests):
    key = _binding_key(params)
    for _, other in requests:
        fn = other["function"]
        if fn["name"] != endpoint_retry._TOOL:
            continue
        actual = query_review._object(fn.get("arguments"))
        if (
            actual
            and isinstance(actual.get("kind"), str)
            and actual["kind"].lower() == endpoint_retry._RESOURCE
            and isinstance(actual.get("jq_expr"), str)
            and len(actual["jq_expr"]) <= 4096
            and _binding_key(actual) == key
        ):
            return True
    return False


def _plan(messages, *, joint=False):
    arrivals = tool_coach._arrivals(messages)
    issues = []
    other_layouts = set()
    for position, request, reply in arrivals:
        packet = endpoint_progress._packet(position, request, reply)
        if not packet:
            continue
        action, _, _, repair = packet
        if not repair or not repair.params:
            continue
        if repair.summary["issue"] == "port_iteration":
            layout = _candidate(action)
            if not joint:
                issues.append((position, request, layout, None))
            elif layout:
                other_layouts.add(dispatch._key(layout.params))
        elif joint and repair.summary["issue"] == "address_index" and action.shape.port_key:
            issues.append((position, request, _joint_candidate(action), repair.params))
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
    counts = Counter(dispatch._key(draft.params) for _, _, draft, _ in issues if draft)
    decisions = []
    for pos, request, draft, original in issues:
        key = pos["issued"], pos["turn"], pos["visible_from"], ("jq_index" if joint else "jq_iterate")
        route = routes.get(key, {}).get("route")
        if not draft:
            reason = "layout"
        elif slices.keys() - seen or route == "compare_requests":
            reason = "incomplete_batch"
        elif any(
            tool_retry_context._observe(request, params, requests, replies)
            for params in (draft.params, *draft.alternatives)
        ):
            reason = "already_issued"
        elif original and _seen_binding(original, requests):
            reason = "review_original"
        elif counts[dispatch._key(draft.params)] != 1 or dispatch._key(draft.params) in other_layouts:
            reason = "shared"
        elif route not in ("review_preview", "inspect_fields", "check_missing"):
            reason = "review_original"
        else:
            reason = "preview"
        summary = {**pos, "decision": reason}
        if reason == "preview":
            summary.update(added_name=draft.added, first_check=route)
            decisions.append(Preview(summary, draft.params))
        else:
            decisions.append(Preview(summary))
    return tuple(decisions)


def joint_at_decision(messages):
    """Offer a different response layout only for a linked pair of field errors. No dispatch."""
    try:
        return _plan(messages, joint=True)
    except tool_coach._INVALID:
        return ()


def at_decision(messages):
    """Only after fresh visible replies, never with an archive or hidden next turn."""
    try:
        return _plan(messages)
    except tool_coach._INVALID:
        return ()
