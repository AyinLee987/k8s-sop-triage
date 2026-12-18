"""Verify local checkout exclusion questions against the frozen learning histories."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_log_windows_audit as audit
from triage import cart_claim, cart_decision_review, catalog_answer
from triage import checkout_exclusions as check

_require = audit._require


def _replace(pending, original, updated):
    before = json.dumps(original, ensure_ascii=False)
    after = json.dumps(updated, ensure_ascii=False)
    source = pending["content"]
    _require(source.count(before) == 1)
    changed = {**pending, "content": source.replace(before, after)}
    _require(cart_claim._report(changed))
    return changed


def _controls(record, prefix, pending, note, stats):
    ref = note["source"]
    arrivals = audit.tool_coach._arrivals(prefix, latest_only=False)
    position, request, reply = arrivals[ref["issued"] - 1]
    index = [i for i, m in enumerate(prefix) if m["role"] == "tool"][ref["returned"] - 1]
    _require(reply is prefix[index] and position["visible_from"] == ref["visible_from"])
    records = [r for r in record["tool_calls"] if r["tool_call_id"] == request["id"]]
    _require(len(records) == 1 and cart_decision_review._confirmed(records[0], request, reply))
    stats["verified"] += 1
    endpoints = {turn + 1: i for turn, _, i in audit._completed(prefix, arrivals)}
    at = ref["visible_from"]
    # Keep this final claim fixed only to test its dependency on visible replies.
    _require(check.review(prefix[: endpoints[at]], pending) == dict(note, turn=at))
    _require(not check.review(prefix[: endpoints.get(at - 1, 0)], pending))
    stats["lead"] += note["turn"] - at
    masked = list(prefix)
    masked[index] = {**reply, "status": "error", "content": ""}
    _require(check.review(masked, pending) is None)
    stats["without_page"] += 1
    report = cart_claim._report(pending)
    text = report["unexplained"][int(note["field"].split(".")[1])]
    _require(check.review(prefix, _replace(pending, text, "同一笔订单的各段等待已经核对。")) is None)
    stats["resolved"] += 1
    for item in note["questions"]:
        field = item["field"]
        why = report["not_causes"][int(field.split(".")[1])]["why"]
        changed = _replace(pending, why, why + "。仍无法排除这段等待。")
        new = check.review(prefix, changed)
        _require((new["questions"] if new else []) == [x for x in note["questions"] if x != item])
        stats["qualified"] += 1
    _require(check.review(prefix, pending) == note)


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
        stats["reports_with_range"] = int(any(check._interval(item) for item in report.get("unexplained", ())))
        stats["reports_with_exclusion"] = int(bool(list(check._questions(report))))
    if note:
        _require(note["turn"] == turns + 1 and note["state"] == "check_only")
        stats["alerts"] += 1
        stats["catalog_overlap"] += int(bool(catalog_answer.review(prefix, pending)))
        stats["fields"] += len(note["questions"])
        stats["objects"] += sum(q["objects"] for q in note["questions"])
        stats["dependencies"] += sum(len(q["review"]) for q in note["questions"])
        for key in ("shown", "omitted", "filtered", "relative", "pairs", "possible", "compatible"):
            stats[key] += int(note["source"][key])
        _controls(record, prefix, pending, note, stats)
    usage, _ = audit.trajectory_cost.audit(record)
    return {"counts": stats, "total_tokens": usage["total_tokens"]}


def collect():
    screens, labels, checks = audit.dispatch_coverage._checked(_freeze)
    total = Counter()
    for name, screen in screens.items():
        stats = screen["counts"]
        total.update(stats)
        total["original_failed_alerts"] += int(bool(stats["alerts"]) and not labels[name]["passed"])
    return {"version": 1, **checks, "sent": 0, "counts": total}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - never echo input values
        raise SystemExit("Could not verify checkout exclusion checks.") from None
