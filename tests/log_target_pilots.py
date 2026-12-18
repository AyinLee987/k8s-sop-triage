"""Check issue-time Pod target notices against independently linked pilot receipts."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

if not __package__:
    sys.path[:0] = [
        str(Path(__file__).resolve().parent),
        str(Path(__file__).resolve().parents[1]),
    ]
    import log_time_pilots as pilots
else:
    from . import log_time_pilots as pilots

from scripts import dispatch_comparison
from triage import (
    coach_feedback,
    holmes_io,
    log_target,
    query_arguments,
    query_review,
    tool_coach,
)


def _require(condition):
    if not condition:
        raise ValueError("inconsistent target evidence")


def _deleted(row, pod):
    """Check the actual projected row. Never infer deletion from a substring or a Pod mention."""
    owner, _, _ = pod.rpartition("-")
    message = "Deleted pod: " + pod
    if isinstance(row, dict):
        return (
            row.get("type") == "Normal"
            and row.get("reason") == "SuccessfulDelete"
            and row.get("obj") in (owner, "ReplicaSet/" + owner)
            and row.get("msg") == message
        )
    return isinstance(row, str) and re.fullmatch(
        r"\S+ Normal SuccessfulDelete ReplicaSet/"
        + re.escape(owner)
        + r" x[1-9][0-9]*: "
        + re.escape(message),
        row,
    )


def _check_event(call, request, reply, target):
    fn = request["function"]
    _require(fn["name"] == "kubernetes_jq_query")
    _require(query_arguments.receipt_consistent(call, request, reply))
    _require(coach_feedback.bound(request, reply, call))
    params = holmes_io.parse_object(fn["arguments"])
    data = holmes_io.parse_object(call["result"]["data"])
    _require(
        params["kind"] == "events"
        and params["namespace"] == target["namespace"] == "boutique"
    )
    _require(query_review._classify("jq", params, data) == "nonempty")
    _require(data["scope"]["api_version"] == "v1")
    _require(any(_deleted(row, target["pod_name"]) for row in data["results"]))


def _check_name(call, request, reply, target):
    """Independently compare the actual pilot projection with each possible contiguous omission."""
    fn = request["function"]
    _require(
        fn["name"] == "kubernetes_jq_query"
        and query_arguments.receipt_consistent(call, request, reply)
    )
    _require(coach_feedback.bound(request, reply, call))
    params = holmes_io.parse_object(fn["arguments"])
    data = holmes_io.parse_object(call["result"]["data"])
    _require(
        params["kind"] == "pods"
        and params["namespace"] == target["namespace"] == "boutique"
    )
    _require(query_review._classify("jq", params, data) == "nonempty")
    _require(
        data["scope"]["api_version"] == "v1"
        and data["matches_found"] == data["total_items_processed"]
    )
    _require(params["jq_expr"].startswith(".items[] | {name: .metadata.name, "))
    names = [r["name"] for r in data["results"]]
    _require(len(names) == len(set(names)) and target["pod_name"] not in names)
    prefix, part, suffix = target["pod_name"].rsplit("-", 2)
    (peer,) = [
        v for v in names if v.startswith(prefix + "-") and v.endswith("-" + suffix)
    ]
    longer = peer.rsplit("-", 2)[1]
    _require(
        any(
            longer[:i] + longer[i + k :] == part
            for k in (1, 2)
            for i in range(len(longer))
        )
    )


def _rows(messages, archive):
    # Freeze all decisions using only their own message prefixes, before opening the client results.
    order, notices = dispatch_comparison._freeze(messages, static_checks=True)
    requests, replies = holmes_io.completed_tools(messages)
    saved = {call["tool_call_id"]: call for call in archive}
    _require(
        len(order) == len(archive) == len(saved) and saved.keys() == requests.keys()
    )
    returned = {cid: i for i, cid in enumerate(replies, 1)}
    positions = {}
    for pos, req, reply in tool_coach._arrivals(messages, latest_only=False):
        cid = req["id"]
        _require(
            order[pos["issued"] - 1][:2] == (cid, pos["turn"]) and replies[cid] is reply
        )
        positions[pos["issued"]] = {**pos, "returned": returned[cid]}
    for issued, (cid, turn, _) in enumerate(order, 1):
        request = requests[cid]
        note = notices.get(issued, {})
        prior = []
        if note.get("category") == "log_target" or note.get("reason") in (
            "pod_delete_event",
            "pod_name_gap",
        ):
            _require(
                note["category"] == "log_target"
                and note["reason"] in ("pod_delete_event", "pod_name_gap")
            )
            _require(
                note["action"] == "verify"
                and request["function"]["name"] == "fetch_pod_logs"
            )
            _require(note["prior"] and sorted(set(note["prior"])) == note["prior"])
            target = holmes_io.parse_object(request["function"]["arguments"])
            check = (
                _check_event if note["reason"] == "pod_delete_event" else _check_name
            )
            for source in note["prior"]:
                _require(type(source) is int and 1 <= source < issued)
                _require(
                    positions[source]["turn"] < turn
                    and positions[source]["visible_from"] <= turn
                )
                key = order[source - 1][0]
                check(saved[key], requests[key], replies[key], target)
                prior.append(positions[source])
        if request["function"]["name"] != "fetch_pod_logs":
            continue
        call, reply = saved[cid], replies[cid]
        try:
            _, strict, _ = pilots.replay._outcome(call, request, reply)
        except pilots._INVALID:
            strict = "unverified"
        # The targeted check never changes strict receipt counts, even for a proven NotFound.
        found = log_target.not_found(call, request, reply)
        _require(not found or strict == "unverified")
        result = (
            "not_found" if found else "unknown" if strict == "unverified" else "other"
        )
        yield {
            **positions[issued],
            "prior": prior,
            "reason": note["reason"] if prior else None,
            "strict": strict,
            "target": result,
        }


def run():
    counts = {
        k: dict.fromkeys(("not_found", "other", "unknown"), 0)
        for k in ("with_notice", "without_notice")
    }
    strict = dict.fromkeys(("success", "no_data", "error", "unverified"), 0)
    cases = []
    for number, (_, raw) in enumerate(pilots._verified(), 1):
        rows = list(_rows(*pilots._tools(raw)))
        details = []
        for row in rows:
            strict[row["strict"]] += 1
            counts["with_notice" if row["prior"] else "without_notice"][
                row["target"]
            ] += 1
            if row["prior"] or row["strict"] == "unverified":
                details.append(row)
        cases.append({"trace": number, "logs": len(rows), "checks": details})
    return {
        "traces": len(cases),
        "logs": sum(strict.values()),
        "strict": strict,
        **counts,
        "cases": cases,
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except (OSError, *pilots._INVALID):
        sys.exit("Could not verify pilot target evidence.")
