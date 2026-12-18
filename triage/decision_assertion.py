"""Offline, opt-in, one public assertion about a single already returned frontend page.

The scope is the displayed request completions on the cited page alone. A match
does not establish service health, a monitoring window or the cause of a failure.
"""

from __future__ import annotations

import re

from triage import (
    cart_request_review,
    decision_drift,
    dispatch_review,
    holmes_io,
    tool_coach,
    visible_failures,
)

_MARKER = re.compile(r"\[\[shown:(some|none):http_500:issued=([1-9][0-9]{0,8})\]\]")


def _witness(text, params, statuses, matched):
    """Only an existential claim can survive incomplete business coverage."""
    pod = params["pod_name"]
    conflicts = set()
    visible_failures._collect(text, pod, pod, {}, {}, conflicts, check_start=True, single_stream=True)
    if conflicts:
        return None
    return next((i for i, code in statuses.items() if code == 500 and matched.get(i) == 500), None)


def _positions(params, text, counts, *, allow_witness=False):
    """A negative requires coverage of every displayed completion, even on a truncated page."""
    lines = text.splitlines()
    if len(lines) != counts["shown"] or counts["available"] < len(lines):
        return None
    statuses = {}
    for i, line in enumerate(lines, 1):
        row = holmes_io.parse_object(line.removeprefix(f"{params['pod_name']}/server: "))
        if not isinstance(row.get("message"), str):
            return None
        if row["message"] == visible_failures._DONE:
            status = row.get("http.resp.status")
            if (
                type(status) is not int
                or not 200 <= status <= 599
                or not visible_failures._ID.fullmatch(row.get("http.req.id", ""))
            ):
                return None
            statuses[i] = status
    if not statuses:
        return None
    matched = {o.completion_line: o.status for o in visible_failures.current_page(text, params)}
    counts_only = {
        "shown": len(lines),
        "omitted": counts["available"] - len(lines),
        "completions": len(statuses),
    }
    if matched != statuses:
        if allow_witness is True and (line := _witness(text, params, statuses, matched)):
            return {**counts_only, "witness_500_line": line}
        return None
    return {**counts_only, "first_500_line": next((i for i, v in statuses.items() if v == 500), None)}


def _page(request, reply, *, allow_witness=False):
    try:
        if parts := cart_request_review._page(request, reply, fill_log_default=True):
            params, _, text, counts = parts
            return _positions(params, text, counts, allow_witness=allow_witness)
    except cart_request_review._INVALID:
        pass
    return None


def check(messages, *, compacted, allow_witness=False):
    """Inspect the current public tool decision only. No next reply, final answer or archive."""
    try:
        decision_drift._prefix(messages, compacted)
        turn, _ = dispatch_review._inventory(messages)
        pending = messages[-1]
        if not pending.get("tool_calls"):
            return None
        text = (pending.get("content") or "").strip()
        note = {"turn": turn}
        if not (match := _MARKER.fullmatch(text)):
            return {**note, "state": "unverifiable" if "[[shown:" in text else "missing"}
        n = int(match[2])
        for pos, request, reply in tool_coach._arrivals(messages[:-1], latest_only=False):
            if pos["issued"] != n:
                continue
            dispatch_review._require(pos["turn"] < pos["visible_from"] <= turn)
            if facts := _page(request, reply, allow_witness=allow_witness):
                found = facts.get("first_500_line") is not None or "witness_500_line" in facts
                return {
                    **note,
                    "state": "supported" if found == (match[1] == "some") else "refuted",
                    "claim": match[1],
                    "issued": n,
                    "sent": pos["turn"],
                    "visible_from": pos["visible_from"],
                    **facts,
                }
            break
        return {**note, "state": "unverifiable"}
    except dispatch_review._INVALID:
        return None
