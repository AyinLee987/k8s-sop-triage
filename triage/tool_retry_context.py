"""Local retry review based on already issued requests. Never execute, edit or authorize a call."""

from __future__ import annotations

import re
from collections import Counter

from triage import (
    endpoint_dispatch,
    holmes_io,
    log_funnel,
    log_stages,
    query_arguments,
    query_review,
    table_columns,
    tool_coach,
    tool_review_card,
    turn_replay,
)

_LOG = "fetch_pod_logs"


def _candidate(item):
    advice, request, reply = item
    if advice.summary["code"] == "query_unquoted" and advice.params is None:
        # This advice suppresses duplicate previews. Recover the comparison
        # key only, never expose it or promote it back to a preview.
        problem = query_arguments.visible(request, reply)
        if problem is None:
            raise ValueError("unavailable comparison")
        return problem.params
    return advice.params


def _plain(req, reply):
    return query_arguments._unambiguous(req, reply) and all(
        e.get("data") in (None, "") and e.get("images") in (None, []) for e in (req, req["function"], reply)
    )


def _response(req, reply, name, params):
    if reply is None:
        return "pending"
    if not _plain(req, reply) or reply.get("name") != name:
        return "unverified"
    state, text = turn_replay.visible_body(params, reply, name)
    if state != "verified":
        return "unverified"
    if name == _LOG:
        status = reply.get("status")
        if status in (None, "success") and log_funnel.visible_totals(params, text):
            return "nonempty"
        if status in (None, "no_data") and log_stages.parse_page(params, text):
            return "empty"
        return "unverified"
    kind = query_review.TOOLS[name]
    category = query_review._classify(kind, params, query_review._object(text))
    if category in ("empty", "nonempty"):
        return category
    return "diagnostic" if category in query_review.ERRORS else "unverified"


def _near(name, params, other):
    """Conservative collisions only. Never use a similar request's response as evidence."""
    if name == _LOG:
        fields = log_stages._FIELDS
        if not other.keys() <= fields:
            return "uncertain"
        full = dict.fromkeys(fields) | other
        pod = full["pod_name"]
        if (
            full["namespace"] == params["namespace"] == "boutique"
            and isinstance(pod, str)
            and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,251}[a-z0-9]", pod)
            and pod != params["pod_name"]
        ):
            return None
        if not log_stages._scope(full):
            return "uncertain"
        return "near" if holmes_io._same_json(full, params) else None
    kind = query_review.TOOLS[name]
    full = dict.fromkeys(query_review._FIELDS[kind]) | other
    if not query_review._valid_query(kind, full):
        return "uncertain"
    if full["kind"].lower() != params["kind"].lower():
        return None
    if kind == "jq" and full["kind"].lower() == "endpointslices":
        return "near" if endpoint_dispatch._key(full) == endpoint_dispatch._key(params) else None
    for field in ("field_selector", "label_selector", "filter_pattern"):
        if field in full and not full[field] and not params.get(field):
            full[field] = params.get(field)
    full["kind"] = params["kind"]
    return "near" if holmes_io._same_json(params, full) else None


def _observe(source, candidate, requests, replies):
    name = source["function"]["name"]
    counts = Counter()
    for req in requests:
        fn = req["function"]
        if req is source or fn["name"] != name:
            continue
        actual = query_review._object(fn.get("arguments"))
        if not _plain(req, {}):
            counts["uncertain"] += 1
        elif actual is None:
            # A verified parse failure was never the proposed successful
            # dispatch. Exclude a demonstrably different requested kind
            # without treating a reconstructed value as an actual match.
            packet = replies.get(req["id"])
            problem = query_arguments.visible(req, packet) if packet and name in query_review.TOOLS else None
            if problem is None or problem.params["kind"].lower() == candidate["kind"].lower():
                counts["uncertain"] += 1
        elif holmes_io._same_json(actual, candidate):
            counts[_response(req, replies.get(req["id"]), name, candidate)] += 1
        elif match := _near(name, candidate, actual):
            counts[match] += 1
    return dict(sorted(counts.items()))


def _route(flags, shared, filter_check):
    if "pending" in flags:
        return "wait"
    if flags.keys() & {"nonempty", "empty", "diagnostic", "unverified"}:
        return "inspect_reply"
    if shared:
        return "compare_previews"
    if flags:
        return "compare_requests"
    if filter_check:
        return "check_filter"
    return "review_preview"


def _plan(messages, items):
    requests = [req for msg in messages if msg["role"] == "assistant" for req in msg.get("tool_calls") or ()]
    replies = {m["tool_call_id"]: m for m in messages if m["role"] == "tool"}
    candidates = [_candidate(item) for item in items]
    rows = []
    for (advice, req, _), candidate in zip(items, candidates, strict=True):
        view = tool_review_card._entry(advice.summary, req, shapes=True)
        if candidate is None:
            rows.append({**view, "route": "manual"})
            continue
        name = req["function"]["name"]
        shared = (
            sum(
                name == other[1]["function"]["name"] and holmes_io._same_json(candidate, params)
                for other, params in zip(items, candidates, strict=True)
            )
            > 1
        )
        flags = _observe(req, candidate, requests, replies)
        filter_check = advice.summary["code"] == "columns" and table_columns.needs_filter_check(candidate)
        rows.append(
            {
                **view,
                "prior": flags,
                "shared": shared,
                "text_filter": filter_check,
                "route": _route(flags, shared, filter_check),
            }
        )
    return {"version": 1, "issues": rows}


def plan(messages):
    """Inspect a prefix ending after a fresh reply. A response can never certify goal completion."""
    try:
        items = tool_review_card._items(messages)
        return _plan(messages, items) if items else None
    except tool_coach._INVALID:
        return None
