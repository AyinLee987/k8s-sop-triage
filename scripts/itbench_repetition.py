"""Replay completed ITBench shell drafts against earlier empty-argument rejections.

No streaming deltas, current replies or future events enter before_dispatch().
This is a retrospective measurement. No tool is intercepted, retried or run.
"""

from __future__ import annotations

import sys
from collections import Counter
from itertools import chain
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import itbench_arguments as audit
from scripts import itbench_receipts as base
from triage.redecision import require


def _id(record):
    if record.get("type") == "response_item":
        payload = record.get("payload")
        if isinstance(payload, dict) and payload.get("type") in ("function_call", "function_call_output"):
            return payload.get("call_id")
    return None


def before_dispatch(prefix, draft):
    """Inspect one complete function call. Return prior evidence, never the payload.

    Accept a sequence of already observed records. Only for exact empty argument
    strings. Re-use the offline parser over this prefix, which ends at the draft.
    """
    key = _id(draft)
    if not isinstance(key, str) or not key.strip() or not base._complete(draft):
        return None
    fn = draft["payload"]
    if fn["type"] != "function_call" or fn.get("name") != "shell" or fn.get("arguments") != "":
        return None
    prior = list(prefix)
    if any(_id(event) == key for event in prior):
        return None
    report = audit.scan(chain(prior, [draft]))
    issued = report["counts"]["calls"]
    sources = [
        {"issued": p["issued"], "receipt": p["receipt"]}
        for p in report["positions"]
        if p["reason"] == "blank" and p["followup"].get("next") == issued
    ]
    if not sources:
        return None
    return {
        "issued": issued,
        "line": len(prior) + 1,
        "prior": sources,
        "reason": "repeated_blank_shell",
    }


def _grade(hints, report, shells):
    # This comparison alone can see the outcome. An ambiguous ID that appears
    # later cannot withdraw a historical warning or make it count as confirmed.
    blank = {p["issued"]: p for p in report["positions"] if p["reason"] == "blank"}
    resolved = {c.issued: c.status for c in shells}
    edges = {
        (source, next_id)
        for source, row in blank.items()
        if (next_id := row["followup"].get("next")) in blank
    }
    targets = {end for _, end in edges}
    counts = Counter(drafts=len(hints), expected=len(targets))
    warned = {h["issued"] for h in hints}
    require(len(warned) == len(hints))
    verified = set()
    for hint in hints:
        n = hint["issued"]
        if all((p["issued"], n) in edges for p in hint["prior"]):
            verified.add(n)
        elif any((p["issued"], n) in edges for p in hint["prior"]):
            counts["partial_sources"] += 1
        elif resolved[n] in ("zero", "nonzero"):
            counts["conflicting_exit"] += 1
        else:
            counts["unverified"] += 1
    counts["verified"] = len(verified)
    counts["missed"] = len(targets - warned)
    counts["sessions_warned"] = int(bool(hints))
    require(
        sum(counts[k] for k in ("verified", "partial_sources", "conflicting_exit", "unverified"))
        == len(hints)
    )
    # A single next draft can serve several parallel failures. Measure a run
    # once at its last member, using the longest observable path into a merge.
    depth = {}
    consumed = set()
    for a, b in sorted(edges):
        consumed.add(a)
        depth[b] = max(depth.get(b, 1), depth.get(a, 1) + 1)
    for tip in targets - consumed:
        length = depth[tip]
        counts["runs"] += 1
        counts["runs_5_plus" if length >= 5 else f"runs_{length}"] += 1
        state = blank[tip]["followup"]["state"]
        counts["end_" + state] += 1
    return dict(sorted(counts.items()))


def scan(records):
    """Record immutable warnings first. Compare with retrospective evidence only afterwards."""
    prefix = []
    hints = []
    depth = {}
    for record in records:
        if hint := before_dispatch(prefix, record):
            length = 1 + max(depth.get(p["issued"], 1) for p in hint["prior"])
            depth[hint["issued"]] = hint["length"] = length
            hints.append(hint)
        prefix.append(record)
    report = audit.scan(prefix)
    shells, *_ = base._events(prefix)
    counts = _grade(hints, report, shells)
    counts.update(sessions=1, shells=len(shells), located=report["counts"]["located"])
    for threshold in (2, 5):
        n = sum(h["length"] == threshold for h in hints)
        counts[f"warn_at_{threshold}"] = n
        counts[f"sessions_at_{threshold}"] = int(n > 0)
    return {"counts": dict(sorted(counts.items())), "positions": hints}


if __name__ == "__main__":
    base.main(analyze=scan, description=__doc__)
