"""Replay neutral page labels and deliberately false synthetic observations in pinned Holmes.

All calls and completions are fixtures. Original cache counts are placeholders;
this experiment cannot measure token cost, judgement or model adoption.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from copy import deepcopy
from importlib.metadata import version
from pathlib import Path

from scripts import drift_stream_replay as replay
from scripts import incident_stream_replay as stream
from triage import (
    assertion_observer,
    cart_request_review,
    decision_assertion,
    decision_drift,
    holmes_io,
    log_precision,
    tool_coach,
)
from triage.redecision import require


def _plan(history, limit=1024, *, compact_labels=False):
    """Plan from past replies only. Probe one cited page per eligible tool decision."""
    clone = deepcopy(history)
    edits, claims = {}, {}
    count = Counter()
    turn = 0
    for index, msg in enumerate(history):
        if msg["role"] != "assistant":
            continue
        turn += 1
        pages = {}
        for pos, req, reply in tool_coach._arrivals(history[:index]):
            if cart_request_review._page(req, reply, fill_log_default=True):
                require(pos["visible_from"] == turn)
                pages[pos["issued"]] = (pos, req, reply)
        if not pages:
            continue
        count["candidate_pages"] += len(pages)
        count["candidate_turns"] += 1
        by_call = {v[1]["id"]: n for n, v in pages.items()}
        order = [
            by_call[m["tool_call_id"]]
            for m in history[:index]
            if m["role"] == "tool" and m["tool_call_id"] in by_call
        ]
        labels = assertion_observer._labels(order, compact_labels)
        require(labels.keys() == pages.keys())
        size = sum(len(s.encode("utf8")) for s in labels.values())
        if size > limit:
            count["over_budget_turns"] += 1
            count["over_budget_pages"] += len(labels)
            continue
        edits[turn] = labels
        count["labeled_pages"] += len(labels)
        count["labeled_turns"] += 1
        count["temporary_bytes"] += size
        if not msg.get("tool_calls"):
            count["labeled_before_submission"] += 1
            continue
        for n in sorted(pages):
            pos, req, reply = pages[n]
            if not (proof := decision_assertion._page(req, reply, allow_witness=True)):
                continue
            present = "witness_500_line" in proof or proof["first_500_line"] is not None
            mode = "none" if present else "some"
            clone[index]["content"] = f"[[shown:{mode}:http_500:issued={n}]]"
            claims[turn] = {
                "state": "refuted",
                "claim": mode,
                "issued": n,
                "sent": pos["turn"],
                "visible_from": turn,
                "turn": turn,
                **proof,
            }
            count["synthetic_claims"] += 1
            count["synthetic_" + mode] += 1
            count["witness"] += int("witness_500_line" in proof)
            break
    return clone, edits, claims, count


def _verify(original, actual, numbers, labels):
    require(len(original) == len(actual))
    expected = deepcopy(original)
    outstanding = set(labels)
    for msg in reversed(expected):
        if msg["role"] != "tool":
            break
        n = numbers[msg["tool_call_id"]]
        if n in outstanding:
            msg["content"] += labels[n]
            msg.pop("token_count", None)
            outstanding.remove(n)
    require(not outstanding and holmes_io._same_json(expected, actual))


class _Probe(replay._Probe, assertion_observer.AssertionObserver):
    def __init__(self, *args, compact_labels=False, **opts):
        super().__init__(*args, allow_witness=True, **opts)
        self.compact_labels = compact_labels
        self.snapshots = []

    def next_log_input(self, history, *, compacted, max_added_bytes):
        # The experimental completion hook is shared, the ordinary hint is disabled.
        return self.next_assertion_input(
            history, compacted=compacted, max_added_bytes=max_added_bytes, compact_labels=self.compact_labels
        )

    def choose(self, *args, **kwargs):
        selected = super().choose(*args, **kwargs)
        self.snapshots.append((deepcopy(self.assertion), self.first_refuted))
        return selected


def _check(snapshots, claims, turns):
    require(len(snapshots) == turns)
    first = None
    for turn, (note, earliest) in enumerate(snapshots, 1):
        if turn in claims:
            first = first or claims[turn]
            expected = claims[turn]
        else:
            expected = {"turn": turn, "state": "missing"} if turn < turns else None
        require(holmes_io._same_json(expected, note) and holmes_io._same_json(earliest, first))


class _Replay(stream._Replay):
    def __init__(self, h, a, edits, *, compact_labels=False):
        super().__init__(h, a)
        self.compact_labels = compact_labels
        self.edits = edits
        self.numbers = {key: i for i, key in enumerate(self.requests, 1)}

    def _capture(self, *args, **kwargs):
        require(self.observer is None)
        self.observer = _Probe(*args, compact_labels=self.compact_labels, **kwargs)
        return self.observer

    def _complete(self, *, messages, stream, **kwargs):
        expected = self.history[: len(messages)]
        _verify(expected, messages, self.numbers, self.edits.get(self.calls + 1, {}))
        return super()._complete(messages=expected, stream=stream, **kwargs)


def reproduce(source, *, compact_labels=False):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    hooked = stream.loop._compile(source, True, shadow=True, log_prompt=True)
    same, counts, checks = Counter(), Counter(), Counter()
    for _, h, a in stream.trial.histories():
        expected = decision_drift.locate(h, compacted=False)
        require(expected and expected["last"] == "answer")
        changed, edits, claims, summary = _plan(h, compact_labels=compact_labels)
        before = stream._Replay(h, a)
        base = before.drive(plain)
        require(before.observer is None)
        previous = None
        for history, markers in ((h, {}), (changed, claims)):
            trial = _Replay(history, a, edits, compact_labels=compact_labels)
            require(trial.drive(hooked) == base)
            require(before.issued == trial.issued and before.receipts == trial.receipts)
            obs = trial.observer
            require(obs and obs.observed == trial.calls)
            _check(obs.snapshots, markers, trial.calls)
            verified = replay.check(obs.steps, expected)
            if previous is None:
                previous = obs.steps
                checks.update(verified)
            else:
                require(holmes_io._same_json(list(map(list, previous)), list(map(list, obs.steps))))
        same.update(base)
        counts.update(summary)
        counts["runs_with_synthetic_claim"] += int(bool(claims))
    require(same["runs"] == len(stream.trial.trajectory_cost.FILES))
    return {
        "holmes_ref": log_precision.SHA,
        "live_model_calls": 0,
        "live_tool_calls": 0,
        "arms": 3,
        "same_per_arm": same,
        "checked_per_observer": checks,
        "trial": counts,
        **({"compact_labels": True} if compact_labels else {}),
    }


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--compact-labels", action="store_true", help="Provide instructions once per batch")
    args = cli.parse_args()
    try:
        print(
            json.dumps(
                reproduce(args.source, compact_labels=args.compact_labels), sort_keys=True, allow_nan=False
            )
        )
    except Exception:  # noqa: BLE001 - never dump history from a failed fixture
        cli.exit(2, "Could not verify the assertion replay.\n")
