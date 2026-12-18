"""Offline log dispatch audit. Count exact failure categories separately from any advice."""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parents[i]) for i in (0, 1)]

import log_argument_envelope_replay as archive
import log_time_pilots as pilots

from scripts import dispatch_comparison
from triage import (
    dispatch_draft,
    holmes_io,
    log_envelope,
    log_retry,
    log_size,
    log_target,
    tool_coach,
)

_FAILURES = (
    "invalid_arguments",
    "time",
    "pod_not_found",
    "repeat_refused",
    "oversized",
    "other_error",
)
_POLICIES = ("default", "static")


def _require(test):
    if not test:
        raise ValueError("inconsistent log coverage")


def _tool_record(messages, calls):
    """Retain tool content and order, with a neutral terminal for local observation."""
    history = [
        row
        if row["role"] == "tool"
        else {k: v for k, v in row.items() if k in ("role", "tool_calls")}
        for row in messages
    ]
    _require(history[-1]["role"] == "assistant" and not history[-1].get("tool_calls"))
    history[-1]["content"] = '{"root_causes":[]}'
    return {"messages": history, "tool_calls": calls, "result": history[-1]["content"]}


def _outcome(call, request, reply):
    try:
        kind, status, time_error = pilots.replay._outcome(call, request, reply)
    except pilots._INVALID:
        if log_target.not_found(call, request, reply):
            return "pod_not_found", "specialized"
        if log_envelope.bound_copy(call, request, reply):
            return call["result"]["status"], "duplicate_copy"
        return "unknown", "unverified"
    if status != "error":
        return status, "strict"
    if time_error:
        return "time", "strict"
    if kind == "invalid_arguments":
        return kind, "strict"
    diagnostic = call["result"]["error"]
    if diagnostic == log_retry.REPEAT_TEXT:
        return "repeat_refused", "strict"
    if log_size.confirmed(call, request, reply):
        return "oversized", "strict"
    return "other_error", "strict"


def _matches(issue, request, notice):
    category = notice.get("category")
    reason = notice.get("reason")
    if issue == "invalid_arguments":
        return category == "arguments" and reason in (
            "unquoted",
            "missing_value",
            "invalid_json",
        )
    if issue == "time":
        field = pilots._bounds(request)
        return (
            field in pilots._REASON
            and category == "log_time"
            and reason == pilots._REASON[field]
        )
    if issue == "pod_not_found":
        return category == "log_target" and reason in (
            "pod_name_gap",
            "pod_delete_event",
        )
    if issue == "repeat_refused":
        return (category, reason) in (
            ("log_retry", "unchanged"),
            ("log_repeat", "same_parameters"),
        )
    return False


def _trace(messages, calls):
    order, baseline = dispatch_comparison._freeze(messages)
    checked, extras = dispatch_comparison._freeze(messages, static_checks=True)
    _require(order == checked)
    prefixes = [i for i, msg in enumerate(messages, 1) if msg["role"] == "assistant"]
    requests, replies = holmes_io.completed_tools(messages)
    returned = {cid: n for n, cid in enumerate(replies, 1)}
    positions = {
        request["id"]: pos
        for pos, request, _ in tool_coach._arrivals(messages, latest_only=False)
    }
    indices = {c["tool_call_id"]: n for n, c in enumerate(calls, 1)}
    _require(
        len(order) == len(calls) == len(indices) and indices.keys() == requests.keys()
    )
    dispatch_comparison._check_target_sources(
        {"tool_calls": calls}, messages, indices, order, extras
    )
    dispatch_comparison._check_repeats(
        {"tool_calls": calls}, messages, indices, order, extras
    )
    for n, (cid, turn, _) in enumerate(order, 1):
        request = requests[cid]
        if request["function"]["name"] != "fetch_pod_logs":
            continue
        issue, evidence = _outcome(calls[indices[cid] - 1], request, replies[cid])
        row = {
            "issued": n,
            "returned": returned[cid],
            "turn": turn,
            "issue": issue,
            "evidence": evidence,
        }
        if issue == "oversized":
            pos = positions[cid]
            _require(
                pos["turn"] == turn
                and pos["issued"] == n
                and turn < pos["visible_from"] <= len(prefixes)
            )
            row["after_reply"] = {
                "visible_from": pos["visible_from"],
                "cap": log_size.confirmed(
                    calls[indices[cid] - 1], request, replies[cid]
                ),
            }
        for key, hints in zip(_POLICIES, (baseline, extras), strict=True):
            hint = hints.get(n, {})
            if issue in _FAILURES and hint:
                if hint["action"] == "preview":
                    draft = dispatch_draft.prepare(
                        messages[: prefixes[turn - 1]], static_checks=key == "static"
                    )
                    _require(
                        draft.state == "ready" and hint["position"] in draft.positions
                    )
                row[key + "_reason"] = hint["reason"]
                row[key + "_prior"] = list(hint["prior"])
                row[key + "_action"] = hint["action"]
            row[key] = (
                "match"
                if _matches(issue, request, hint)
                else "other"
                if hint
                else "none"
            )
        yield row


def _summary(rows):
    failures = [r for r in rows if r["issue"] in _FAILURES]
    total = {
        "logs": len(rows),
        "failures": len(failures),
        "traces_with_failures": len({(r["source"], r["trace"]) for r in failures}),
        "evidence": dict(Counter(r["evidence"] for r in rows)),
        "outcomes": dict(Counter(r["issue"] for r in rows)),
    }
    for policy in _POLICIES:
        total[policy] = {
            "any_on_failure": sum(r[policy] != "none" for r in failures),
            "matching": sum(r[policy] == "match" for r in failures),
            "matching_previews": sum(
                r[policy] == "match" and r.get(policy + "_action") == "preview"
                for r in failures
            ),
            "matched_types": dict(
                Counter(r["issue"] for r in failures if r[policy] == "match")
            ),
            "on_success": sum(
                r[policy] != "none" and r["issue"] == "success" for r in rows
            ),
            "on_no_data": sum(
                r[policy] != "none" and r["issue"] == "no_data" for r in rows
            ),
        }
    return total


def run():
    sources = {
        "pilots": (pilots._tools(raw) for _, raw in pilots._verified()),
        "learning_and_incident": archive._records(),
    }
    rows = []
    per_source = {}
    for source, records in sources.items():
        selected = []
        count = 0
        for count, (messages, calls) in enumerate(records, 1):
            selected.extend(
                {"source": source, "trace": count, **r} for r in _trace(messages, calls)
            )
        per_source[source] = {"traces": count, **_summary(selected)}
        rows.extend(selected)
    return {
        "version": 3,
        "per_source": per_source,
        "all": _summary(rows),
        "failed_calls": [r for r in rows if r["issue"] in _FAILURES],
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except (OSError, *pilots._INVALID):
        sys.exit("Could not verify the dispatch coverage.")
