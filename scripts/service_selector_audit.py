"""Compare decisions on the FL learning cohort after omitting only explicit null selectors.

No command is replayed. Message copies, plans and identities stay in memory.
The original archive fixes the comparison points before any changes.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import (
    holmes_io,
    query_review,
    service_decision,
    service_projection,
    service_requirements,
    tool_evidence,
    trajectory,
    turn_replay,
)

_SELECTORS = ("field_selector", "label_selector")


def _require(ok):
    if not ok:
        raise ValueError("cannot compare Service decisions")


def _variant(messages, totals):
    copied = deepcopy(messages)
    requests, replies = holmes_io.completed_tools(copied)
    for cid, req in requests.items():
        fn = req["function"]
        if fn["name"] != "kubernetes_jq_query":
            continue
        params = query_review._object(fn["arguments"])
        if not params or params.get("kind") not in ("services", "endpointslices"):
            continue
        totals["queries"] += 1
        omit = [key for key in _SELECTORS if key in params and params[key] is None]
        if not omit:
            continue
        revised = {k: v for k, v in params.items() if k not in omit}
        _require(tool_evidence.parameters_match(fn["name"], params, revised))
        before = service_projection.visible_jq(req, replies[cid])
        fn["arguments"] = json.dumps(revised, allow_nan=False)
        after = service_projection.visible_jq(req, replies[cid])
        # Reject a changed or unreadable witness rather than silently narrowing the cohort.
        _require(before and after and holmes_io._same_json(before[1], after[1]))
        totals["one_omitted" if len(omit) == 1 else "two_omitted"] += 1
    return copied


def _record(raw, view, totals):
    trace = trajectory.review(raw)
    replay = turn_replay.project(raw, trace)
    _require(view["state"] == "ready" and replay["available"])
    rows = query_review.assess(raw, trace)
    events = replay["events"]
    totals["pages"] += len(view["pages"])
    totals["groups"] += sum(len(p["items"]) for p in view["pages"])
    totals["unclassified_jq"] += sum(r["kind"] == "jq" and r["category"] == "unknown" for r in rows)
    for field in ("query_facts", "service_reply", "overlap_reply", "endpoint_reply", "endpoint_plan"):
        totals[field] += sum(field in event for event in events)
    return rows, events


def _archive(raw, view, variant, stats):
    """Only change the request text. Every tool receipt and reply remains in place."""
    _require(holmes_io._same_json(holmes_io.history(raw), holmes_io.evidence_history(raw)))
    changed = {**raw}
    for key in ("messages", "conversation_history"):
        if raw.get(key):
            changed[key] = variant
    other = service_requirements.inspect(changed)
    old, before = _record(raw, view, stats["original"])
    new, after = _record(changed, other, stats["variant"])
    same = stats["comparison"]
    same["identical_service_reports"] += holmes_io._same_json(view, other)
    same["identical_query_reports"] += holmes_io._same_json(old, new)
    for left, right in zip(before, after, strict=True):
        same["events"] += 1
        same["changed_plans"] += not holmes_io._same_json(left.get("endpoint_plan"), right.get("endpoint_plan"))
        for key in ("query_facts", "service_reply", "overlap_reply", "endpoint_reply"):
            same["changed_" + key] += not holmes_io._same_json(left.get(key), right.get(key))


def _compare(raw, totals, budgets, archive=None):
    view = service_requirements.inspect(raw)
    _require(view["state"] == "ready")
    messages = holmes_io.evidence_history(raw)
    cuts = [i for i, msg in enumerate(messages) if msg["role"] == "assistant"]
    targets = {(page["visible_from"], item["service"]) for page in view["pages"] for item in page["items"]}
    variant = _variant(messages, totals)
    if archive is not None:
        _archive(raw, view, variant, archive)
    totals["investigations"] += 1
    for turn, service in sorted(targets):
        _require(1 <= turn <= len(cuts))
        totals["checkpoints"] += 1
        for budget, stats in budgets.items():
            left, right = (
                service_decision.preview(history[: cuts[turn - 1]], service, budget=budget)
                for history in (messages, variant)
            )
            _require(left is not None and right is not None)
            stats["original_reads"] += len(left.queries)
            stats["variant_reads"] += len(right.queries)
            same = holmes_io._same_json(list(left.queries), list(right.queries))
            stats["changed_requests"] += not same
            stats["changed_need"] += left.summary["need"] != right.summary["need"]
            stats["lost_match"] += left.summary["need"] == "matched" and right.summary["need"] != "matched"
            stats["gained_match"] += left.summary["need"] != "matched" and right.summary["need"] == "matched"
            stats["identical"] += same and holmes_io._same_json(left.summary, right.summary)


def audit(*, archive=False):
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    totals = Counter()
    budgets = {n: Counter() for n in (0, 1, 2)}
    stats = {k: Counter() for k in ("original", "variant", "comparison")} if archive else None
    for path in paths:
        _compare(holmes_io.read_response(path), totals, budgets, stats)
    result = {"version": 1, "counts": dict(totals), "budgets": {str(k): dict(v) for k, v in budgets.items()}}
    if stats is not None:
        result["archive"] = {k: dict(v) for k, v in stats.items()}
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive", action="store_true", help="Also compare evidence after the last decision")
    args = parser.parse_args(argv)
    try:
        result = audit(archive=args.archive)
    except Exception:  # noqa: BLE001 - no raw query, reply or private file name on errors
        parser.exit(2, "Could not verify Service selector controls.\n")
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    main()
