"""A single tool notice at verified Holmes choices and complete original replies."""

from __future__ import annotations

from triage import cart_stream, dispatch_response, drift_first_notice
from triage.decision_observer import DecisionObserver


class NoticeObserver(DecisionObserver):
    """Opt in once per fresh loop. No substitutions, writes or extra requests.

    Inspect before folding choices. Call take_choice_notice() immediately after
    choose(), and call after_replies() before preparing the next model input.
    Only state 'first' is timely. A missed 'first' is never reissued.
    """

    def __init__(self, messages, **options):
        super().__init__(messages, **options)
        self._cursor = drift_first_notice.Cursor()
        self._choice_notice = None
        self._initial = None
        if self.active:
            try:
                rows = messages or []
                self._initial = (
                    cart_stream._digest(rows),
                    tuple((i, m["token_count"]) for i, m in enumerate(rows) if "token_count" in m),
                )
            except Exception:  # noqa: BLE001 - invalid initial data disables observation
                self.active = False

    def _continuous(self, history):
        if not super()._continuous(history):
            return False
        if self._prefix is not None:
            return True
        digest, counts = self._initial
        return cart_stream._digest(history) == digest and all(
            history[i].get("token_count") == n for i, n in counts
        )

    def take_choice_notice(self):
        """Consume the latest choice result at most once, before any reply check."""
        result, self._choice_notice = self._choice_notice, None
        return result

    def inspect_choices(self, response):
        self._choice_notice = None
        super().inspect_choices(response)

    def choose(self, history, message, *, compacted, tools):
        self._choice_notice = None
        expected = self._expected
        selected = super().choose(history, message, compacted=compacted, tools=tools)
        if self.latest is None:
            return selected
        try:
            wire = dispatch_response._snapshot(message)[0]
            if selected is message and cart_stream._digest([wire]) == expected:
                self._choice_notice = self._cursor.review([*history, wire], compacted=compacted)
                if self._choice_notice["state"] != "unverified":
                    return selected
        except Exception:  # noqa: BLE001 - a reader must not interrupt delivery
            self._choice_notice = None
        self.active = False
        return selected

    def after_replies(self, history, *, compacted):
        """Inspect the original history after a batch. Never return a replacement prompt."""
        self._choice_notice = None
        try:
            if (
                self.active
                and self.observed
                and self._pending is None
                and compacted is False
                and self._continuous(history)
            ):
                return self._cursor.review(history, compacted=compacted)
            return {"state": "unverified"}
        except Exception:  # noqa: BLE001 - do not expose data from the invocation
            return {"state": "unverified"}
