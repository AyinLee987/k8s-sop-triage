"""Opt-in read-only previews at the existing choice boundary, one observer per investigation."""

from __future__ import annotations

from triage import cart_stream, decision_observer, decision_previews, dispatch_response


class PreviewObserver(decision_observer.DecisionObserver):
    """Read alert immediately after choose. The host supplies its initial question on the last call.

    Never retains the question, edited text or arguments. The first eligible tool preview
    does not consume the final-answer review. No callback, approval or retry is triggered.
    """

    def __init__(self, messages, *, scope="fields", **options):
        super().__init__(messages, **options)
        self._scope = scope if type(scope) is str and scope in decision_previews.SCOPES else None
        self.active = self.active and self._scope is not None
        self._offered = False
        self.alert = None
        self.wording_hint_only = False

    def inspect_choices(self, response):
        self.alert = None
        self.wording_hint_only = False
        super().inspect_choices(response)

    def choose(self, history, message, *, compacted, tools, prompt=None):
        self.alert = None
        self.wording_hint_only = False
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
                _, self.alert = decision_previews._answer(prefix, prompt, note)
                self.wording_hint_only = bool(note.get("symptom_check") and self.alert is None)
        except Exception:  # noqa: BLE001 - never interrupt the provider or publish a partial result
            self.alert = self.latest = None
            self.active = self.wording_hint_only = False
        return selected
