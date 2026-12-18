"""Cross-check connection-phase evidence in original local learning conversations."""

from __future__ import annotations

import json
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_log_windows_audit as audit
from triage import cart_claim, cart_decision_review, trajectory
from triage import currency_probe as check

_require = audit._require


def _measure(record, history, pending, note, stats):
    events = note["observations"]
    windows = note["windows"]
    arrivals = audit.tool_coach._arrivals(history, latest_only=False)
    replies = [m for m in history if m["role"] == "tool"]
    archive = {r["tool_call_id"]: r for r in record["tool_calls"]}
    _require(len(archive) == len(record["tool_calls"]))
    cited = {r["issued"]: r["returned"] for r in events + windows}
    for issued, returned in cited.items():
        pos, req, reply = arrivals[issued - 1]
        _require(pos["issued"] == issued and replies[returned - 1] is reply)
        _require(cart_decision_review._confirmed(archive[req["id"]], req, reply))
        stats["receipts"] += 1
    by_issue = {row[0]["issued"]: row[1]["id"] for row in arrivals}
    event_ids = {by_issue[e["issued"]] for e in events}
    window_ids = {by_issue[w["issued"]] for w in windows}
    stats["event_pages"] += len(event_ids)
    stats["event_rows"] += note["event_rows"]
    stats["observations"] += len(events)
    stats.update(o["coverage"] for o in events)
    stats["log_pages"] += len(window_ids)
    stats["business_pages"] += sum(w["business"] for w in windows)

    # Keep the pending premise fixed. Neither the claim nor its grade is
    # presumed available at the earlier decision.
    first = min(row["visible_from"] for row in events)
    endpoints = {turn + 1: i for turn, _, i in audit._completed(history, arrivals)}
    _require(not check.review(history[: endpoints.get(first - 1, 0)], pending))
    _require(check.review(history[: endpoints[first]], pending))
    stats["lead"] += note["turn"] - first

    def hide(name):
        return [
            dict(m, status="error", content="") if m["role"] == "tool" and m.get("name") == name else m
            for m in history
        ]

    _require(not check.review(hide(check._EVENT), pending))
    stats["hidden_events_silent"] += 1
    reduced = check.review(hide(check._LOG), pending)
    _require(
        reduced == {**note, "observations": [dict(o, coverage="no_window") for o in events], "windows": []}
    )
    stats["hidden_logs_keep_phase"] += 1
    report = cart_claim._report(pending)
    cause = report["root_causes"][int(note["field"].split(".")[1])]
    cause["mechanism"] = "unknown"
    amended = {**pending, "content": json.dumps(report)}
    _require(not check.review(history, amended) and cart_claim._report(amended) == report)
    stats["unknown_silent"] += 1
    _require(check.review(history, pending) == note)

    # Compare existing citation coverage only after the new decision.
    prior = [
        f
        for f in trajectory.review(record)["findings"]
        if f["code"] == "latency_boundary" and f["service"] == check._SERVICE
    ]
    stats["prior_boundary"] += int(bool(prior))
    prior_ids = {record["tool_calls"][i - 1]["tool_call_id"] for q in prior for i in q["calls"]}
    stats["prior_event_pages"] += len(prior_ids.intersection(event_ids))


def _controls(record, history, pending, note, stats):
    """Compare one exact citation to the same deadline with qualifiers removed."""
    report = cart_claim._report(pending)
    _, index, line, _, refs = check._target(report)
    original = report["root_causes"][index]["evidence"][line]
    _require(note["matched_by"] == "count_clock" and set(refs) == {"readiness", "liveness"})

    def revise(value):
        changed = deepcopy(report)
        changed["root_causes"][index]["evidence"][line] = value
        return {**pending, "content": json.dumps(changed)}

    generic = revise("timeout: " + check._CITE.search(original)[0])
    broad = check.review(history, generic)
    _require(broad and broad["matched_by"] == "address")
    _require(all(event in broad["observations"] for event in note["observations"]))
    comparison = Counter()
    _measure(record, history, generic, broad, comparison)
    missing = [e for e in broad["observations"] if e not in note["observations"]]
    stats["excluded_candidates"] += len(missing)
    stats["excluded_query_only"] += sum(e["coverage"] == "query_only" for e in missing)
    stats["bound_pairs"] += len(refs)

    # Keep the address and message, change only a bound qualifier at a time.
    marks = [check._LATEST.match(original, m.end()) for m in check._KIND.finditer(original)]
    _require(len(marks) == 2 and all(marks))
    for mark in marks:
        for group, new, key in [
            (1, str(int(mark[1]) + 1), "changed_count_silent"),
            (2 if mark[2] else 3, "00:00:00", "changed_clock_silent"),
        ]:
            start, end = mark.span(group)
            _require(original[start:end] != new)
            decision = revise(original[:start] + new + original[end:])
            _require(check._target(cart_claim._report(decision)) and not check.review(history, decision))
            stats[key] += 1

    # Only the first table remains visible. An old address match must not
    # revive the count-qualified note even when the log pages remain.
    replies = [r for r in history if r["role"] == "tool"]
    cited = {replies[e["returned"] - 1]["tool_call_id"] for e in note["observations"]}
    masked = [dict(m, status="error", content="") if m.get("tool_call_id") in cited else m for m in history]
    _require(not check.review(masked, pending) and check.review(masked, generic))
    stats["old_page_silent"] += 1
    _require(check.review(history, pending) == note)
    return comparison


def _freeze(record):
    _require(not audit.grading_feedback.FIELDS.intersection(record))
    _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
    h = audit.holmes_io.evidence_history(record)
    _require(h and audit.holmes_io.terminal_problem(record, record.get("result")) is None)
    prefix = h[:-1]
    turns, _ = audit.dispatch_review._inventory(prefix, complete=True)
    stats = Counter(answers=1)
    for i, row in enumerate(h):
        if row["role"] != "assistant":
            continue
        _require("token_count" not in row or (type(row["token_count"]) is int and row["token_count"] >= 0))
        pending = {k: v for k, v in row.items() if k != "token_count"}
        note = check.review(h[:i], pending)
        if i < len(prefix):
            _require(row["tool_calls"] and not note)
            stats["tool_silent"] += 1
    _require(stats["tool_silent"] == turns)
    if report := cart_claim._report(pending):
        stats["parsed"] += 1
        stats["targets"] += int(bool(check._target(report)))
    broad = Counter(stats)
    if note:
        _require(note["turn"] == turns + 1 and note["state"] == "check_only")
        stats["alerts"] += 1
        _measure(record, prefix, pending, note, stats)
        broad["alerts"] += 1
        broad.update(_controls(record, prefix, pending, note, stats))
    usage, _ = audit.trajectory_cost.audit(record)
    return {"counts": stats, "address_control": broad, "total_tokens": usage["total_tokens"]}


def collect():
    screens, labels, checks = audit.dispatch_coverage._checked(_freeze)
    total, address = Counter(), Counter()
    for name, screen in screens.items():
        stats = screen["counts"]
        total.update(stats)
        failed = int(bool(stats["alerts"]) and not labels[name]["passed"])
        total["original_failed_alerts"] += failed
        address.update(screen["address_control"])
        address["original_failed_alerts"] += failed
    return {"version": 2, **checks, "sent": 0, "counts": total, "address_control": address}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never echo input values
        raise SystemExit("Could not verify probe evidence.") from None
