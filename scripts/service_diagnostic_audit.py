"""Compare original versus omitted null selectors, leaving every original receipt untouched."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path.cwd()))

from scripts import decision_pair_audit, review_queue, trajectory_cost
from scripts import service_selector_audit as exercise
from triage import (
    endpoint_query,
    endpoint_repair,
    holmes_io,
    query_review,
    tool_coach,
    trajectory,
)

_require = exercise._require


def _trace(history):
    advice = []
    for i, msg in enumerate(history):
        if msg["role"] == "assistant":
            advice.extend(n.summary for n in tool_coach.advise(history[:i]))
    matches, batches = decision_pair_audit._timeline(history)
    return {"advice": advice, "paired": list(matches.values()), "batches": batches}


def _archive(record):
    trace = trajectory.review(record)
    queue = review_queue.freeze(record)
    _require(queue["tools"] in ("verified", "tool_only"))
    return {
        "localized": [
            [h["call"], h["issued"], h["code"], h["action"]] for h in queue["hints"] if h["confirmed"]
        ],
        "endpoint": endpoint_query.assess(record, trace),
        "proposals": [p.summary for p in endpoint_repair.proposals(record, trace)],
    }


def _profile(raw, counts, sides, diffs):
    h = holmes_io.evidence_history(raw)
    _require(holmes_io._same_json(h, holmes_io.history(raw)))
    requests, _ = holmes_io.completed_tools(h)
    counts["calls"] += len(requests)
    for req in requests.values():
        fn = req["function"]
        params = query_review._object(fn["arguments"]) if fn["name"] == "kubernetes_jq_query" else None
        if params and params.get("kind") in ("services", "endpointslices"):
            counts["already_omitted"] += int(not set(exercise._SELECTORS) <= params.keys())
    # First record both decision streams. The variant must be possible using
    # unchanged visible replies. No archive or outcome is passed to _trace.
    variant = exercise._variant(h, counts)
    other = {**raw}
    for key in ("messages", "conversation_history"):
        if raw.get(key):
            other[key] = variant
    left, right = _trace(h), _trace(variant)
    _require(left["batches"] == right["batches"])
    counts["batches"] += left.pop("batches")
    right.pop("batches")
    left.update(_archive(raw))
    right.update(_archive(other))
    for key in left:
        sides["original"][key] += len(left[key])
        sides["compact"][key] += len(right[key])
        diffs[key] += int(not holmes_io._same_json(left[key], right[key]))
    counts["runs"] += 1


def collect():
    files = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in files) == trajectory_cost.FILES)
    counts, diffs = Counter(), Counter()
    sides = {"original": Counter(), "compact": Counter()}
    for path in files:
        _profile(holmes_io.read_response(path), counts, sides, diffs)
    return {"version": 1, "executed": 0, "counts": counts, "readers": sides, "changed_runs": diffs}


if __name__ == "__main__":
    try:
        report = collect()
    except Exception:  # noqa: BLE001 - suppress private archive errors
        raise SystemExit("Could not verify the Service diagnostic comparison.") from None
    print(json.dumps(report, sort_keys=True))
