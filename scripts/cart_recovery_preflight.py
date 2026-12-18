"""Estimate which existing gap alerts could pass the first, read-only recovery preflight.

Frozen learning inputs only. Do not execute historical calls or respond to
generated drafts. No response, service selection or grade improvement is assumed.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_log_windows_audit as audit
from triage import (
    cart_decision,
    cart_hint_recovery,
    cart_recovery_assist,
    cart_request_review,
)

_require = audit._require


def _at_prefix(history, current):
    note = audit.cart_gap_coach.advise(history)
    if not note:
        return None
    _, view = audit._snapshot(audit.tool_coach._arrivals(history, latest_only=False))
    keys = {ref: k for k, row in view.items() if not row["rpc"] for ref in row["refs"]}
    alerted = set()
    for locations in note["requests"]:
        (key,) = {keys[r["issued"], r["completion_line"]] for r in locations}
        alerted.add(key)
    _require(len(alerted) == len(note["requests"]))
    ready = cart_recovery_assist.preview(history, budget=3)
    stats = Counter(alerts=1, appearances=len(alerted))
    plan = cart_decision.preview(history, budget=1)
    selected = set()
    if not plan or not plan.queries:
        stats["no_draft"] += 1
    else:
        (draft,) = plan.queries
        proposed = {keys[draft.issued, line] for line in draft.completion_lines}
        _require(proposed <= alerted and len(proposed) == plan.summary["covered"])
        stats["drafts"] += 1
        stats["draft_targets"] += len(proposed)
        ((_, q, r),) = [row for row in current if row[0]["issued"] == draft.issued]
        args, body, _, _ = cart_request_review._page(q, r)
        bounded = cart_hint_recovery._clock(args, body) is not None
        stats["closed" if bounded else "no_closed_window"] += 1
        reason = next(r["reason"] for r in note["sources"] if r["issued"] == draft.issued)
        stats["proposed_" + reason] += len(proposed)
        if ready.state == "ready":
            _require(bounded and ready.selected == len(proposed) and ready.targets == len(alerted))
            _require(ready.pending == len(alerted - proposed))
            selected = proposed
            stats["selected_" + reason] += len(selected)
    _require(ready.state in ("invalid", "idle", "ready"))
    _require(ready.selected == len(selected))
    stats[ready.state] += 1
    return stats, alerted, selected


def _measure(messages):
    turns, _ = audit.dispatch_review._inventory(messages, complete=True)
    arrivals = audit.tool_coach._arrivals(messages, latest_only=False)
    counts = Counter()
    seen, available, first = set(), set(), set()
    for _, current, end in audit._completed(messages, arrivals):
        counts["batches"] += 1
        if not any(req["function"]["name"] == audit.log_retry.TOOL for _, req, _ in current):
            continue
        result = _at_prefix(messages[:end], current)
        if result is None:
            continue
        stats, alerted, chosen = result
        if chosen and not first:
            first = chosen.copy()
        counts.update(stats)
        seen.update(alerted)
        available.update(chosen)
    _require(counts["batches"] == turns)
    counts.update(
        distinct=len(seen),
        ever_selected=len(available),
        first_ready=len(first),
        not_selected=len(seen - available),
    )
    return counts


def _freeze(record):
    _require(not audit.grading_feedback.FIELDS.intersection(record))
    _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
    history = audit.holmes_io.evidence_history(record)
    _require(history and audit.holmes_io.terminal_problem(record, record.get("result")) is None)
    counts = _measure(history[:-1])
    usage, _ = audit.trajectory_cost.audit(record)
    return {"counts": counts, "total_tokens": usage["total_tokens"]}


def collect():
    screens, labels, checks = audit.dispatch_coverage._checked(_freeze)
    totals = Counter()
    for row in screens.values():
        totals.update(row["counts"])
    groups = {}
    for key in ("alerts", "drafts", "ready", "not_selected"):
        names = [n for n, row in screens.items() if row["counts"][key]]
        groups[key] = {"runs": len(names), "failed": sum(not labels[n]["passed"] for n in names)}
    return {"version": 1, "requests_sent": 0, "counts": totals, "groups": groups, **checks}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), allow_nan=False, sort_keys=True))
    except Exception:  # noqa: BLE001 - no private records in errors
        raise SystemExit("Could not verify preflight totals.") from None
