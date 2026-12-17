"""One candidate at most, observed before dispatch. Never return or run a request."""

from __future__ import annotations

from dataclasses import dataclass

from triage import cart_slice_draft, dispatch_draft, dispatch_review, log_retry

JQ = dispatch_review._JQ
TABLE = dispatch_review._TABLE
LOG = log_retry.TOOL
_KINDS = {
    ("table_columns", TABLE): "table_fields",
    ("endpoint", JQ): "address_field",
    ("arguments", TABLE): "quote_table",
    ("arguments", JQ): "quote_jq",
    ("arguments", LOG): "quote_log",
}
PROJECTIONS = frozenset({"caller_ports", "table_fields", "address_field"})
POLICIES = {
    "caller": frozenset({"caller_ports"}),
    "fields": PROJECTIONS,
    "all": PROJECTIONS | frozenset(_KINDS.values()),
}


@dataclass(frozen=True)
class Opportunity:
    state: str
    turn: int = 0
    position: int = 0
    kind: str | None = None
    sibling_notices: int = 0

    def accepts(self, policy, *, isolated=False):
        return (
            self.state == "candidate"
            and self.kind in POLICIES[policy]
            and not (isolated and self.sibling_notices)
        )


def _summarize(messages, review, generic, caller):
    turn = review.turn
    if any(d.state not in ("ready", "unchanged") for d in (caller, generic)):
        return Opportunity("held", turn)
    positions = caller.positions + generic.positions
    if not positions:
        return Opportunity("none", turn)
    # Do not choose among edits in a batch, including when a stricter
    # policy would have rejected all but one of them.
    if len(positions) != 1:
        return Opportunity("multiple", turn)
    (position,) = positions
    name = messages[-1]["tool_calls"][position - 1]["function"]["name"]
    others = len(review.items)
    if caller.positions:
        if name != JQ or any(n.summary["position"] == position for n in review.items):
            return Opportunity("held", turn)
        kind = "caller_ports"
    else:
        (notice,) = [n.summary for n in review.items if n.summary["position"] == position]
        if notice["action"] != "preview":
            return Opportunity("held", turn)
        kind = _KINDS[notice["category"], name]
        others -= 1
    return Opportunity("candidate", turn, position, kind, others)


def observe(messages):
    """Measure one pending batch using only earlier observations and the original request."""
    review = dispatch_review.plan(messages, static_checks=True)
    if review.state != "ready":
        return Opportunity(review.state, review.turn)
    try:
        return _summarize(
            messages,
            review,
            dispatch_draft.prepare(messages, static_checks=True),
            cart_slice_draft.prepare(messages, target_only=True),
        )
    except dispatch_review._INVALID:
        return Opportunity("invalid")


def first(events, policy, *, isolated=False):
    """Stop at the first admissible change. Later original requests may never be made."""
    for event in events:
        if event.state == "invalid":
            raise ValueError("invalid investigation prefix")
        if event.accepts(policy, isolated=isolated):
            return event
    return None
