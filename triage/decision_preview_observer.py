"""Opt-in read-only previews at the existing choice boundary, one observer per investigation."""

from __future__ import annotations

from triage import cart_stream, decision_observer, decision_previews, dispatch_response


class PreviewObserver(decision_observer.DecisionObserver):
    """Read alert immediately after choose. The host supplies its initial question on the last call.

    Never retains the question, edited text or arguments. The first eligible tool preview
    does not consume the final-answer review. No callback, approval or retry is triggered.
    """

    def __init__(self, messages, *, scope="fields", evidence=False, **options):
        super().__init__(messages, **options)
        self._scope = scope if type(scope) is str and scope in decision_previews.SCOPES else None
        self.active = self.active and self._scope is not None and type(evidence) is bool
        self._evidence = evidence is True
        self._offered = False
        self._clear_preview()

    def _clear_preview(self):
        self.scope_location = None
        self.sample_check = None
        self.payment_check = None
        self.interval_check = None
        self.catalog_check = None
        self.checkout_check = None
        self.probe_check = None
        self.currency_pair_check = None
        self.cart_write_check = None
        self.restart_check = None
        self.locust_check = None
        self.alert = None
        self.wording_hint_only = False

    def inspect_choices(self, response):
        self._clear_preview()
        super().inspect_choices(response)

    def choose(self, history, message, *, compacted, tools, prompt=None):
        self._clear_preview()
        expected = self._expected
        selected = super().choose(history, message, compacted=compacted, tools=tools)
        note = self.latest
        if not note:
            return selected
        try:
            tool = note["state"] == "tools"
            if tool and (self._offered or self._scope == "answer" or note["candidate"]["state"] != "candidate"):
                return selected
            # Reconfirm the same original provider choice, including a folded multi-call batch.
            wire = dispatch_response._snapshot(message)[0]
            if selected is not message or cart_stream._digest([wire]) != expected:
                raise ValueError("changed choice")
            prefix = [*history, wire]
            if tool:
                offer = decision_previews._tool(prefix, note)
                if self._scope == "all" or decision_previews._isolated(offer):
                    self.alert = offer
                    self._offered = True
            else:
                facts, self.alert = decision_previews._answer(prefix, prompt, note, evidence=self._evidence)
                self.sample_check = facts.get("sample_check")
                self.payment_check = facts.get("payment_check")
                self.interval_check = facts.get("interval_check")
                self.catalog_check = facts.get("catalog_check")
                self.checkout_check = facts.get("checkout_check")
                self.probe_check = facts.get("probe_check")
                self.currency_pair_check = facts.get("currency_pair_check")
                self.cart_write_check = facts.get("cart_write_check")
                self.restart_check = facts.get("restart_check")
                self.locust_check = facts.get("locust_check")
                symptom = note.get("symptom_check")
                self.wording_hint_only = bool(symptom and self.alert is None)
                if symptom and (self._evidence or self.wording_hint_only):
                    self.scope_location = decision_previews._scope_location(symptom)
        except Exception:  # noqa: BLE001 - never interrupt the provider or publish a partial result
            self._clear_preview()
            self.latest = None
            self.active = False
        return selected
