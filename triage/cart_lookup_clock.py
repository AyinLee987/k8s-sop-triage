"""Verify the execution order of closed cart lookups without ordering concurrent replies."""

from __future__ import annotations

from triage import (
    cart_request_review,
    log_pages,
    log_preview,
    tool_coach,
    visible_failures,
)
from triage.log_time import timestamp_ns


def fixed(params):
    return all(timestamp_ns(params.get(k)) is not None for k in ("start_time", "end_time"))


def closed_clock(params, body):
    """Require fixed, closed bounds and the formatter's verified UTC clock."""
    _, footer = log_preview.split_output(body.replace("\r\n", "\n").lstrip("\n"))
    if not fixed(params) or not log_pages._time_bounds(params, footer, require_closed=True):
        return None
    line = next((s for s in footer.splitlines() if s.startswith("- Query executed at: ")), None)
    return timestamp_ns(line.split()[-2]) if line else None


def window(args):
    # Spelling differences such as .000Z and Z do not change an instant.
    return (
        args["namespace"],
        args["pod_name"],
        timestamp_ns(args["start_time"]),
        timestamp_ns(args["end_time"]),
    )


def source_clocks(messages, drafts):
    """Index only verified completions of selected targets in their own windows."""
    # Only absolute windows can have the same bounds across calls. Moving
    # receipts are still rejected by guard() for decision-level claims.
    drafts = tuple(d for d in drafts if fixed(d.params))
    if not drafts:
        return {}
    arrivals = tool_coach._arrivals(messages, latest_only=False)
    pages, _, _ = cart_request_review._read_pages(arrivals, fill_log_default=True)
    by_line = {
        (pos["issued"], markers[visible_failures._DONE]): key
        for pos, page, _ in pages
        for key, markers in page.items()
        if visible_failures._DONE in markers
    }
    selected = {
        (by_line[draft.issued, line], window(draft.params))
        for draft in drafts
        for line in draft.completion_lines
    }
    keys = {k for k, _ in selected}
    candidates = {}
    for (issued, _), key in by_line.items():
        if key in keys:
            candidates.setdefault(issued, set()).add(key)
    clocks = {}
    for pos, req, reply in arrivals:
        if not (matches := candidates.get(pos["issued"])):
            continue
        previous = cart_request_review._page(req, reply, fill_log_default=True)
        scope = window(previous[0])
        if any((key, scope) in selected for key in matches) and not guard(previous, pos, clocks):
            return None
    return clocks


def guard(page, pos, clocks):
    # For a bounded query the planner must see the same completed
    # window, and serial lookups cannot predate already visible replies.
    args, body = page[:2]
    if args.get("start_time") is None and args.get("end_time") is None:
        return True
    stamp = closed_clock(args, body)
    if stamp is None:
        return False
    return advance(clocks.setdefault(window(args), []), pos, stamp)


def advance(timeline, pos, stamp):
    """Append one verified clock in visibility order unless a prior visible reply rules it out."""
    if any(previous > stamp and visible <= pos["turn"] for visible, previous in timeline):
        return False
    timeline.append((pos["visible_from"], stamp))
    return True
