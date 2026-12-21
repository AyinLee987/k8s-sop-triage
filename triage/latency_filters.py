"""Check a selected frontend page against its own include and exclude conditions."""

from __future__ import annotations

import re

from triage import (
    cart_exclusion_retry,
    cart_request_review,
    drift_log_followup,
    tool_coach,
)

_PART = re.compile(r'[-A-Za-z0-9 _:/=",]{1,64}')
_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _ordered(value, params, text):
    """One optional gap and at least one fixed fragment on the same row."""
    branches = value.split("|")
    if not value.isascii() or len(value) > 1024 or len(branches) > 16:
        return False
    terms = []
    for branch in branches:
        left, gap, right = branch.lower().partition(".*")
        # At either end, .* can match the empty string. A bare wildcard,
        # empty alternative or second gap still supplies no accepted rule.
        if gap and not left:
            left, right = right, ""
        if not _PART.fullmatch(left) or (right and not _PART.fullmatch(right)):
            return False
        terms.append((left, right))
    for raw in text.splitlines():
        line = raw.removeprefix(f"{params['pod_name']}/server: ").translate(_LOWER)
        if not any((i := line.find(left)) >= 0 and right in line[i + len(left) :] for left, right in terms):
            return False
    return True


def admitted(params, text):
    """Require a witness on every original row. Never evaluate a supplied expression."""
    include = params.get("filter")
    exclude = params.get("exclude_filter")
    if any(v is not None and type(v) is not str for v in (include, exclude)):
        return False
    args = {"filter": include, "exclude_filter": exclude}
    rule = drift_log_followup._rule(args, quoted=True)
    if not rule:
        # A non-literal include can still be established by a status field or
        # another plain alternative. The exclusion must remain fully checkable.
        rule = drift_log_followup._rule({**args, "filter": None}, quoted=True)
        if not rule or not include:
            return False
        if ".*" in include:
            if not _ordered(include, params, text):
                return False
        elif not cart_exclusion_retry._masked(include) or not cart_exclusion_retry._admitted(text, params):
            return False
    prefix = f"{params['pod_name']}/server: "
    return bool(text) and all(
        (line := raw.removeprefix(prefix)).strip() and rule(line) for raw in text.splitlines()
    )


def archived(record, events, calls):
    """Rebind each contributing call by ID to its own visible body, after candidate selection."""
    from triage.frontend_failures import _sources
    from triage.log_pages import failure_source

    try:
        selected = [event for event in events if event["call"] in calls]
        if not calls or len(selected) != len(calls):
            return False
        seen = set()
        for event, body, footer, params, reply in _sources(record, selected, ("frontend",)):
            call = event["call"]
            tool = record["tool_calls"][call - 1]
            if not failure_source(tool, params, reply, body, footer) or not admitted(params, body):
                return False
            seen.add(call)
        return seen == calls
    except cart_request_review._INVALID:
        return False


def source(history, ref):
    """Check the original candidate after uniqueness and cross-page conflict checks."""
    matches = [
        (req, reply)
        for pos, req, reply in tool_coach._arrivals(history, latest_only=False)
        if all(pos[k] == ref[k] for k in ("turn", "issued", "visible_from"))
    ]
    (pair,) = matches
    page = cart_request_review._page(*pair)
    if page and admitted(page[0], page[2]):
        return page
    return None
