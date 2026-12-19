"""Separate a footer promise, an immediate edit and what the later read actually showed."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import drift_suggestions, redecision
from triage import dispatch_review, log_retry, log_suggestions, query_review, tool_coach
from triage.redecision import require


def _constraint(note):
    # Fix BOTH the original rows and the original clock here, even on a moving window.
    key = "clear_include" if note["suggestion"] == "filter" else "clear_time"
    filters = note[key]["eligible"][1] < note["total"]
    cap = note["limit"] is not None and note["limit"] < note["total"]
    if filters and cap:
        return "both"
    if cap:
        return "cap"
    return "filters" if filters else note[key]["category"]


def _immediate(prefix):
    """Only the previous batch's receipts and an as yet unanswered decision."""
    turn, ids = dispatch_review._inventory(prefix)
    pages = {}
    for pos, req, reply in tool_coach._arrivals(prefix[:-1]):
        if req["function"]["name"] != log_retry.TOOL:
            continue
        params = query_review._object(req["function"]["arguments"])
        if isinstance(params, dict) and (note := log_suggestions.receipt(params, reply)):
            pages[pos["issued"]] = params, note
    choices = {ids[r["id"]]: r["function"] for r in prefix[-1].get("tool_calls") or []}
    pairs = {}
    for step in log_retry.scan(prefix, ids)["decisions"]:
        if step["call"] not in choices or step["state"] != "compare":
            continue
        (old,) = step["prior"]
        if old not in pages or step["visible_from"] != turn:
            continue
        before, note = pages[old]
        now = step["call"]
        after = query_review._object(choices[now]["arguments"])
        match = drift_suggestions._match(note["suggestion"], before, after, step["changes"])
        pairs[old, now] = (match, step["clock"], _constraint(note))
    return pairs


def audit(history, archive):
    locked = {}
    for i, m in enumerate(history):
        if any(r["function"]["name"] == log_retry.TOOL for r in m.get("tool_calls") or []):
            locked.update(_immediate(history[: i + 1]))
    _, pages = drift_suggestions.audit(history, archive)
    counts = Counter(runs=1, pages=len(pages))
    for note in pages:
        kind = note["suggestion"]
        constraint = _constraint(note)
        counts[kind + "_" + constraint] += 1
        adjacent = False
        for link in note["later"]:
            counts["pairs"] += 1
            if note["visible_from"] != link["turn"]:
                continue
            adjacent = True
            key = note["issued"], link["issued"]
            require(locked.pop(key) == (link["match"], link["clock"], constraint))
            counts["immediate"] += 1
            counts["next_" + kind + "_" + link["match"]] += 1
            if link["match"] != "only":
                continue
            counts["only"] += 1
            counts["only_" + constraint] += 1
            counts["window_" + link["clock"]] += 1
            actual = link["actual"]
            counts["read_" + actual["state"]] += 1
            if actual["state"] != "unverified":
                counts["new_total"] += int(actual["total"] != note["total"])
                counts["omitted"] += int(actual["shown"] < actual["available"])
                counts["shown_below_new_total"] += int(actual["shown"] < actual["total"])
        counts["pages_with_immediate"] += int(adjacent)
    require(not locked)
    counts["runs_with_immediate"] = int(counts["immediate"] > 0)
    counts["runs_with_only"] = int(counts["only"] > 0)
    return counts


if __name__ == "__main__":
    try:
        totals = Counter()
        for _, history, archive in redecision.histories():
            totals.update(audit(history, archive))
        print(json.dumps(dict(totals), sort_keys=True))
    except Exception:  # noqa: BLE001 - never emit incident text
        raise SystemExit("Unable to confirm immediate log edits.") from None
