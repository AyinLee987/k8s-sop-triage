"""Verify isolated evidence notes at a fake completion boundary in the pinned Holmes stream."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import drift_stream_replay as replay
from scripts import incident_stream_replay as stream
from triage import decision_drift, drift_prompt, holmes_io, log_precision
from triage.redecision import require


def _plan(report):
    """Offline expected positions only. Never passed to the observer or the input builder."""
    plan = {}
    for key, kind in (("filter_checks", "filter"), ("status_pages", "status")):
        for row in report.get(key, ()):
            n, t, v = row["issued"], row["turn"], row["visible_from"]
            require(all(type(i) is int for i in (n, t, v)) and 0 < t < v <= report["turns"])
            require(1 <= n <= report["calls"] and n not in plan.setdefault(v, {}))
            plan[v][n] = (kind, row)
    return plan


def _verify_input(original, actual, numbers, expected):
    require(len(original) == len(actual))
    notes = []
    for old, new in zip(original, actual, strict=True):
        if holmes_io._same_json(old, new):
            continue
        require(old["role"] == "tool" and old["name"] == "fetch_pod_logs")
        n = numbers[old["tool_call_id"]]
        require(n in expected)
        kind, page = expected[n]
        text = drift_prompt._origin(page) if kind == "filter" else drift_prompt._status(page)
        suffix = "\n\n" + drift_prompt._MARK + text
        target = {k: v for k, v in old.items() if k != "token_count"}
        target["content"] += suffix
        require(holmes_io._same_json(target, new))
        notes.append({"issued": n, "kind": kind, "added_bytes": len(suffix.encode("utf8"))})
    require(sorted(r["issued"] for r in notes) == sorted(expected))
    require(sum(r["added_bytes"] for r in notes) <= 1024)
    return sorted(notes, key=lambda r: r["issued"])


class _Replay(replay._Replay):
    def __init__(self, history, archive, expected):
        super().__init__(history, archive)
        self.plan = _plan(expected)
        self.numbers = {key: i for i, key in enumerate(self.requests, 1)}
        self.edits = []

    def _complete(self, *, messages, stream, **kwargs):
        turn = self.calls + 1
        expected = self.history[: len(messages)]
        edits = _verify_input(expected, messages, self.numbers, self.plan.get(turn, {}))
        if edits:
            self.edits.append({"turn": turn, "changes": edits})
        # Responses are frozen. Never invent an outcome for a changed tool request.
        return super()._complete(messages=expected, stream=stream, **kwargs)


def reproduce(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    trial = stream.loop._compile(source, True, shadow=True, log_prompt=True)
    same, checks = Counter(), Counter()
    edits = []
    for label, h, a in stream.trial.histories():
        expected = decision_drift.locate(h, compacted=False)
        require(expected and expected["last"] == "answer")
        before = stream._Replay(h, a)
        after = _Replay(h, a, expected)
        counts = before.drive(plain)
        require(before.observer is None and after.drive(trial) == counts)
        require(after.observer and after.observer.observed == after.calls)
        require(before.issued == after.issued and before.receipts == after.receipts)
        checks.update(replay.check(after.observer.steps, expected))
        require([e["turn"] for e in after.edits] == sorted(after.plan))
        edits.extend({"run": label, **r} for r in after.edits)
        same.update(counts)
    require(same["runs"] == len(stream.trial.trajectory_cost.FILES))
    return {
        "holmes_ref": log_precision.SHA,
        "dependencies": stream.loop._VERSIONS,
        "live_model_calls": 0,
        "live_tool_calls": 0,
        "same_per_arm": same,
        "checked": checks,
        "temporary_inputs": edits,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    try:
        data = reproduce(args.source)
    except Exception:  # noqa: BLE001 - never print a raw provider message
        parser.exit(2, "Unable to verify temporary model input.\n")
    print(json.dumps(data, allow_nan=False, sort_keys=True))


if __name__ == "__main__":
    main()
