"""Compare timely first notices at one or two hooks in the pinned Holmes stream.

Frozen responses and simulated delivery. No model, tool, subscription or cluster requests.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import drift_single_notice as scoring
from scripts import incident_stream_replay as stream
from triage import decision_drift, drift_first_notice, log_precision
from triage.drift_notice_observer import NoticeObserver
from triage.redecision import require


class _Probe(NoticeObserver):
    def __init__(self, *args, clock, **options):
        super().__init__(*args, **options)
        self.clock = clock
        self.events = []
        self.chosen = 0

    def choose(self, history, message, *, compacted, tools):
        selected = super().choose(history, message, compacted=compacted, tools=tools)
        result = self.take_choice_notice()
        require(selected is message and result and self.position is None)
        require(self.take_choice_notice() is None)
        require(self.clock() == (self.observed, self.chosen, self.chosen, self.chosen))
        phase = "draft" if selected.tool_calls else "answer"
        self.events.append((self.observed, phase, result))
        self.chosen += len(selected.tool_calls or ())
        return selected

    def next_verified_input(self, messages, *, compacted, max_added_bytes):
        # The lab overlay invokes this immediately before parse_messages_tags.
        # Return None unconditionally so the provider receives the original input.
        require(compacted is False and max_added_bytes == 1024)
        require(self.clock() == (self.observed, self.chosen, self.chosen, self.chosen))
        if self.observed:
            require(sum(m["role"] == "tool" for m in messages) == self.chosen)
            note = self.after_replies(messages, compacted=compacted)
            self.events.append((self.observed, "reply", note))


class _Replay(stream._Replay):
    def __init__(self, *args):
        super().__init__(*args)
        self.executed = []

    def _invoke(self, *, tool_to_call, **kwargs):
        self.executed.append(tool_to_call.id)
        return super()._invoke(tool_to_call=tool_to_call, **kwargs)

    def _capture(self, *args, **kwargs):
        require(self.observer is None)
        self.observer = _Probe(
            *args,
            clock=lambda: (self.calls, len(self.issued), len(self.executed), len(self.receipts)),
            **kwargs,
        )
        return self.observer


def _check(events, rounds, reference, *, replies):
    """Check every location against the static reader, credit only an actual 'first'."""
    order = []
    for turn in range(1, rounds):
        order.append((turn, "draft"))
        if replies:
            order.append((turn, "reply"))
    order.append((rounds, "answer"))
    require([(t, phase) for t, phase, _ in events] == order)
    sent = None
    seen_prior = False
    require(reference["state"] in ("prior", "quiet"))
    for turn, phase, note in events:
        at = (turn, phase == "reply")
        expected = {"state": "quiet"}
        if reference["state"] == "prior":
            due = (reference["turn"], reference["phase"] == "reply")
            if at >= due:
                expected = {**reference, "state": "first" if at == due else "prior"}
        require(note == expected)
        if note["state"] == "first":
            require(sent is None and phase != "answer")
            sent = scoring.Notice(turn, frozenset(item["issued"] for item in note["items"]), phase)
        if note["state"] == "prior":
            seen_prior = True
    return sent, int(seen_prior and sent is None)


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    programs = [stream.loop._compile(source, False)] + [
        stream.loop._compile(source, True, shadow=True, verified_prompt=flag) for flag in (False, True)
    ]
    totals = Counter()
    outcomes = {"choice_only": Counter(), "both": Counter()}
    paired = Counter()
    for _, history, archive in stream.trial.histories():
        baseline, single, dual = [_Replay(history, archive) for _ in programs]
        counts = baseline.drive(programs[0])
        require(baseline.observer is None and baseline.executed == baseline.issued)
        for actor, program in zip((single, dual), programs[1:], strict=True):
            require(actor.drive(program) == counts)
            require(actor.calls == baseline.calls == actor.observer.observed)
            require(actor.executed == actor.issued == baseline.issued and actor.receipts == baseline.receipts)
        totals.update(counts)
        # No future response or saved reference is supplied to the detector.
        reference = drift_first_notice.review(history, compacted=False)
        report = decision_drift.locate(history, compacted=False)
        require(report and report["last"] == "answer")
        targets = [a for a in decision_drift.verified_actions(report) if a["issued"] is not None]
        target = scoring._first(scoring._positions(targets, baseline.calls), set())
        sent = []
        for name, actor in (("choice_only", single), ("both", dual)):
            events = actor.observer.events
            notice, missed = _check(events, baseline.calls, reference, replies=name == "both")
            sent.append(notice)
            row = outcomes[name]
            row[scoring._outcome(notice, target)] += 1
            row.update(
                checks=len(events),
                prior_only=missed,
                draft=bool(notice and notice.phase == "draft"),
                reply=bool(notice and notice.phase == "reply"),
            )
        old, new = sent
        if old is not None:
            require(old == new)
            paired["unchanged"] += 1
        elif new is not None:
            require(new.phase == "reply")
            paired["added"] += 1
        else:
            paired["neither"] += 1
    require((totals["runs"], totals["batches"], totals["tool_replies"]) == (24, 451, 898))
    require(outcomes["choice_only"]["checks"] == 475 and outcomes["both"]["checks"] == 926)
    return {
        "holmes_ref": log_precision.SHA,
        "per_arm": totals,
        "observed": outcomes,
        "paired": paired,
        "live_model_calls": 0,
        "live_tool_calls": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never emit any message, tool ID or raw exception
        parser.exit(2, "Unable to verify the frozen first-notice stream.\n")
