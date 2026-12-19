"""Replay the selected-message boundary without running a historical tool or model."""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path

from scripts import drift_stream_replay as playback
from scripts import incident_stream_replay as stream
from scripts import redecision
from triage import decision_drift, holmes_io, query_review
from triage.redecision import require


class _Probe(playback._Probe):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.observations = []

    def choose(self, history, message, *, compacted, tools):
        selected = super().choose(history, message, compacted=compacted, tools=tools)
        if message.tool_calls:
            old = self.first_verified
            observed = self.repeated_filter_conflicts(history, selected, compacted=compacted)
            require(observed is not None and self.first_verified == old)
            self.observations.append(observed)
        else:
            require(self.repeated_filter_conflicts(history, selected, compacted=compacted) is None)
        return selected


class _Replay(stream._Replay):
    def _capture(self, *args, **kwargs):
        require(self.observer is None)
        self.observer = _Probe(*args, **kwargs)
        return self.observer


def _expected(history):
    # Independent issue-order association using full verified diagnoses.
    # Do not use this retrospective reference to produce the live answer.
    report = decision_drift.locate(history, compacted=False)
    verified = {
        r["issued"] for r in decision_drift.verified_actions(report) if r["kind"] == "empty_by_construction"
    }
    groups = []
    calls = {}
    for t, message in enumerate((m for m in history if m["role"] == "assistant" and m.get("tool_calls")), 1):
        links = []
        for pos, req in enumerate(message["tool_calls"], 1):
            i = len(calls) + 1
            args = query_review._object(req["function"]["arguments"]) if i in verified else None
            calls[i] = (t, args)
            if i not in verified:
                continue
            prior = []
            for j, (turn, old) in calls.items():
                if turn >= t or j not in verified:
                    continue
                if any(old[k] != args[k] for k in ("filter", "exclude_filter")):
                    continue
                changed = [
                    k
                    for k in ("namespace", "pod_name", "start_time", "end_time", "limit")
                    if not holmes_io._same_json(
                        {k: old[k]} if k in old else {}, {k: args[k]} if k in args else {}
                    )
                ]
                prior.append({"turn": turn, "issued": j, "changed": changed})
            if prior:
                edges = {m["turn"] for m in prior}
                links.append(
                    {
                        "issued": i,
                        "position": pos,
                        "earlier_count": len(prior),
                        "earlier": [m for m in prior if m["turn"] in (min(edges), max(edges))],
                    }
                )
        groups.append({"turn": t, "links": links})
    return groups, len(verified)


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    observed = stream.loop._compile(source, True, shadow=True)
    counts = Counter()
    for _, h, archive in redecision.histories():
        before = stream._Replay(h, archive)
        after = _Replay(h, archive)
        sizes = before.drive(plain)
        require(after.drive(observed) == sizes)
        require(before.issued == after.issued and before.receipts == after.receipts)
        checked = after.observer.observations
        expected, conflicts = _expected(h)
        require(holmes_io._same_json(checked, expected))
        counts.update(sizes)
        counts.update(checked=len(checked), conflicts=conflicts)
        for row in checked:
            for link in row["links"]:
                counts["repeated"] += 1
                counts["pod_and_limit_changed"] += all(
                    p["changed"] == ["pod_name", "limit"] for p in link["earlier"]
                )
    require(
        counts["runs"] == 24
        and counts["checked"] == counts["batches"] == 451
        and counts["tool_replies"] == 898
    )
    require(counts["conflicts"] == 4)
    require(counts["repeated"] == counts["pod_and_limit_changed"] == 1)
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - archived material must stay private
        raise SystemExit("Could not verify conflict link replay.") from None
