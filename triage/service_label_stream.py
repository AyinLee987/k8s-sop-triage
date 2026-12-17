"""Opt in to at most one label projection before a fresh, unsigned SDK history append."""

from __future__ import annotations

from triage import (
    cart_stream,
    decision_correction,
    decision_observer,
    dispatch_response,
    service_label_draft,
    service_recovery,
)


class ServiceLabelStream(decision_observer.DecisionObserver):
    """A new observer per investigation. A chosen label is not evidence of a response."""

    def __init__(self, messages, *, enabled=False, **options):
        super().__init__(messages, **options)
        self._enabled = enabled is True
        self.label_turn = None
        self._issued = None

    def service_check(self, history, *, compacted):
        """Show only the triggering Service and this adopted read before another choice."""
        return self._completed(history, compacted, self._service_check)

    def _service_check(self, history):
        if self.label_turn != self.observed:
            return None
        adoption = {"turn": self.label_turn, "issued": self._issued, "kind": "service_label"}
        receipt, _ = decision_correction._receipt(history, adoption)
        note = service_recovery._check(history, adoption, receipt)
        return {**note, "kind": "service_label", "since_turn": self.label_turn - 1}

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
        self._issued = 1 + sum(len(m.get("tool_calls") or ()) for m in history)
        self.label_turn = self.observed
        self.position = 1
        return draft.message
