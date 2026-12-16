"""Private, unexecuted request-ID preview and verification of a single later lookup."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from triage import (
    cart_gap_coach,
    cart_request_review,
    holmes_io,
    tool_coach,
    visible_failures,
)


@dataclass(frozen=True)
class Preview:
    """Only the coordinates may be published. Never log or persist params."""

    issued: int
    completion_line: int
    params: dict = field(repr=False)


def _target(messages, issued, line):
    note = cart_gap_coach.advise(messages)
    if type(issued) is not int or type(line) is not int or not note:
        return None
    if not any(
        (issued, line) == (r["issued"], r["completion_line"]) for refs in note["requests"] for r in refs
    ):
        return None
    for pos, req, reply in tool_coach._arrivals(messages):
        if pos["issued"] != issued:
            continue
        params, _, text, _ = cart_request_review._page(req, reply)
        raw = text.splitlines()[line - 1].removeprefix(params["pod_name"] + "/server: ")
        key = holmes_io.parse_object(raw)["http.req.id"]
        if not visible_failures._ID.fullmatch(key):
            return None
        # Holmes uses IGNORECASE. Preserve case-sensitive identity even when
        # unrelated requests differ only by case. Escaped JSON is unsupported.
        pattern = r'(?-i:"http\.req\.id"[ \t]*:[ \t]*"' + re.escape(key) + r'")'
        if not re.search(pattern, raw, re.IGNORECASE):
            return None
        return params, raw, pattern
    return None


def preview(messages, issued, completion_line):
    """Build from a cited failure only. No automatic dispatch or expansion of the time range."""
    try:
        selected = _target(messages, issued, completion_line)
        if selected:
            params, _, pattern = selected
            if type(params["limit"]) is int and params["limit"] >= 2:
                return Preview(issued, completion_line, {**params, "filter": pattern, "exclude_filter": None})
    except cart_request_review._INVALID:
        return None
    return None


def _link(messages, issued, line, extra):
    if (
        not isinstance(extra, (tuple, list))
        or len(extra) != 2
        or extra[0]["role"] != "assistant"
        or len(extra[0]["tool_calls"]) != 1
        or extra[1]["role"] != "tool"
        or extra[0]["tool_calls"][0]["id"] != extra[1]["tool_call_id"]
    ):
        return None
    selected = _target(messages, issued, line)
    if not selected:
        return None
    old, raw, pattern = selected
    combined = [*messages, *extra]
    ((pos, req, reply),) = tool_coach._arrivals(combined)
    source = cart_request_review._page(req, reply)
    if not source:
        return None
    params, _, text, _ = source
    for k in ("pod_name", "namespace", "start_time", "end_time"):
        if not holmes_io._same_json(old[k], params[k]):
            return None
    same_query = holmes_io._same_json(params, {**old, "filter": pattern, "exclude_filter": None})
    lines = text.splitlines()
    prefix = params["pod_name"] + "/server: "
    if params["filter"] == pattern:
        # A changed limit does not excuse a mismatching row. A nested
        # field matching the regex is not evidence of top-level identity.
        key = holmes_io.parse_object(raw)["http.req.id"]
        for x in lines:
            payload = x.removeprefix(prefix)
            if (
                not re.search(pattern, payload, re.IGNORECASE)
                or holmes_io.parse_object(payload).get("http.req.id") != key
            ):
                return None
    # Require the original completion still to be credible, AND the same
    # exact completion with an independently valid pair in the new response.
    view = cart_request_review.review(combined)
    if not view:
        return None
    for row in view["requests"]:
        refs = row["references"]
        if not any((issued, line) == (ref["issued"], ref["completion_line"]) for ref in refs):
            continue
        for ref in refs:
            if ref["issued"] != pos["issued"] or "rpc" not in ref:
                continue
            if raw != lines[ref["completion_line"] - 1].removeprefix(prefix):
                return None
            return {
                "original": {"issued": issued, "completion_line": line},
                "later": ref,
                "uses_id_filter": same_query,
            }
    return None


def link(messages, issued, completion_line, extra):
    """Check one later exchange, including controls. A match cannot prove identical backend snapshots."""
    try:
        return _link(messages, issued, completion_line, extra)
    except cart_request_review._INVALID:
        return None
