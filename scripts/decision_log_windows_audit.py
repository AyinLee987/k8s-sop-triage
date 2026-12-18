"""Count when a visible cart 500 first lacks same-page RPC evidence in the learning set."""

from __future__ import annotations

import json
import sys
from collections import Counter
from itertools import groupby
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_overlap, dispatch_coverage, trajectory_cost
from triage import (
    cart_gap_coach,
    cart_request_review,
    dispatch_review,
    grading_feedback,
    holmes_io,
    log_retry,
    tool_coach,
)
from triage import (
    visible_failures as vf,
)

_require = dispatch_coverage._require


def _snapshot(arrivals):
    pages, facts, conflicts = cart_request_review._read_pages(arrivals)
    by_key = {}
    for pos, page, counts in pages:
        keys = {kinds[vf._DONE]: key for key, kinds in page.items() if vf._DONE in kinds}
        for obs in vf._observations(page, facts, conflicts):
            if (obs.method, obs.path, obs.status) != ("GET", "/cart", 500):
                continue
            key = keys[obs.completion_line]
            row = by_key.setdefault(key, {"rpc": False, "limited": False, "selected": False, "refs": []})
            row["rpc"] |= "rpc" in cart_request_review._reference(pos, obs)
            row["limited"] |= counts["available"] > counts["shown"]
            row["selected"] |= counts["total"] > counts["available"]
            row["refs"].append((pos["issued"], obs.completion_line))
    return pages, by_key


def _completed(messages, arrivals):
    # Arrivals are sorted by issue order for stable call numbers. The
    # last-issued request need not correspond to the last visible reply.
    positions = {m["tool_call_id"]: i for i, m in enumerate(messages, 1) if m["role"] == "tool"}
    previous = 0
    for turn, rows in groupby(arrivals, key=lambda item: item[0]["turn"]):
        current = list(rows)
        indices = sorted(positions[reply["tool_call_id"]] for _, _, reply in current)
        cursor = indices[-1]
        _require(indices[0] > previous and cursor - indices[0] + 1 == len(indices))
        yield turn, current, cursor
        previous = cursor


def _measure(messages, *, log_edit=None):
    # Read each receipt only after its last sibling arrives. The enclosing
    # validation authorizes no repair and no use of an incomplete batch.
    turns, _ = dispatch_review._inventory(messages, complete=True)
    batches = tool_coach._arrivals(messages, latest_only=False)
    stats = Counter(
        turns=turns,
        calls=len(batches),
        logs=sum(r["function"]["name"] == log_retry.TOOL for _, r, _ in batches),
    )
    first = {}
    observed = []
    for turn, current, cursor in _completed(messages, batches):
        observed.extend(current)
        stats["completed"] += 1
        if not any(req["function"]["name"] == log_retry.TOOL for _, req, _ in current):
            continue
        pages, view = _snapshot(observed)
        fresh = [c for p, _, c in pages if p["turn"] == turn]
        stats["pages"] += len(fresh)
        stats["shown"] += sum(c["shown"] for c in fresh)
        stats["limited_pages"] += sum(c["available"] > c["shown"] for c in fresh)
        stats["selected_pages"] += sum(c["total"] > c["available"] for c in fresh)
        new = view.keys() - first.keys()
        if not new:
            continue
        stats["first_batches"] += 1
        note = cart_gap_coach.advise(messages[:cursor])
        offered = {
            (ref["issued"], ref["completion_line"]) for refs in (note or {}).get("requests", []) for ref in refs
        }
        sources = {r["issued"]: r for r in (note or {}).get("sources", [])}
        unresolved = 0
        for key in new:
            row = view[key]
            first[key] = row["rpc"]
            stats["first_seen"] += 1
            if row["rpc"]:
                stats["same_page_rpc"] += 1
                continue
            unresolved += 1
            stats["gaps"] += 1
            stats["before_log_edit"] += int(log_edit is None or turn < log_edit)
            stats["no_display_loss"] += int(not row["limited"])
            named = [sources[i] for i, j in row["refs"] if (i, j) in offered]
            for reason in ("completion", "ping"):
                reasons = [r for r in named if r["reason"] == reason]
                stats["risk_" + reason] += int(bool(reasons))
                stats["limited_" + reason] += int(any(r["available"] > r["shown"] for r in reasons))
            stats["limited_gaps"] += int(row["limited"])
            stats["selected_gaps"] += int(row["selected"])
            stats["offered_gaps"] += int(any(ref in offered for ref in row["refs"]))
        stats["gap_batches"] += int(bool(unresolved))
    _require(stats["completed"] == turns)
    _, end = _snapshot(observed)
    for key, paired in first.items():
        if paired:
            stats["paired_retired"] += int(key not in end or not end[key]["rpc"])
        elif key not in end:
            stats["gap_retired"] += 1
        elif end[key]["rpc"]:
            stats["later_rpc"] += 1
        else:
            stats["still_gap"] += 1
    _require(stats["first_seen"] == stats["same_page_rpc"] + stats["gaps"])
    _require(stats["gaps"] == stats["later_rpc"] + stats["still_gap"] + stats["gap_retired"])
    for item in ("gaps", "same_page_rpc", "later_rpc", "gap_retired", "still_gap"):
        stats[item] += 0
    return stats


def _freeze(record):
    _require(not grading_feedback.FIELDS.intersection(record))
    _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
    history = holmes_io.evidence_history(record)
    _require(history and holmes_io.terminal_problem(record, record.get("result")) is None)
    edit = decision_overlap._log_turn(history)
    counts = _measure(history[:-1], log_edit=edit)
    counts["with_log_edit"] = int(edit is not None)
    counts["both"] = int(edit is not None and counts["gaps"] > 0)
    usage, _ = trajectory_cost.audit(record)
    return {"counts": counts, "total_tokens": usage["total_tokens"]}


def collect():
    screens, labels, checks = dispatch_coverage._checked(_freeze)
    totals = Counter()
    groups = {}
    for screen in screens.values():
        totals.update(screen["counts"])
    for key in (
        "turns",
        "pages",
        "limited_pages",
        "first_seen",
        "gaps",
        "with_log_edit",
        "offered_gaps",
        "later_rpc",
        "still_gap",
    ):
        names = [name for name, v in screens.items() if v["counts"][key]]
        groups[key] = {"runs": len(names), "failed": sum(not labels[n]["passed"] for n in names)}
    return {"version": 1, "historical_edits_executed": 0, **checks, "counts": totals, "groups": groups}


def main():
    try:
        result = collect()
    except Exception:  # noqa: BLE001 - do not print any private records or inputs
        raise SystemExit("Could not verify the learning windows.") from None
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
