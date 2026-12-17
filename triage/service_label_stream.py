"""Opt in to at most one label projection before a fresh, unsigned SDK history append."""

from __future__ import annotations

from triage import (
    cart_stream,
    decision_observer,
    dispatch_response,
    service_label_draft,
)


class ServiceLabelStream(decision_observer.DecisionObserver):
    """A new observer per investigation. A chosen label is not evidence of a response."""

    def __init__(self, messages, *, enabled=False, **options):
        super().__init__(messages, **options)
        self._enabled = enabled is True
        self.label_turn = None

    def _select(self, history, message, tools):
        super()._select(history, message, tools)
        if not self._enabled or not self.active or self.label_turn is not None or self.observed < 2:
            return message
        draft = dispatch_response._prepared(history, message, service_label_draft.prepare)
        if draft.state != "ready" or draft.positions != (1,) or not cart_stream._eligible(draft.message):
            return message
        wire = dispatch_response._snapshot(draft.message)[0]
        length, _, cached = self._prefix
        self._prefix = (length, cart_stream._digest([*history, wire]), cached)
        self.label_turn = self.observed
        self.position = 1
        return draft.message
