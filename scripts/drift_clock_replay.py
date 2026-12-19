"""Verify each issued position against archived log lines while replaying both delivery orders.

The observer only sees selected messages. The reference uses the archived
call IDs before deduplication. Model and tool responses are fixed.
"""

from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from importlib.metadata import version
from pathlib import Path
from time import perf_counter_ns

from scripts import drift_stream_replay as replay
from scripts import incident_stream_replay as stream
from scripts.drift_receipt_continuity import _reverse_batches
from triage import clock_evidence as clocks
from triage import decision_drift, holmes_io, trajectory
from triage.redecision import require

_GROUPS = (("matches", "count"), ("near", "near_count"), ("mixed", "mixed_count"))


class _Probe(replay._Probe):
    def _capture_clocks(self, prefix):
        started = perf_counter_ns()
        super()._capture_clocks(prefix)
        self.elapsed = perf_counter_ns() - started


class _Reader(replay._Replay):
    def _capture(self, *args, **kwargs):
        require(self.observer is None)
        self.observer = _Probe(*args, **kwargs, check_clocks=True)
        self.submissions = []
        return self.observer

    def _count(self, messages, *args):
        if messages and messages[-1]["role"] == "assistant":
            note = self.observer.clock_checks
            if messages[-1].get("tool_calls"):
                require(note is None)
            else:
                require(not self.observer.active and note is not None)
                self.submissions.append(note)
        return super()._count(messages, *args)


def _offline(history, archive):
    # Reorder by request identity BEFORE indexing. Rewriting only the
    # final display would preserve the wrong tie-breaker for repeated lines.
    saved = {item["tool_call_id"]: item for item in archive}
    require(len(saved) == len(archive))
    ordered = [
        saved.pop(call["id"])
        for msg in history
        if msg["role"] == "assistant"
        for call in msg.get("tool_calls") or ()
    ]
    require(not saved)
    raw = {"messages": history, "tool_calls": ordered, "result": history[-1]["content"]}
    trace = trajectory.review(raw)
    note = clocks.inspect(raw, trace)
    if not note:
        return [], {}
    params = {}
    events = clocks.reviewed_events(raw, trace, params)
    require(events)
    pages = {}
    for e, rows, _, _, multiple in clocks._pages(raw, events, params):
        issued = e["call"]
        require(issued not in pages)
        pages[issued] = (e, params[issued]["pod_name"], dict(rows), multiple)
    return list(zip(note["citations"], clocks._quotes(raw), strict=True)), pages


def _verify(note, reference):
    old, pages = reference
    counts = Counter(submissions=1, old=len(old), priority=sum(clocks._check(row) for row, _ in old))
    if note["state"] != "checked":
        require(note == {"state": "not_checked", "reason": "format"})
        counts.update(format=1, skipped=len(old))
        return counts
    counts.update(checked=1, reports=bool(old), indexed_pages=note.get("indexed_pages", 0))
    require(len(note["citations"]) == len(old) == note["recognized"])
    for row, (prior, (i, j, n, clock)) in zip(note["citations"], old, strict=True):
        require(row["field"] == f"root_causes.{i}.evidence.{j}" and row["ordinal"] == n)
        require(row["precision_ns"] == clock.resolution)
        equal = True
        for key, amount in _GROUPS:
            require(0 <= row[amount] <= prior[amount] and len(row[key]) == min(12, row[amount]))
            expected = [
                {"issued": x["issued"], **{k: v for k, v in x.items() if k not in ("call", "issued")}}
                for x in prior[key]
            ]
            if row[amount] == prior[amount]:
                require(holmes_io._same_json(row[key], expected))
            else:
                equal = False
                counts["missing_" + key] += prior[amount] - row[amount]
                # No unaccounted additions or substitution of witnesses.
                require(prior[amount] <= 12 and [x for x in expected if x in row[key]] == row[key])
            for ref in row[key]:
                e, pod, lines, multi = pages[ref["issued"]]
                require(multi is (key == "mixed") and e["service"] == ref["service"])
                event = clocks._event(lines[ref["line"]], pod, e["service"])
                require(event is not None)
                stamp, kind = event
                delta = clock.delta(stamp)
                require(
                    e["visible_from"] == ref["visible_from"]
                    and kind == ref["kind"]
                    and delta == ref["delta_ns"]
                )
                if key == "near":
                    require(clock.resolution <= abs(delta) <= 3_000_000)
                else:
                    require(abs(delta) < clock.resolution)
                counts[key] += 1
        counts.update(
            checked_times=1, same_times=int(equal), priority_same=int(equal and clocks._check(prior))
        )
    return counts


def _run(history, archive, plain, observed):
    reference = stream._Replay(history, archive)
    expected = reference.drive(plain)
    reader = _Reader(history, archive)
    require(reader.drive(observed) == expected)
    require(reader.issued == reference.issued and reader.receipts == reference.receipts)
    steps = decision_drift.locate(history, compacted=False)
    replay.check(reader.observer.steps, steps)
    require(holmes_io._same_json(reader.observer.first_verified, decision_drift.first_verified(steps)))
    require(len(reader.submissions) == 1)
    note = reader.submissions[0]
    require(holmes_io._same_json(note, reader.observer.clock_checks))
    return note, reader.observer.elapsed, expected


def run(source):
    require(os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP") == "True")
    require(all(version(k) == v for k, v in stream.loop._VERSIONS.items()))
    plain = stream.loop._compile(source, False)
    observed = stream.loop._compile(source, True, shadow=True)
    totals = Counter()
    elapsed = []
    for _, history, archive in stream.trial.histories():
        first, ns, counts = _run(history, archive, plain, observed)
        second, other, _ = _run(_reverse_batches(history), archive, plain, observed)
        require(holmes_io._same_json(first, second))
        totals.update(_verify(first, _offline(history, archive)))
        totals.update(batches=counts["batches"], replies=counts["tool_replies"])
        elapsed.extend((ns, other))
    require(totals["submissions"] == 24 and totals["batches"] == 451 and totals["replies"] == 898)
    require(totals["old"] == 51 and totals["priority"] == totals["priority_same"] == 5)
    elapsed.sort()
    return {
        "per_order": totals,
        "both_orders_ms": {
            "samples": len(elapsed),
            "p50": round(elapsed[23] / 1e6, 2),
            "p95": round(elapsed[45] / 1e6, 2),
            "max": round(elapsed[-1] / 1e6, 2),
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(run(args.source), sort_keys=True))
    except Exception:  # noqa: BLE001 - never display recorded messages
        parser.exit(2, "Could not verify clock positions.\n")
