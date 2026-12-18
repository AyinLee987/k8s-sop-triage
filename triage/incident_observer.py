"""Optional, local second opinion at the final verified Holmes choice only."""

from __future__ import annotations

from triage import cart_stream, decision_observer, dispatch_response, incident_revision
from triage.redecision import digest


class IncidentObserver(decision_observer.DecisionObserver):
    """Use one instance per fresh stream. Read before the host appends the answer.

    Keeps only a commitment to the selected turn. The host owns the immutable
    input, private packet and reader's response. Neither method sends anything.
    """

    def __init__(self, messages, **options):
        super().__init__(messages, **options)
        self._clear()

    def _clear(self):
        self._terminal = self._issued = None

    def inspect_choices(self, response):
        self._clear()
        super().inspect_choices(response)

    def choose(self, history, message, *, compacted, tools):
        self._clear()
        expected = self._expected
        selected = super().choose(history, message, compacted=compacted, tools=tools)
        try:
            note = self.latest
            if (
                selected is message
                and note
                and note["state"] == "answer"
                and note.get("symptom_check", {}).get("source", {}).get("kind")
                == "card_rejection"
            ):
                wire = dispatch_response._snapshot(message)[0]
                if cart_stream._digest([wire]) == expected:
                    self._terminal = digest([history, wire])
        except Exception:  # noqa: BLE001 - never disrupt the host completion
            self._terminal = None
        return selected

    def _read(self, history, message, *, prompt, compacted, response=None):
        if not self._terminal:
            return None
        try:
            if (
                compacted is False
                and type(history) is list
                and cart_stream._eligible(message)
            ):
                wire = dispatch_response._snapshot(message)[0]
                if digest([history, wire]) == self._terminal:
                    if response is None:
                        return incident_revision.prepare(
                            history, wire, prompt=prompt, compacted=compacted
                        )
                    return incident_revision.preview(
                        history, wire, response, prompt=prompt, compacted=compacted
                    )
        except Exception:  # noqa: BLE001 - never emit private SDK errors
            self._clear()
            return None
        self._clear()
        return None

    def packet(self, history, message, *, prompt, compacted):
        """Return the current, private input only. No review on unsupported turns."""
        packet = self._read(history, message, prompt=prompt, compacted=compacted)
        if not packet or (self._issued and self._issued != packet["binding"]):
            self._clear()
            return None
        self._issued = packet["binding"]
        return packet

    def proposal(self, history, message, response, *, prompt, compacted):
        """An explicit reader decision consumes this offer even when it is invalid."""
        try:
            if (
                self._issued
                and type(response) is dict
                and type(response.get("binding")) is str
                and response["binding"] == self._issued
            ):
                return self._read(
                    history,
                    message,
                    prompt=prompt,
                    compacted=compacted,
                    response=response,
                )
        finally:
            self._clear()
        return None
