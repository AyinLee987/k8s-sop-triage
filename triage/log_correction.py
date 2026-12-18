"""Optional single-quote-pair log correction in a fresh unsigned Holmes stream.

The host owns dispatch and approvals. Do not send an extra request, retry a
refusal, change a follow-up, or use an earlier page to fill a later gap.
"""

from __future__ import annotations

from triage import (
    cart_stream,
    decision_observer,
    dispatch_response,
    dispatch_review,
    log_arguments,
    log_claim,
    log_recheck,
    log_retry,
    query_review,
    tool_coach,
)


def _receipt(history, adoption):
    """Only the immediately following completed batch may supply this receipt."""
    for pos, request, reply in tool_coach._arrivals(history):
        if pos["turn"] != adoption["turn"] or pos["issued"] != adoption["issued"]:
            continue
        fn = request["function"]
        params = query_review._object(fn["arguments"])
        if fn["name"] == log_retry.TOOL and log_arguments._scope(params):
            return log_recheck._observation(request, reply, params)
    return {"state": "unverified"}


def _position(event, arguments, *, batch):
    """Shared wire checks. A live correction also needs a verified, fresh SDK stream."""
    if (
        not event
        or event.get("state") != "candidate"
        or event["kind"] != "quote_log"
        or event["sibling_notices"] != 0
        or (len(arguments) != 1 and not batch)
    ):
        return None
    position = event["position"]
    if type(position) is not int or not 1 <= position <= len(arguments):
        return None
    if any(query_review._object(raw) is None for index, raw in enumerate(arguments, 1) if index != position):
        return None
    return position


class LogCorrection(decision_observer.DecisionObserver):
    """Observe by default. Allow one isolated log edit in a singleton or, explicitly, a batch."""

    def __init__(self, messages, *, policy=None, **options):
        super().__init__(messages, **options)
        self._batch = type(policy) is str and policy == "quote_log_batch"
        self._enabled = self._batch or (type(policy) is str and policy == "quote_log")
        self.adopted = None
        self.evidence = None
        self._warned_turn = None
        self._selected_log = None

    def completed_log_evidence(self, history, *, compacted):
        """Detached evidence for the edit just dispatched. Discard on the next turn.

        A missing witness cannot establish absence, recovery or cause. Never
        use this as permission to issue, suppress or retry a request.
        """
        if not self._selected_log or self._selected_log[0] != self.observed:
            return None
        source = self._selected_log[1]
        return self._completed(
            history, compacted, lambda prefix: log_claim._completed_source(prefix, source=source)
        )

    def before_completion(self, history, *, compacted):
        """One detached advisory after the full batch, before the next model call.

        No message is sent or edited. A host can present the advice separately
        from canonical messages, which must remain intact for response checks.
        """
        try:
            if (
                compacted is not False
                or not self.active
                or self._pending is not None
                or not self.adopted
                or self.observed <= self.adopted["turn"]
                or self.observed == self._warned_turn
                or not self._continuous(history)
            ):
                return None
            note = log_recheck.completed_gap(history, source=self.adopted["issued"])
            if not note or note["last"][0]["turn"] != self.observed:
                return None
            self._warned_turn = self.observed
            return note
        except Exception:  # noqa: BLE001 - never expose or interrupt a private investigation
            return None

    def _observe(self, history, message):
        super()._observe(history, message)
        if not self.latest or not self.adopted:
            return
        if self.adopted["receipt"] == "awaiting":
            receipt = _receipt(history, self.adopted)
            self.adopted = {**self.adopted, "receipt": receipt["state"]}
            if receipt["state"] in ("empty", "nonempty"):
                self.evidence = receipt
        wire = dispatch_response._snapshot(message)[0]
        note = log_recheck.review([*history, wire], source=self.adopted["issued"])
        if note:
            self.latest["log_recheck"] = note
        if self.latest["state"] == "answer":
            claim = log_claim.review([*history, wire], source=self.adopted["issued"])
            if claim:
                self.latest["log_claim"] = claim

    def _select(self, history, message, tools):
        super()._select(history, message, tools)
        event = (self.latest or {}).get("candidate")
        if not self.active or not self._enabled or self.adopted is not None:
            return message
        position = _position(event, [call.function.arguments for call in message.tool_calls], batch=self._batch)
        if position is None:
            return message
        draft = dispatch_response.prepare(history, message, projections_only=False)
        if draft.state != "ready" or draft.positions != (position,) or not cart_stream._eligible(draft.message):
            return message
        wire = dispatch_response._snapshot(draft.message)[0]
        after = dispatch_review.plan([*history, wire], static_checks=True)
        if after.state != "ready" or after.items or after.turn != self.observed:
            return message
        issued = position + sum(len(m.get("tool_calls") or ()) for m in history)
        length, _, cached = self._prefix
        self._prefix = length, cart_stream._digest([*history, wire]), cached
        self.position = position
        self._selected_log = self.observed, issued
        self.adopted = {
            "turn": self.observed,
            "issued": issued,
            "position": position,
            "kind": "quote_log",
            "receipt": "awaiting",
        }
        return draft.message
