"""Reproduce the cart-write timing question from stopped learning messages only."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import decision_log_windows_audit as audit
from triage import (
    cart_claim,
    cart_scope,
    cart_write_timing,
    query_arguments,
    query_review,
    tool_evidence,
    trajectory,
    turn_replay,
)

_require = audit._require


def _without(history, ids):
    kept = []
    for m in history:
        if m["role"] == "tool" and m["tool_call_id"] in ids:
            continue
        if m.get("tool_calls"):
            calls = [r for r in m["tool_calls"] if r["id"] not in ids]
            if not calls:
                continue
            m = {**m, "tool_calls": calls}
        kept.append(m)
    audit.dispatch_review._inventory(kept, complete=True)
    return kept


def _check(record, history, pending, note, stats):
    # These joins occur only after recording the visible-only result.
    archived = {r["tool_call_id"]: r for r in record["tool_calls"]}
    archive_positions = {cid: i for i, cid in enumerate(archived, 1)}
    replies = [m for m in history if m["role"] == "tool"]
    issued = audit.tool_coach._arrivals(history, latest_only=False)
    _require(len(archived) == len(replies) == len(issued) == len(record["tool_calls"]))
    drop = {}
    matched = {}
    for group in ("entries", "pages", "empty_frontend"):
        drop[group] = set()
        for point in note[group]:
            pos, req, reply = issued[point["issued"] - 1]
            _require(all(point[k] == v for k, v in pos.items()) and replies[point["returned"] - 1] is reply)
            saved = archived[req["id"]]
            args = query_review._object(req["function"]["arguments"])
            state, body = turn_replay.visible_body(args, reply, "fetch_pod_logs")
            expected = "no_data" if group == "empty_frontend" else "success"
            _require(state == "verified" and query_arguments.receipt_consistent(saved, req, reply))
            _require(saved["result"]["status"] == expected and "params" in saved["result"])
            _require(not tool_evidence.problem(saved, args, reply, body.strip(), compare_archive=True))
            drop[group].add(req["id"])
            stats["receipts"] += 1
            stats[group] += 1
            if group != "empty_frontend":
                number = archive_positions[req["id"]]
                matched[number] = point
                stats["same_as_return"] += int(number == point["returned"])
                stats["reordered"] += int(point["returned"] != point["issued"])
                stats[group + "_lines"] += len(point["lines"])
            for method, sample in point.get("timings", {}).items():
                stats[method + "_success"] += sample["n"]
    stats["unsupported_cart"] += note["unsupported_cart"]
    previous = cart_scope.inspect(record, trajectory.review(record))
    _require(previous and previous["claim"] + ".cause" == note["field"])
    # The archive order is not necessarily either the issue or receipt
    # order. Bind each earlier note using the original call ID.
    _require(set(matched) == {p["call"] for p in previous["entries"] + previous["pages"]})
    for old in previous["entries"] + previous["pages"]:
        point = matched[old["call"]]
        _require(old["visible_from"] == point["visible_from"])
        if "entries" in old:
            _require("timings" not in point and old["entries"] == len(point["lines"]))
        else:
            _require(old["timings"] == point["timings"])
    stats["prior_match"] += 1

    # The final premise is held fixed only to measure when its sources first
    # exist. Never infer that the investigator held this belief at that time.
    enabled = []
    for turn, _, stop in audit._completed(history, issued):
        if cart_write_timing.review(history[:stop], pending):
            enabled.append(turn + 1)
    _require(enabled and enabled[-1] == note["turn"])
    stats["first_sources"] += enabled[0]
    stats["compatible_prefixes"] += len(enabled)
    stats["report_turn"] += note["turn"]
    for key in ("entries", "pages"):
        _require(not cart_write_timing.review(_without(history, drop[key]), pending))
        stats["without_" + key] += 1
    no_empty = cart_write_timing.review(_without(history, drop["empty_frontend"]), pending)
    _require(no_empty and not no_empty["empty_frontend"] and no_empty["field"] == note["field"])
    stats["empty_not_required"] += 1
    for wording in ("已有加购入口，尚无证据表明加购慢了 300ms", "加购已有入口，GetCart 慢 300ms"):
        report = cart_claim._report(pending)
        report["root_causes"][int(note["field"].split(".")[1])]["cause"] = wording
        changed = {**pending, "content": json.dumps(report)}
        _require(cart_claim._report(changed) == report and not cart_write_timing.review(history, changed))
        stats["changed_premise"] += 1
    _require(cart_write_timing.review(history, pending) == note)


def _freeze(record):
    _require(not audit.grading_feedback.FIELDS.intersection(record))
    _require(type(record.get("num_compactions", 0)) is int and not record.get("num_compactions"))
    messages = audit.holmes_io.evidence_history(record)
    _require(messages and audit.holmes_io.terminal_problem(record, record.get("result")) is None)
    history = messages[:-1]
    turns, _ = audit.dispatch_review._inventory(history, complete=True)
    stats = Counter(answers=1)
    for index, m in enumerate(messages):
        if m["role"] != "assistant":
            continue
        _require("token_count" not in m or audit.holmes_io.valid_counter(m["token_count"]))
        pending = {k: v for k, v in m.items() if k != "token_count"}
        note = cart_write_timing.review(messages[:index], pending)
        if index < len(history):
            _require(m["tool_calls"] and note is None)
            stats["tool_silent"] += 1
    _require(stats["tool_silent"] == turns)
    stats["parsed"] += int(bool(cart_claim._report(pending)))
    if note:
        _require(note["turn"] == turns + 1 and note["state"] == "check_only")
        stats["alerts"] += 1
        _check(record, history, pending, note, stats)
    usage, _ = audit.trajectory_cost.audit(record)
    return {"counts": stats, "total_tokens": usage["total_tokens"]}


def collect():
    rows, labels, checks = audit.dispatch_coverage._checked(_freeze)
    total = Counter()
    for name, row in rows.items():
        total.update(row["counts"])
        total["original_failed_alerts"] += int(bool(row["counts"]["alerts"]) and not labels[name]["passed"])
    return {"version": 1, **checks, "counts": total, "sent": 0}


if __name__ == "__main__":
    try:
        print(json.dumps(collect(), sort_keys=True, allow_nan=False))
    except Exception:  # noqa: BLE001 - no record data or private path in errors
        raise SystemExit("Could not verify the cart timing question.") from None
