"""Opt-in, per-invocation observer at the pinned Holmes choice and append boundaries.

No tool selection, changes, I/O or durable state. The caller may read latest
immediately after choose. Never use one instance across investigations.
"""

from __future__ import annotations

from triage import (
    cart_stream,
    decision_pair,
    decision_review,
    dispatch_response,
    incident_scope,
    log_selection,
    monitor_log_scope,
    monitor_population,
)


class DecisionObserver(cart_stream._StreamGuard):
    """Observe original unsigned turns and a single normally stopped answer."""

    _require_choices = True

    def __init__(self, messages, **options):
        super().__init__(messages, **options)
        self.observed = 0
        self.latest = None
        self._expected = None

    def _completed(self, history, compacted, reader):
        """Only inspect replies to the actual, unchanged batch before the next choice."""
        try:
            if (
                compacted is not False
                or not self.active
                or self._pending is not None
                or not self.observed
                or not self._continuous(history)
            ):
                return None
            note = reader(history)
            if note and note["through_turn"] == self.observed:
                return note
        except Exception:  # noqa: BLE001 - never interfere with a private investigation
            return None
        return None

    def monitor_scope(self, history, *, compacted):
        """Optional current snapshot before completion. Replace the previous display even on None."""
        return self._completed(history, compacted, monitor_log_scope.review)

    def population_scope(self, history, *, compacted):
        """Check the current business request counts and duration ranks, including earlier replies."""
        return self._completed(history, compacted, monitor_population.review)

    def incident_scope(self, history, *, compacted):
        """Check a refusal against the original latency complaint before the next choice."""
        return self._completed(history, compacted, incident_scope.review)

    def paired_issues(self, history, *, compacted):
        """Show only the current batch. Never use this display to authorize a retry."""
        note = self._completed(history, compacted, decision_pair.inspect)
        return note if note and note.get("matches") else None

    def log_exclusions(self, history, *, compacted):
        """Return measured removals only for the actual, uncompressed last batch."""
        note = self._completed(history, compacted, log_selection.inspect)
        return note if note and note.get("notices") else None

    def inspect_choices(self, response):
        self.latest = None
        self._expected = None
        super().inspect_choices(response)
        if not self.active:
            return
        try:
            choices = response.choices
            views = []
            for i, choice in enumerate(choices):
                node = choice.message
                if type(choice.index) is not int or choice.index != i:
                    raise ValueError("ambiguous order")
                if node.tool_calls:
                    if choice.finish_reason != "tool_calls":
                        raise ValueError("incomplete tool batch")
                elif choice.finish_reason != "stop" or len(choices) != 1:
                    raise ValueError("ambiguous answer")
                views.append(dispatch_response._snapshot(node)[0])
            merged = views[0]
            if len(views) > 1:
                merged["tool_calls"] = [row for view in views for row in view["tool_calls"]]
                content = "".join(view.get("content") or "" for view in views)
                if content:
                    merged["content"] = content
                else:
                    merged.pop("content", None)
            self._expected = cart_stream._digest([merged])
        except Exception:  # noqa: BLE001 - observation must never interrupt a provider response
            self.active = False

    def _observe(self, history, message):
        wire = dispatch_response._snapshot(message)[0]
        if cart_stream._digest([wire]) != self._expected:
            self.active = False
            return
        note = decision_review.review([*history, wire])
        if note.get("turn") != self.observed + 1:
            self.active = False
            return
        self.observed += 1
        self.latest = note

    def _select(self, history, message, tools):
        names = [t.get("function", {}).get("name") for t in tools]
        if any(names.count(c.function.name) != 1 for c in message.tool_calls):
            self.active = False
            return message
        self._observe(history, message)
        return message

    def choose(self, history, message, *, compacted, tools):
        self.latest = None
        if not self.active:
            return message
        try:
            if message.tool_calls:
                return super().choose(history, message, compacted=compacted, tools=tools)
            # Upstream permits a final response without an advertised tool set.
            # A missing choice inspection or a shortened history still disqualifies it.
            self.active = False
            if (
                compacted is False
                and self._continuous(history)
                and cart_stream._eligible(message)
                and self._pending == cart_stream._calls_digest([])
            ):
                self._observe(history, message)
        except Exception:  # noqa: BLE001 - preserve the original reply and suppress private errors
            self.active = False
        finally:
            self._pending = None
            self._expected = None
        return message
