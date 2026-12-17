"""Local opt-in observation at the pinned merged response boundary.

Keep only issue coordinates and fixed category names. This class never returns
a candidate message, modifies the input, provides approvals or dispatches tools.
"""

from __future__ import annotations

from triage import cart_stream, dispatch_budget, dispatch_response


class ShadowStream(cart_stream._StreamGuard):
    """One observer per fresh unsigned stream, before any resumption handling."""

    _require_choices = True

    def __init__(self, messages, **kwargs):
        super().__init__(messages, **kwargs)
        self.observed = 0
        self.candidates = 0
        self.first = {}
        self.isolated = {}

    def _select(self, history, message, tools):
        wire, _, _ = dispatch_response._snapshot(message)
        event = dispatch_budget.observe([*history, wire])
        if event.state == "invalid" or event.turn != self.observed + 1:
            self.active = False
            return message
        self.observed += 1
        if event.state != "candidate":
            return message
        # If unavailable now, this is not an opportunity. Do not attribute
        # a later proposal to a change the host could not have selected.
        name = message.tool_calls[event.position - 1].function.name
        if sum(t.get("function", {}).get("name") == name for t in tools) != 1:
            return message
        self.candidates += 1
        for policy in dispatch_budget.POLICIES:
            if event.accepts(policy):
                self.first.setdefault(policy, event)
            if event.accepts(policy, isolated=True):
                self.isolated.setdefault(policy, event)
        return message
