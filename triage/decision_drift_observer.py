"""Opt-in drift checks at the existing Holmes choice boundary. No I/O or dispatch."""

from __future__ import annotations

from copy import deepcopy

from triage import (
    cart_stream,
    decision_cart_counts,
    decision_columns,
    decision_drift,
    decision_observer,
    dispatch_response,
    dispatch_review,
    drift_container_followup,
    drift_endpoint_followup,
    drift_log_followup,
    drift_metadata_followup,
    drift_prompt,
    holmes_io,
)


def _valid_counters(history):
    return all("token_count" not in m or holmes_io.valid_counter(m["token_count"]) for m in history)


def _needs_verification(step):
    # Endpoint lookups have draft checks. Valid container indices need a
    # separate check on the outgoing request. Projection changes describe gaps.
    # Unknown checks still take the full path.
    return bool(
        step["events"]
        or step["syntax"]
        or step.keys() - {"column_losses", "endpoint_changes"} != {"turn", "events", "syntax", "gaps"}
    )


class DriftObserver(decision_observer.DecisionObserver):
    """Use one instance per fresh investigation and read current and first after choose.

    A new inspection hides both displays until the merged choice is verified.
    An invalid boundary ends observation, leaving the original response untouched.
    """

    def __init__(self, messages, *, compare_windows=False, check_answer=False, check_clocks=False, **options):
        super().__init__(messages, **options)
        self._compare_windows = compare_windows is True
        self._check_answer = check_answer is True
        self._check_clocks = check_clocks is True
        self._clock_checks = None
        self._answer_checks = None
        self.current = None
        self._first = []
        self._first_issue = []
        self._first_with_time = []
        self._first_action = []
        self._first_verified = []
        self._read_batch = None
        self._may_have_feedback = False
        self._preview_open = False

    def _capture_answer(self, prefix, step):
        # Keep optional failures local. Read before returning the selected
        # message, never from a later, mutable display or reconstructed history.
        try:
            from triage import drift_answer

            if drift_prompt._clean(prefix) and drift_prompt._plain_replies(prefix):
                self._answer_checks = drift_answer._checks(prefix, step)
        except Exception:  # noqa: BLE001 - no changes to delivery or earlier findings
            self._answer_checks = None

    @property
    def answer_checks(self):
        """With check_answer=True, read after the single verified final choice.

        The observer is already closed at this point. This detached display
        never reopens a preview or permits any edits to the selected answer.
        """
        return deepcopy(self._answer_checks)

    def _capture_clocks(self, prefix):
        try:
            from triage import decision_clocks

            if drift_prompt._clean(prefix) and drift_prompt._plain_replies(prefix):
                self._clock_checks = decision_clocks._review(prefix)
        except Exception:  # noqa: BLE001 - no change to the selected answer or other displays
            self._clock_checks = None

    @property
    def clock_checks(self):
        """With check_clocks=True, read once the selected final answer closes the observer.

        These are candidate log lines by issue order, never evidence of
        request identity, intent, correctness or permission to edit.
        """
        return deepcopy(self._clock_checks)

    @property
    def first_verified(self):
        """Earliest substantiated actions as of the most recent verified choice."""
        return deepcopy(self._first_verified) if self.current is not None else []

    @property
    def first_action(self):
        """Earliest tied draft findings across all supported checks."""
        return deepcopy(self._first_action) if self.current is not None else []

    @property
    def first_with_time(self):
        """Earliest tied actions, including a literal null in a log timestamp."""
        return deepcopy(self._first_with_time) if self.current is not None else []

    @property
    def first_issue(self):
        """First known malformed arguments or contradiction, before any future receipt."""
        return deepcopy(self._first_issue) if self.current is not None else []

    @property
    def first(self):
        """Return all tied events from the first affected turn, isolated from consumers."""
        return deepcopy(self._first) if self.current is not None else []

    def _continuous(self, history):
        if not super()._continuous(history):
            return False
        if self._read_batch is None:
            return True
        if not _valid_counters(history):
            return False
        digest, cached = self._read_batch
        # The parent checks the prefix through the chosen request. Retain
        # the actual receipt order too: a self-review can cite delivery rank.
        return cart_stream._digest(history[self._prefix[0] :]) == digest and all(
            history[i].get("token_count") == n for i, n in cached
        )

    def _completed(self, history, compacted, reader):
        # Even a rejected receipt read must not re-open an old choice.
        self._preview_open = False
        note = super()._completed(history, compacted, reader)
        # The two inherited filters hide empty results. In contrast a
        # first_verified=[] display is meaningful evidence about the batch.
        if (
            not note
            or note.get("state") == "not_checked"
            or ("matches" in note and not note["matches"])
            or ("notices" in note and not note["notices"])
        ):
            return note
        try:
            start = self._prefix[0]
            if self._read_batch is None:
                # No partial read or temporary model copy may supply the
                # reference for future reads. Earlier turns are already sealed.
                dispatch_review._inventory(history[start - 1 :], complete=True)
                if not _valid_counters(history) or not drift_prompt._clean(history[start:]):
                    return None
                digest = cart_stream._digest(history[start:])
            else:
                digest, _ = self._read_batch
            cached = tuple((i, m["token_count"]) for i, m in enumerate(history) if "token_count" in m)
            self._read_batch = digest, cached
        except Exception:  # noqa: BLE001 - refuse this read without resetting a good reference
            return None
        return note

    def _selected_prefix(self, history, message, compacted):
        """Confirm the exact selected history and SDK message before append."""
        try:
            if (
                compacted is not False
                or not self.active
                or self._pending is not None
                or self._prefix is None
                or not self._preview_open
                or self.current is None
                or type(history) is not list
            ):
                return None
            length, expected, cached = self._prefix
            if len(history) + 1 != length or not cart_stream._eligible(message):
                return None
            wire = dispatch_response._snapshot(message)[0]
            prefix = [*history, wire]
            # The choice digest is consumed by choose(). The sealed prefix
            # already covers the selected message as well as its entire history.
            cache = tuple((i, m["token_count"]) for i, m in enumerate(history) if "token_count" in m)
            if cart_stream._digest(prefix) != expected or cache != cached:
                return None
            return prefix
        except Exception:  # noqa: BLE001 - an invalid preview never interrupts delivery
            return None

    def repeated_filter_conflicts(self, history, message, *, compacted):
        """Read after choose and before append. Identical contradictory filters
        may affect other Pods. No conclusion about the logs or the author's intent.
        """
        from triage import drift_filter_repeats

        try:
            prefix = self._selected_prefix(history, message, compacted)
            if prefix is None:
                return None
            return drift_filter_repeats._latest(prefix, self.observed)
        except Exception:  # noqa: BLE001 - optional read only
            return None

    def first_request_changes(self, history, message, *, compacted):
        """Synchronously compare first same-target follow-ups before dispatch.

        Pass the selected message, before appending it. No match means only
        that the narrow check has no comparison for this batch. Never use this
        as authorization or as evidence of intent, execution or recovery.
        """
        from triage import drift_scope_changes

        try:
            prefix = self._selected_prefix(history, message, compacted)
            if prefix is None:
                return None
            return drift_scope_changes._latest(prefix, self._first_verified, self.observed)
        except Exception:  # noqa: BLE001 - no private input or change to delivery
            return None

    def preview_revision_table(self, history, message, *, issued, compacted):
        """Read synchronously just after choose, before append. Never send this proposal.

        A caller that never announces the replies can still replay the same
        input. This local check does not establish an external dispatch time.
        """
        from triage import drift_repair

        try:
            prefix = self._selected_prefix(history, message, compacted)
            if prefix is None or type(issued) is not int or issued < 1:
                return None
            return drift_repair.preview_revision_table(prefix, issued=issued, compacted=False)
        except Exception:  # noqa: BLE001 - an invalid preview never interrupts delivery
            return None

    def begin_self_review(self, history, *, compacted, sent, with_receipts=False):
        """Bind the first public self-report to the current completed batch.

        Supply the actual, detached review input including drift_self_review.question(),
        or None if the input was not captured. Returns a one-shot finish(body)
        callback, or None on an invalid boundary. Match question(with_receipts=True)
        with the same option here to check the receipt order. No model or tool actions.
        """
        from triage import drift_self_review

        result = self._completed(
            history, compacted, lambda rows: drift_self_review._begin(rows, sent, with_receipts=with_receipts)
        )
        return result["finish"] if result else None

    def begin_first_self_review(self, history, *, compacted, sent, request_id):
        """Check one invited report of the earliest tied tool problems, before a new choice.

        Supply the actual unannotated copy with drift_self_review.first_question()
        appended. Pass the host's unique request_id again on finish(body, request_id=...).
        No inference about unobserved problems, initiative, causality or repairs.
        """
        from triage import drift_self_review

        result = self._completed(
            history,
            compacted,
            lambda rows: drift_self_review._begin_first(rows, sent, self._first_verified, request_id),
        )
        return result["finish"] if result else None

    def prepare_batch_review(self, history, *, compacted, request_id):
        """Optional isolated check of this batch only. Never continue the investigation with this copy.

        No cut is offered on the opening batch, with older dependencies or at an
        invalid boundary. Bind the actual copy before the next decision. No tools,
        automatic dispatch or conclusion about which batch first went wrong.
        """
        from triage import drift_batch_review

        return self._completed(
            history, compacted, lambda rows: drift_batch_review._prepare(self, rows, request_id)
        )

    def prepare_first_log_review(self, history, *, compacted, request_id):
        """Prepare a separate first-issue review with older verified log pages omitted.

        Returns None when unavailable. Use messages only in an independent copy.
        Measure the budget on a second copy if counting writes token caches.
        Bind the exact sent copy to the same original history before the next choice.
        Never feed this view to the investigation or a business diagnosis.
        """
        from triage import drift_review_logs

        return self._completed(
            history,
            compacted,
            lambda rows: drift_review_logs._prepare(self, rows, self._first_verified, request_id),
        )

    def cart_count_checks(self, history, *, compacted):
        """Show only fresh cross-query count cautions, never a verified error or a retry decision."""
        return self._completed(history, compacted, decision_cart_counts.review)

    def log_citation_checks(self, history, *, compacted, draft):
        """Compare an externally supplied Pod table with this completed batch.

        Numeric correspondence only. The host owns the draft and its binding
        to this investigation and must supply the original replies. Compares
        the current payload, without authenticating its provenance or the draft.
        """
        from triage import decision_log_citations

        return self._completed(history, compacted, lambda rows: decision_log_citations.review(rows, draft))

    def log_column_checks(self, history, *, compacted, draft, contract):
        """Compare the supplied first table to explicit per-column ticket requirements.

        The host owns the original draft, the task and their association with
        this completed batch. No correction or change to first-tool findings.
        """
        from triage import decision_log_columns

        return self._completed(
            history, compacted, lambda rows: decision_log_columns.review(rows, draft, contract)
        )

    def log_limit_checks(self, history, *, compacted, budget=None):
        """Compare Matched and Display in this completed batch only.

        With a positive line budget, show only pages where the two counts
        fall on opposite sides of that cap. Absence does not mean over budget.
        """
        from triage import decision_log_limits

        return self._completed(
            history, compacted, lambda rows: decision_log_limits.review(rows, budget=budget)
        )

    def first_verified_after_replies(self, history, *, compacted):
        """Read the earliest tied tool findings after all replies, without waiting for another choice.

        None means the boundary could not be verified. An empty first_verified list
        means no supported finding yet. No changes to choice-time state or messages.
        """

        def read(rows):
            batch = drift_prompt.verified_batch(rows, compacted=False)
            turn = batch["turn"]
            prior = self._first_verified
            if prior and prior[0]["turn"] < turn:
                # The new receipts cannot change an earlier completed turn.
                first = [{"turn": v["turn"], **drift_prompt._tool_note(v, earlier=True)} for v in prior]
            else:
                # A receipt can add a tie. The batch includes its own draft findings.
                first = [{"turn": turn, **item} for item in batch["actions"]]
            return {"through_turn": turn, "replies": batch["replies"], "first_verified": first}

        return self._completed(history, compacted, read)

    def first_metadata_followup(self, history, *, compacted):
        """Read first jq attempts and first visible target values for the earliest metadata findings."""
        return self._completed(
            history, compacted, lambda rows: drift_metadata_followup.latest(rows, self._first_verified)
        )

    def first_container_followup(self, history, *, compacted):
        """Check new fields after a first-batch container index failure, without retrying."""

        def read(rows):
            turn, _ = drift_prompt._checked_history(rows)
            return {
                "through_turn": turn,
                "pages": drift_container_followup.latest(rows, self._first_verified, turn),
            }

        return self._completed(history, compacted, read)

    def first_endpoint_followup(self, history, *, compacted):
        """New single-page observations for earlier first-batch endpoint errors.

        Read after the real replies. None means an unverifiable boundary. An
        empty pages list does not rule out other ways of reaching a diagnosis.
        """
        return self._completed(
            history, compacted, lambda rows: drift_endpoint_followup._latest(rows, self._first_verified)[0]
        )

    def first_log_followup(self, history, *, compacted):
        """Inspect only newly displayed evidence after initial literal time errors."""

        def read(rows):
            turn, _ = drift_prompt._checked_history(rows)
            return {
                "through_turn": turn,
                "pages": drift_log_followup.latest(rows, self._first_verified, turn),
            }

        return self._completed(history, compacted, read)

    def next_verified_input(
        self,
        history,
        *,
        compacted,
        max_added_bytes,
        endpoint_followup=False,
        log_followup=False,
        metadata_followup=False,
        symptom_scope=False,
        repair_guidance=False,
        cart_counts=False,
        log_count_guide=False,
        log_display_guide=False,
    ):
        """Optional one-call copy for this batch only. Never persist it or pass it to choose.

        Supply the actual appended history, not a reconstructed dump with nulls
        reinserted. Only use with host-verified model headroom. None keeps the
        original input and does not certify that the batch was error-free.
        With endpoint_followup=True also show newly observed fields for
        earlier, confirmed EndpointSlice errors in the first affected batch.
        log_followup=True adds newly checked log pages after first-batch time errors.
        metadata_followup=True flags a nonempty ReplicaSet jq projection that omitted the original revision key.
        symptom_scope=True separates the first confirmed refusal from slow checkouts.
        repair_guidance=True adds field-preservation cautions after rechecking proposals.
        cart_counts=True separates the counters on two /cart reads with no verified shared input.
        log_count_guide=True defines Matched and Display on truncated pages.
        log_display_guide=True explains Showing all on verified complete displays.
        No tool authorization, replacement or additional model call is implied.
        """
        # This private flag can only suppress work. Never use the mutable
        # public display to authorize a note, even for the same batch.
        first = ()
        if endpoint_followup is True and drift_endpoint_followup._sources(
            self._first_verified, self.observed
        ):
            first = self._first_verified
        logs = ()
        if log_followup is True and any(
            row["kind"] == "literal_log_time" and row["turn"] < self.observed for row in self._first_verified
        ):
            logs = self._first_verified
        metadata = ()
        if metadata_followup is True and any(
            row["kind"] == "metadata_path" and row["turn"] < self.observed for row in self._first_verified
        ):
            metadata = self._first_verified
        cart = cart_counts is True and decision_cart_counts.possible(history)
        guide = log_count_guide is True and drift_prompt._log_batch(history)
        display = log_display_guide is True and drift_prompt._log_batch(history)
        if (
            not self._may_have_feedback
            and not first
            and not logs
            and not metadata
            and symptom_scope is not True
            and not cart
            and not guide
            and not display
        ):
            return None
        note = self._completed(
            history,
            compacted,
            lambda rows: drift_prompt._prepare(
                rows,
                max_added_bytes,
                verified=True,
                endpoint_first=first,
                log_first=logs,
                metadata_first=metadata,
                symptom_scope=symptom_scope is True,
                repair_guidance=repair_guidance is True,
                cart_counts=cart,
                log_count_guide=guide,
                log_display_guide=display,
            ),
        )
        return note["messages"] if note else None

    def next_log_input(self, history, *, compacted, max_added_bytes):
        """Optional detached prompt for one model call after all replies have arrived.

        None means use the original input. Only invoke with explicit host headroom.
        Byte limits do not certify tokenizer/context limits. Do not commit the copy,
        pass it to choose(), or use it for the next call. No tool is authorized here.
        """
        note = self._completed(history, compacted, lambda rows: drift_prompt._prepare(rows, max_added_bytes))
        return note["messages"] if note else None

    def inspect_choices(self, response):
        self._clock_checks = None
        self._answer_checks = None
        self._preview_open = False
        self._may_have_feedback = False
        self.current = None
        super().inspect_choices(response)
        if not self.active:
            self._first = []
            self._first_issue = []
            self._first_with_time = []

    def choose(self, history, message, *, compacted, tools):
        self._clock_checks = None
        self._answer_checks = None
        self._preview_open = False
        self._may_have_feedback = False
        self.current = None
        expected = self._expected
        selected = super().choose(history, message, compacted=compacted, tools=tools)
        # The parent either sealed the new prefix (including the prior
        # replies), or stopped observation and passed through the original.
        self._read_batch = None
        if self.latest is None:
            self._first = []
            self._first_issue = []
            self._first_with_time = []
            return selected
        try:
            # Reuse the review only for the exact inspected, folded message.
            wire = dispatch_response._snapshot(message)[0]
            if selected is not message or cart_stream._digest([wire]) != expected:
                raise ValueError("changed choice")
            prefix = [*history, wire]
            decision_drift._prefix(prefix, compacted)
            if self.latest["state"] not in ("tools", "answer"):
                raise ValueError("invalid review")
            step = decision_drift._classify(prefix, self.latest, compare_windows=self._compare_windows)
            if not self._first and step["events"]:
                self._first = deepcopy(step["events"])
            if not self._first_issue:
                self._first_issue = deepcopy(decision_drift.issues(step))
            if not self._first_with_time:
                self._first_with_time = deepcopy(decision_drift.issues_with_time(step))
            if not self._first_action:
                self._first_action = deepcopy(decision_drift.actions(step))
            self._first_verified = deepcopy(decision_drift._advance_verified(self._first_verified, step))
            self._may_have_feedback = _needs_verification(step) or any(
                decision_columns.container_candidate(req) for req in wire.get("tool_calls") or ()
            )
            self.current = step
            self._preview_open = self.active and step is not None and bool(message.tool_calls)
            if self._check_answer and self.latest["state"] == "answer":
                self._capture_answer(prefix, step)
            if self._check_clocks and self.latest["state"] == "answer":
                self._capture_clocks(prefix)
        except Exception:  # noqa: BLE001 - never interrupt delivery or retain a partial finding
            self.active = False
            self.latest = None
            self._first = []
            self._first_issue = []
            self._first_with_time = []
        return selected
