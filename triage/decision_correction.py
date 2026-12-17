"""Opt-in field-only variant of the local decision observer for a fresh unsigned stream.

At most one prepared response can replace its original before history append.
Never change an approval, add a request, retry or invoke any tool here.
"""

from __future__ import annotations

from triage import (
    caller_comparison,
    cart_stream,
    decision_observer,
    dispatch_budget,
    dispatch_response,
    dispatch_review,
    field_evidence,
    field_recheck,
    port_recheck,
    query_arguments,
    query_review,
    service_recovery,
    tool_coach,
    turn_replay,
)


def _receipt(history, adoption):
    # The selected assistant prefix has already been checked byte-for-byte
    # after normalizing the host token cache. Only use its immediate receipts.
    for pos, req, reply in tool_coach._arrivals(history):
        if pos["turn"] != adoption["turn"] or pos["issued"] != adoption["issued"]:
            continue
        if not query_arguments._plain(req, reply) or not query_arguments._unambiguous(req, reply):
            return "unverified", None
        fn = req["function"]
        name = fn["name"]
        params = query_review._object(fn["arguments"])
        status, body = turn_replay.visible_body(params, reply, name)
        if status != "verified":
            return "unverified", None
        data = query_review._object(body)
        tool = query_review.TOOLS[name]
        params = field_evidence._visible_params(tool, params, data)
        result = query_review._classify(tool, params, data)
        if result == "nonempty":
            if adoption["kind"] == "service_label":
                # Only the joint Service/EndpointSlice check can attest this projection.
                return result, None
            return result, field_evidence._coverage(adoption["kind"], req, params, data)
        if result == "empty":
            return result, None
        return ("unverified" if result == "unknown" else "diagnostic"), None
    return "unverified", None


class FieldCorrection(decision_observer.DecisionObserver):
    """Default to observation. Only a trusted host may opt in with caller or fields."""

    def __init__(self, messages, *, policy=None, **options):
        super().__init__(messages, **options)
        self.adopted = None
        self.evidence = None
        self.comparison = None
        self.port_context = None
        self._allowed = (
            dispatch_budget.POLICIES[policy]
            if type(policy) is str and policy in ("fields", "caller")
            else frozenset()
        )

    def service_check(self, history, *, compacted):
        """Optional comparison immediately after the adopted address read. Replace any earlier note."""
        return self._completed(history, compacted, self._service_check)

    def _service_check(self, history):
        if not self.adopted or self.adopted["kind"] != "address_field" or self.adopted["receipt"] != "awaiting":
            return None
        receipt, _ = _receipt(history, self.adopted)
        return service_recovery._check(history, self.adopted, receipt)

    def _observe(self, history, message):
        super()._observe(history, message)
        if self.latest and self.adopted and self.adopted["receipt"] == "awaiting":
            receipt, self.evidence = _receipt(history, self.adopted)
            self.adopted = {**self.adopted, "receipt": receipt}
            if self.adopted["kind"] == "caller_ports" and receipt == "nonempty":
                self.comparison = caller_comparison.compare(history, issued=self.adopted["issued"])
        if self.latest and self.adopted:
            wire = dispatch_response._snapshot(message)[0]
            note = field_recheck.review(
                [*history, wire], source=self.adopted["issued"], kind=self.adopted["kind"]
            )
            if note:
                self.latest["recheck"] = note
            if self.comparison is not None:
                refresh = port_recheck.review([*history, wire], issued=self.adopted["issued"])
                if refresh:
                    self.latest["port_recheck"] = refresh

    def _select(self, history, message, tools):
        super()._select(history, message, tools)
        event = (self.latest or {}).get("candidate")
        if (
            not self.active
            or self.adopted is not None
            or not event
            or event.get("state") != "candidate"
            or event["kind"] not in self._allowed
            or event["sibling_notices"] != 0
        ):
            return message
        if event["kind"] == "caller_ports":
            draft = dispatch_response.prepare_cart(history, message, target_only=True)
        else:
            draft = dispatch_response.prepare(history, message, projections_only=True)
        if (
            draft.state != "ready"
            or draft.positions != (event["position"],)
            or not cart_stream._eligible(draft.message)
        ):
            return message
        wire = dispatch_response._snapshot(draft.message)[0]
        after = dispatch_review.plan([*history, wire], static_checks=True)
        if after.state != "ready" or after.turn != self.observed or after.items:
            return message
        position = event["position"]
        issued = sum(len(m.get("tool_calls") or ()) for m in history) + position
        length, _, cached = self._prefix
        digest = cart_stream._digest([*history, wire])
        self._prefix = (length, digest, cached)
        self.position = position
        self.adopted = {
            "turn": self.observed,
            "issued": issued,
            "position": position,
            "kind": event["kind"],
            "receipt": "awaiting",
        }
        if event["kind"] == "caller_ports":
            self.port_context = caller_comparison.context([*history, wire], issued=issued)
        return draft.message
