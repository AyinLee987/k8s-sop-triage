"""Verify delivered Holmes suggestion text separately from later same-target edits."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import (
    drift_positions,
    log_relaxation_followup,
    log_retry_review,
    redecision,
)
from triage import (
    decision_drift,
    dispatch_review,
    holmes_io,
    log_relaxation,
    log_retry,
    log_suggestions,
    query_review,
    tool_coach,
)
from triage.redecision import require


def _match(kind, before, after, changes):
    """A matching edit is not evidence of intent. Literal 'null' stays active."""
    if kind == "filter":
        if after["filter"]:
            return "other"
        fields = {"filter"}
    else:
        if after["start_time"] or after["end_time"]:
            return "other"
        fields = {k for k in ("start_time", "end_time") if before[k]}
    return "only" if set(changes) == fields else "also_changed"


def _check_bounds(note, page):
    if note["suggestion"] == "filter":
        require(note["clear_text"]["eligible"] == page["without_text"])
        base = note["clear_include"]["eligible"]
        (removed,) = [p["eligible"] for p in page["options"] if p["clear"] == ["filter"]]
        require(base[0] <= removed[0] <= removed[1] <= base[1])
    require(all(note[k] == page[k] for k in ("matched", "excluded", "total", "stage", "multiple_containers")))


def audit(history, archive):
    decision_drift._prefix(history, False)
    require(not history[-1].get("tool_calls"))
    raw = {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
    _, ids = dispatch_review._inventory(history)
    frozen, _ = log_retry_review._freeze(history, ids)
    require(frozen == log_retry.scan(history, ids)["decisions"])
    slots, _ = drift_positions.positions(history, archive)
    requests, replies = holmes_io.completed_tools(history)
    pages = {p["call"]: p for p in log_relaxation.inspect(raw)}
    counts = Counter(verified_empty=len(pages))
    args, visible, notes = {}, {}, {}
    for pos, req, reply in tool_coach._arrivals(history, latest_only=False):
        if req["function"]["name"] != log_retry.TOOL:
            continue
        n = pos["issued"]
        slot = slots[n - 1]
        args[n] = query_review._object(req["function"]["arguments"])
        visible[n] = pos["visible_from"]
        if slot not in pages:
            continue
        page = pages[slot]
        require(page["turn"] == pos["turn"] and page["visible_from"] == pos["visible_from"])
        note = log_suggestions.receipt(args[n], reply)
        if not note:
            counts["no_verified_suggestion"] += 1
            continue
        _check_bounds(note, page)
        notes[n] = {**pos, "archive": slot, **note, "later": []}
        counts["suggestion_" + note["suggestion"]] += 1
        if note["suggestion"] == "filter":
            for key in ("clear_include", "clear_text"):
                counts[key + "_" + note[key]["category"]] += 1
        else:
            counts["clear_time_" + note["clear_time"]["category"]] += 1

    for step in frozen:
        if step["state"] != "compare":
            continue
        counts["comparisons"] += 1
        old = step["prior"][0]
        if not (note := notes.get(old)):
            continue
        require(note["visible_from"] == step["visible_from"] <= step["turn"])
        n = step["call"]
        kind = note["suggestion"]
        match = _match(kind, args[old], args[n], step["changes"])
        counts[kind + "_edit_" + match] += 1
        now = slots[n - 1]
        result = log_relaxation_followup._outcome(raw, now, args[n], pages, requests, replies)
        require(result["state"] in ("nonempty", "empty", "unverified"))
        note["later"].append(
            {
                "turn": step["turn"],
                "issued": n,
                "archive": now,
                "visible_from": visible[n],
                "changes": step["changes"],
                "match": match,
                "clock": step["clock"],
                "actual": result,
            }
        )
    for note in notes.values():
        if note["later"]:
            counts["pages_with_followup"] += 1
        if (note.get("clear_text") or {}).get("category") == "none":
            counts["zero_with_followup"] += int(bool(note["later"]))
            counts["zero_with_removal"] += int(any(row["match"] != "other" for row in note["later"]))
    return counts, list(notes.values())


def collect():
    totals, records = Counter(), {}
    for label, history, archive in redecision.histories():
        counts, rows = audit(history, archive)
        totals.update(counts)
        totals["runs"] += 1
        totals["with_suggestion"] += int(bool(rows))
        totals["with_clear_text_none"] += int(counts["clear_text_none"] > 0)
        if rows:
            records[label] = rows
    return {"counts": dict(totals), "records": records}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - no private inputs in diagnostics
        raise SystemExit("Could not attest to the delivered log suggestions.") from None
