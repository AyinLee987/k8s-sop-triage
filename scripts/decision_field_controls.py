"""Compare observation against one isolated field correction on synthetic SDK streams.

Uses only the existing pinned local harness and fixed Service, EndpointSlice
and log fixtures. No historical requests, network, model calls or credentials.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from scripts import dispatch_shadow_controls as controls
from triage import decision_correction, decision_review, holmes_io

_require = controls.loop._require


class _Profile(controls._Profile):
    def __init__(self, count, enabled):
        super().__init__(count)
        self.enabled = enabled
        self.receipts = []

    def _capture(self, *args, **kwargs):
        _require(self.observer is None)
        self.observer = decision_correction.FieldCorrection(
            *args, policy="fields" if self.enabled else None, **kwargs
        )
        return self.observer

    def emit(self, messages, *args):
        event = super().emit(messages, *args)
        if messages[-1]["role"] == "assistant":
            note = self.observer.latest
            _require(note and note["turn"] == len(self.reviews) + 1)
            if not self.enabled or note["turn"] != 2:
                _require(holmes_io._same_json(note, decision_review.review(messages)))
            self.reviews.append(deepcopy(note))
            expected = None
            if self.enabled and note["turn"] == 3:
                expected = {"scope": "caller_slices", "state": "complete", "rows": 1, "populated": 1}
            _require(holmes_io._same_json(self.observer.evidence, expected))
            self.receipts.append(deepcopy(self.observer.adopted))
        return event


def _compare(before, after, original, selected, position, pause):
    expected = 2 if pause else 3
    _require(len(original.reviews) == len(selected.reviews) == expected)
    _require(holmes_io._same_json(original.reviews[:2], selected.reviews[:2]))
    candidate = original.reviews[1]["candidate"]
    _require(
        holmes_io._same_json(
            candidate,
            {"state": "candidate", "position": position, "kind": "caller_ports", "sibling_notices": 0},
        )
    )
    _require(original.receipts == [None] * expected)
    adopted = {
        "turn": 2,
        "issued": position + 1,
        "position": position,
        "kind": "caller_ports",
        "receipt": "awaiting",
    }
    receipts = [None, adopted]
    if not pause:
        receipts.append({**adopted, "receipt": "nonempty"})
        _require(original.reviews[-1]["state"] == selected.reviews[-1]["state"] == "answer")
        _require(before.get("missed") == after.get("correct") == 1)
    _require(holmes_io._same_json(selected.receipts, receipts))
    _require(holmes_io._same_json(original.history[:2], selected.history[:2]))
    # The untouched Service query and its visible reply must remain identical.
    siblings = []
    for profile in (original, selected):
        (req,) = [c for c in profile.history[2]["tool_calls"] if c["id"] == "service"]
        (reply,) = [m for m in profile.history if m.get("tool_call_id") == "service"]
        siblings.append([req, reply])
    _require(holmes_io._same_json(*siblings))
    _require(before["changed"] == 0 and after["changed"] == 1)
    for key in ("cases", "worker_calls", "backend_calls", "approvals", "completions"):
        _require(holmes_io._same_json(before[key], after[key]))
    _require(before["approvals"] == int(pause) and before["backend_calls"] == expected)
    return Counter(
        pairs=1,
        decisions_per_arm=expected,
        backend_reads_per_arm=before["backend_calls"],
        selected=1,
        pending_approval=int(pause),
        nonempty_receipt=int(not pause),
        original_unresolved=int(not pause),
        corrected_resolved=int(not pause),
    )


def _pair(programs, count, session, logs, lines, mode, split, wrapped, reverse, pause, *, all_decisions):
    _require(all_decisions)
    profiles = []
    for enabled in (False, True):
        profile = _Profile(count, enabled)
        arm = "approval" if pause else "target" if enabled else "held"
        result = controls.loop._exercise(
            {True: programs[True]},
            session,
            logs,
            lines,
            mode,
            wrapped,
            reverse,
            arm,
            split=split,
            profile=profile,
            keep_original=not enabled,
        )
        _require(profile.observer is not None and profile.emissions == (4 if pause else 5))
        profiles.append((result, profile))
    (before, original), (after, selected) = profiles
    stats = _compare(before, after, original, selected, 1 if wrapped else 2, pause)
    _require(original.observer.comparison is None)
    if pause:
        _require(selected.observer.comparison is None)
    else:
        # The live observer has no session name, scenario or expected tuple.
        # Compare the independently inferred result only after both arms stop.
        expected = {
            "turn": 2,
            "visible_from": 3,
            "service_issued": 3 if wrapped else 2,
            "slice_issued": 2 if wrapped else 3,
            "state": "matched" if mode == "aligned" else "different",
            "member_rows": 1,
            "ready_addressed_rows": 1,
            "matched_rows": int(mode == "aligned"),
            "different_rows": int(mode != "aligned"),
            "selector_differs": False,
            "mapping_differs": False,
        }
        _require(holmes_io._same_json(selected.observer.comparison, expected))
        stats["aligned" if mode == "aligned" else "port_mismatch"] += 1
    return stats


def reproduce(source, logs_source, jq, cache_source):
    data = controls.reproduce(source, logs_source, jq, cache_source, all_decisions=True, compare=_pair)
    matrix = data.pop("matched_per_arm")
    _require(matrix["direct"]["aligned"] == matrix["direct"]["port_mismatch"] == 24)
    _require(matrix["direct"]["pairs"] == matrix["pause"]["pairs"] == 48)
    return {**data, "synthetic": True, "observation_vs_fields": matrix}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "logs-source", "jq", "cache-source", "out"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        report = reproduce(args.source, args.logs_source, args.jq, args.cache_source)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            f.write(json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n")
    except Exception:  # noqa: BLE001 - no private transcripts in error output
        parser.exit(2, "Could not verify field correction pairs.\n")
    print(json.dumps(report["observation_vs_fields"]))


if __name__ == "__main__":
    main()
