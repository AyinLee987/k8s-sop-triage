"""Check a one-completion revision note against the earlier archive-bound reader.

Only the pinned learning histories. All responses are frozen. Do not
interpret delivery as autonomous detection, retry, or a correct diagnosis.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import (
    drift_metadata_first,
)
from scripts import (
    drift_prompt_replay as baseline,
)
from scripts import (
    drift_stream_replay as replay,
)
from scripts import (
    incident_stream_replay as stream,
)
from triage import decision_drift, drift_prompt, holmes_io, log_precision
from triage import drift_metadata_followup as feedback
from triage.redecision import require


def _plan(sources):
    # Historical reference: the first same-resource request (including
    # tables). In this cohort all four omissions are eligible for the note.
    due = {}
    for source in sources:
        if source["resource"] != "replicasets":
            continue
        for p in source["peers"]:
            shape = p.get("projection", {})
            if p["state"] != "nonempty" or shape.get("target") != "not_projected":
                continue
            turn = p["visible_from"]
            require(p["tool"] == "jq" and turn == p["turn"] + 1 and turn not in due)
            require(source["visible_from"] <= p["turn"] and source["issued"] < p["issued"])
            due[turn] = {
                "issued": p["issued"],
                "prior_issued": source["issued"],
                "original_filter": source["table_filter"],
                "selected": shape["selected"],
                "changed_selectors": p["changed_selectors"],
            }
    return due


def _strip(original, actual, numbers, page):
    """Require the exact suffix on its own receipt. Other edits go to the existing verifier."""
    require(len(original) == len(actual))
    restored = list(actual)
    size = 0
    for i, (old, new) in enumerate(zip(original, actual, strict=True)):
        if old["role"] != "tool" or drift_prompt._REVISION not in str(new.get("content", "")):
            continue
        require(not size and page and old["name"] == "kubernetes_jq_query")
        require(numbers[old["tool_call_id"]] == page["issued"])
        suffix = "\n\n" + drift_prompt._REVISION + feedback.note(page)
        expected = {k: v for k, v in old.items() if k != "token_count"}
        expected["content"] += suffix
        require(holmes_io._same_json(new, expected))
        size = len(suffix.encode())
        restored[i] = old
    require(bool(size) == bool(page))
    return restored, size


class _Arm(baseline._Replay):
    def __init__(self, history, archive, report, due):
        super().__init__(history, archive, report, verified=True)
        self.due = due
        self.sizes = {}
        self.max_size = 0

    def _complete(self, *, messages, stream, **kwargs):
        turn = self.calls + 1
        restored, size = _strip(self.history[: len(messages)], messages, self.numbers, self.due.get(turn))
        if size:
            require(turn not in self.sizes)
            self.sizes[turn] = size
        response = super()._complete(messages=restored, stream=stream, **kwargs)
        if self.edits and self.edits[-1]["turn"] == turn:
            size += sum(e["added_bytes"] for e in self.edits[-1]["changes"])
        require(size <= 1024)
        self.max_size = max(size, self.max_size)
        return response


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    arms = [
        stream.loop._compile(source, True, shadow=True, verified_prompt=True, metadata_followup=flag)
        for flag in (False, True)
    ]
    totals = Counter()
    summary = Counter()
    sizes = []
    peak = 0
    for _, history, archive in stream.trial.histories():
        report = decision_drift.locate(history, compacted=False)
        sources = drift_metadata_first.audit(history, archive)
        due = _plan(sources)
        stats = drift_metadata_first.counts(sources)
        old, new = trials = [_Arm(history, archive, report, plan) for plan in ({}, due)]
        counts = [actor.drive(code) for actor, code in zip(trials, arms, strict=True)]
        require(counts[0] == counts[1] and old.issued == new.issued and old.receipts == new.receipts)
        for actor in trials:
            require(actor.observer.observed == actor.calls)
            require([r["turn"] for r in actor.edits] == sorted(actor.plan))
            replay.check(actor.observer.steps, report)
        require(not old.sizes and new.sizes.keys() == due.keys() and old.edits == new.edits)
        totals.update(counts[0])
        peak = max(peak, new.max_size)
        sizes.extend(new.sizes.values())
        summary.update(
            origins=len(sources),
            first_attempts=stats["requests"],
            missing_in_request=stats["requests_not_projected"],
            earlier_notes=sum(len(r["changes"]) for r in old.edits),
            notified_runs=bool(new.sizes),
            inputs=len(new.sizes),
            selected=sum(p["selected"] for p in due.values()),
            changed_selector=sum(bool(p["changed_selectors"]) for p in due.values()),
            initial_filter=sum(p["original_filter"] for p in due.values()),
        )
    require((totals["runs"], totals["batches"], totals["tool_replies"]) == (24, 451, 898))
    require(
        (summary["origins"], summary["first_attempts"], summary["missing_in_request"], len(sizes))
        == (8, 7, 4, 4)
    )
    return {
        "holmes_ref": log_precision.SHA,
        "per_arm": totals,
        "checked": summary,
        "added_utf8_bytes": sorted(sizes),
        "max_all_notes_bytes": peak,
        "live_model_calls": 0,
        "live_tool_calls": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never include a request or response in the failure output
        parser.exit(2, "Unable to verify revision note delivery.\n")
