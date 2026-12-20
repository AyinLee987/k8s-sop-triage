"""Check a selected frontend page against its own include and exclude conditions."""

from __future__ import annotations

from triage import (
    cart_exclusion_retry,
    cart_request_review,
    drift_log_followup,
    tool_coach,
)


def admitted(params, text):
    """Require a witness on every original row. Never evaluate a supplied expression."""
    include = params.get("filter")
    exclude = params.get("exclude_filter")
    args = {"filter": include, "exclude_filter": exclude}
    rule = drift_log_followup._rule(args, quoted=True)
    if not rule:
        # A non-literal include can still be established by a status field or
        # another plain alternative. The exclusion must remain fully checkable.
        if not include or not cart_exclusion_retry._masked(include):
            return False
        rule = drift_log_followup._rule({**args, "filter": None}, quoted=True)
        if not rule or not cart_exclusion_retry._admitted(text, params):
            return False
    prefix = f"{params['pod_name']}/server: "
    return bool(text) and all(
        (line := raw.removeprefix(prefix)).strip() and rule(line) for raw in text.splitlines()
    )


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
