"""Opt-in selection for a fresh, unsigned, host-versioned Deployment investigation."""

from __future__ import annotations

from triage import cart_stream, dispatch_response, dispatch_review


class DeploymentStream(cart_stream._StreamGuard):
    """One version-specific edit at most. The host inspects each original choice first."""

    _require_choices = True

    def __init__(self, messages, *, jq_version, **kwargs):
        super().__init__(messages, **kwargs)
        # Never retain guessed, untrusted or unrecognized build strings.
        self._version = jq_version if type(jq_version) is str and jq_version in ("jq-1.6", "jq-1.7.1") else None
        self.active = self.active and self._version is not None

    def _select(self, history, message, tools):
        if sum(t.get("function", {}).get("name") == dispatch_review._JQ for t in tools) != 1:
            return message
        result = dispatch_response.prepare_deployment(history, message, jq_version=self._version)
        if result.state == "invalid":
            self.active = False
        elif result.state == "ready" and result.positions == (1,):
            self.active = False
            self.position = 1
            return result.message
        return message
