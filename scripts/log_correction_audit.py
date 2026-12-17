"""Count wire-level log quote opportunities without dispatching archived requests.

Freeze every stream first. Original client receipts and matching later requests
are checks of the recorded history only. Neither predicts the edited trajectory.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import trajectory_cost
from triage import (
    coach_feedback,
    decision_review,
    dispatch_draft,
    dispatch_review,
    holmes_io,
    log_arguments,
    log_correction,
    log_recheck,
    log_retry,
    query_arguments,
    query_review,
    tool_evidence,
)


def _require(ok):
    if not ok:
        raise ValueError("inconsistent log correction audit")


def _position(prefix, defects):
    batch = prefix[-1]["tool_calls"]
    note = decision_review.review(prefix)
    _require(note["state"] == "tools")
    raw = [row["function"]["arguments"] for row in batch]
    choice = log_correction._position(note["candidate"], raw, batch=True)
    single = log_correction._position(note["candidate"], raw, batch=False)
    _require(single == (choice if len(batch) == 1 else None))
    if choice is None:
        return None
    draft = dispatch_draft.prepare(prefix, static_checks=True)
    _require(draft.state == "ready" and draft.positions == (choice,) and choice in defects)
    quoted = defects[choice].quoted
    _require(quoted and len(quoted) == len(raw[choice - 1]) + 2)
    dispatch_draft._verify_delta(prefix[-1], draft.message, {choice: quoted})
    after = dispatch_review.plan([*prefix[:-1], draft.message], static_checks=True)
    _require(after.state == "ready" and not after.items and after.turn == note["turn"])
    return choice


def _freeze(messages, counts):
    prefix, rows = [], []
    used = False
    number = 0
    for message in messages:
        prefix.append(message)
        if message["role"] != "assistant" or not (batch := message.get("tool_calls")):
            continue
        counts["batches"] += 1
        counts["calls"] += len(batch)
        defects = {}
        for position, request in enumerate(batch, 1):
            fn = request["function"]
            if fn["name"] == log_retry.TOOL:
                counts["log_calls"] += 1
                if issue := log_arguments.diagnose(fn["arguments"]):
                    defects[position] = issue
        if defects:
            selection = _position(prefix, defects)
            for position, issue in defects.items():
                if not issue.quoted:
                    group = "missing_value"
                elif position != selection:
                    group = "held"
                elif used:
                    group = "past_first"
                else:
                    group = "singleton" if len(batch) == 1 else "with_peer"
                    used = True
                rows.append((number + position, group))
                counts["defects"] += 1
                counts[group] += 1
        number += len(batch)
    counts["investigations"] += 1
    counts["with_defect"] += bool(rows)
    counts["with_candidate"] += used
    return rows


def _overlap(messages, number, target, replies):
    # This suffix is entirely original. Do not splice any edited message into it.
    seen = 0
    for message in messages:
        batch = message.get("tool_calls") or ()
        if seen >= number:
            for row in batch:
                fn = row["function"]
                if fn["name"] != log_retry.TOOL:
                    continue
                actual = query_review._object(fn["arguments"])
                if tool_evidence.parameters_match(log_retry.TOOL, actual, target):
                    comparison = "exact_later" if holmes_io._same_json(actual, target) else "omitted_null_later"
                    visible = log_recheck._observation(row, replies[row["id"]], target)
                    state = visible["state"]
                    _require(state in ("unverified", "repeat_text", "empty", "nonempty"))
                    return {comparison: 1, "later_page_" + state: 1}
        seen += len(batch)
    return {"no_match_later": 1}


def _score(raw, messages, rows, outcomes):
    requests, replies = holmes_io.completed_tools(messages)
    issued = [row["id"] for m in messages for row in m.get("tool_calls") or ()]
    clients = {c["tool_call_id"]: c for c in raw["tool_calls"]}
    _require(len(clients) == len(raw["tool_calls"]) == len(issued))
    _require(clients.keys() == requests.keys() == replies.keys() == set(issued))
    for number, group in rows:
        cid = issued[number - 1]
        req, reply, client = requests[cid], replies[cid], clients[cid]
        _require(query_arguments.receipt_consistent(client, req, reply))
        verified = coach_feedback.supports_hint(req, reply, client, mode=coach_feedback.ARGUMENT_MODE)
        outcomes[group]["verified_error" if verified else "unverified"] += 1
        if group in ("singleton", "with_peer"):
            issue = log_arguments.diagnose(req["function"]["arguments"])
            _require(issue and issue.quoted)
            outcomes[group].update(_overlap(messages, number, issue.params, replies))


def audit():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(tuple(p.name for p in paths) == trajectory_cost.FILES)
    frozen = []
    counts = Counter()
    outcomes = {key: Counter() for key in ("singleton", "with_peer", "past_first", "held", "missing_value")}
    for path in paths:
        raw = holmes_io.read_response(path)
        messages = holmes_io.evidence_history(raw)
        decisions = _freeze(messages, counts)
        frozen.append((raw, messages, decisions))
    for raw, messages, decisions in frozen:
        _score(raw, messages, decisions, outcomes)
    _require(counts["with_candidate"] == counts["singleton"] + counts["with_peer"])
    _require(all(counts[k] == v["verified_error"] + v["unverified"] for k, v in outcomes.items()))
    return {
        "version": 1,
        "wire_only": True,
        "historical_edits_executed": 0,
        "counts": counts,
        "original_outcomes": outcomes,
    }


def main():
    try:
        result = audit()
    except Exception:  # noqa: BLE001 - never emit private details or local paths
        raise SystemExit("Could not verify log correction audit.") from None
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
