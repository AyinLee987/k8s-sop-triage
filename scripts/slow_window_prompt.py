"""Confirm one count definition per affected model input in a pinned, frozen Holmes loop."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import drift_log_limit_replay as limits
from scripts import drift_prompt_replay as baseline
from scripts import incident_stream_replay as stream
from scripts import log_budget_review as trial
from scripts import log_display_decisions as handoff
from triage import decision_drift, drift_prompt, log_precision
from triage.redecision import require


def _plan(history, archive, *, displayed=False):
    by_turn = {}
    for page in limits._expected(history, archive, displayed=displayed):
        turn = page["visible_from"]
        require(turn == page["turn"] + 1)
        by_turn.setdefault(turn, set()).add(page["issued"])
    return by_turn


def _restore(original, actual, numbers, due, *, text=trial._HINT):
    """Strip this guide only. Preserve all other changes for the existing verifier."""
    require(len(original) == len(actual))
    if not due:
        return actual, 0
    matches = [i for i, m in enumerate(original) if m["role"] == "tool" and numbers[m["tool_call_id"]] in due]
    require(len(matches) == len(due))
    i = matches[-1]
    require(all(m["role"] == "tool" for m in original[i:]))
    old, new = original[i], actual[i]
    require(old["name"] == "fetch_pod_logs" and new["role"] == "tool" and "token_count" not in new)
    suffix = "\n\n" + drift_prompt._COUNT_GUIDE + text
    require(new["content"].endswith(suffix) and new["content"].count(drift_prompt._COUNT_GUIDE) == 1)
    restored = list(actual)
    restored[i] = {**new, "content": new["content"][: -len(suffix)]}
    if restored[i]["content"] == old["content"] and "token_count" in old:
        restored[i]["token_count"] = old["token_count"]
    return restored, len(suffix.encode())


class _Arm(baseline._Replay):
    def __init__(self, history, archive, report, due, *, text=trial._HINT):
        super().__init__(history, archive, report, verified=True)
        self.due = due
        self.text = text
        self.added = {}
        self.peak = 0

    def _complete(self, *, messages, stream, **kwargs):
        t = self.calls + 1
        original = self.history[: len(messages)]
        restored, size = _restore(original, messages, self.numbers, self.due.get(t), text=self.text)
        if size:
            require(t not in self.added)
            self.added[t] = size
        result = super()._complete(messages=restored, stream=stream, **kwargs)
        if self.edits and self.edits[-1]["turn"] == t:
            size += sum(e["added_bytes"] for e in self.edits[-1]["changes"])
        require(size <= 1024)
        self.peak = max(self.peak, size)
        return result


def run(source, *, displayed=False):
    text = handoff._GUIDE if displayed else trial._HINT
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    programs = [
        stream.loop._compile(
            source,
            True,
            shadow=True,
            verified_prompt=True,
            log_count_guide=flag and not displayed,
            log_display_guide=flag and displayed,
        )
        for flag in (False, True)
    ]
    totals = Counter()
    guides = Counter()
    peak = 0
    for _, history, archive in stream.trial.histories():
        report = decision_drift.locate(history, compacted=False)
        due = _plan(history, archive, displayed=displayed)
        old, new = actors = [_Arm(history, archive, report, case, text=text) for case in ({}, due)]
        results = [actor.drive(program) for actor, program in zip(actors, programs, strict=True)]
        require(results[0] == results[1] and old.issued == new.issued and old.receipts == new.receipts)
        for actor in actors:
            require(actor.observer.observed == actor.calls)
            require([r["turn"] for r in actor.edits] == sorted(actor.plan))
            baseline.replay.check(actor.observer.steps, report)
        require(old.edits == new.edits and not old.added and new.added.keys() == due.keys())
        totals.update(results[0])
        guides.update(
            investigations=bool(due),
            batches=len(due),
            pages=sum(map(len, due.values())),
            extra_bytes=sum(new.added.values()),
            per_page_bytes=sum(new.added[t] * len(ns) for t, ns in due.items()),
            old_notes=sum(len(r["changes"]) for r in old.edits),
        )
        peak = max(peak, new.peak)
    require((totals["runs"], totals["batches"], totals["tool_replies"]) == (24, 451, 898))
    expected = (7, 8, 10) if displayed else (4, 6, 14)
    require((guides["investigations"], guides["batches"], guides["pages"]) == expected)
    return {
        "holmes_ref": log_precision.SHA,
        "per_arm": totals,
        "guide": guides,
        "max_all_notes_bytes": peak,
        "live_model_calls": 0,
        "live_tool_calls": 0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--displayed", action="store_true", help="test the Showing all guide alone")
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source, displayed=args.displayed), sort_keys=True))
    except Exception:  # noqa: BLE001 - no private text
        parser.exit(2, "Could not verify count definitions.\n")
