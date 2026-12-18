"""Compare pre-dispatch advice with recorded log receipts. No execution, labels or private text."""

from __future__ import annotations

import json
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import dispatch_comparison, trajectory_cost
from triage import (
    coach_feedback,
    grading_feedback,
    holmes_io,
    query_arguments,
    tool_coach,
    tool_evidence,
)

_ALERT = (
    Path(__file__).resolve().parents[1]
    / "results/alert_triage/sop-lab-3/20261209-015248-BoutiqueSlowRequests/incident.json"
)
_TOOL = "fetch_pod_logs"
_TIME_ERROR = "Error fetching logs: Unknown string format: null"
_KINDS = (
    "string_null",
    "json_null",
    "omitted",
    "empty_string",
    "other_value",
    "invalid_arguments",
)


def _require(ok):
    if not ok:
        raise ValueError("inconsistent log evidence")


def _kind(params):
    if "end_time" not in params:
        return "omitted"
    end = params["end_time"]
    if end is None:
        return "json_null"
    if end == "null":
        return "string_null"
    return "empty_string" if end == "" else "other_value"


def _outcome(call, request, reply):
    _require(query_arguments.receipt_consistent(call, request, reply))
    try:
        params = holmes_io.parse_object(request["function"]["arguments"])
    except ValueError:
        # A rejected argument object is not a call with an omitted end time.
        _require(coach_feedback.bound(request, reply, call))
        return "invalid_arguments", "error", False
    saved = call["result"]
    _require(tool_evidence.parameters_match(_TOOL, params, saved["params"]))
    issue, body = tool_evidence.unpack(
        reply["content"], params, request["id"], _TOOL, require_echo=True
    )
    _require(not issue)
    if saved["status"] == "error":
        error = saved["error"]
        _require(
            saved.get("data") in (None, "")
            and body == error.replace("\r\n", "\n") + ":\n\n"
        )
        _require(
            all(
                tool_evidence.agrees_with_error(row, error)
                for row in (saved, call, reply)
            )
        )
        return _kind(params), "error", error == _TIME_ERROR
    _require(not tool_evidence.result_problem(call, params, message=reply))
    _require(body == saved["data"].replace("\r\n", "\n"))
    return _kind(params), saved["status"], False


def _rows(record):
    _require(
        not grading_feedback.FIELDS.intersection(record)
        and record.get("num_compactions", 0) == 0
    )
    messages = holmes_io.evidence_history(record)
    # Each dispatch_review.plan invocation gets the prefix ending at that assistant turn only.
    order, notices = dispatch_comparison._freeze(messages, static_checks=True)
    requests, replies = holmes_io.completed_tools(messages)
    returned = {cid: i for i, cid in enumerate(replies, 1)}
    archive = {call["tool_call_id"]: call for call in record["tool_calls"]}
    _require(
        len(order) == len(archive) == len(record["tool_calls"])
        and archive.keys() == requests.keys()
    )
    for pos, request, reply in tool_coach._arrivals(messages, latest_only=False):
        if request["function"]["name"] != _TOOL:
            continue
        cid = request["id"]
        issued = pos["issued"]
        _require(order[issued - 1][:2] == (cid, pos["turn"]) and replies[cid] is reply)
        kind, status, time_error = _outcome(archive[cid], request, reply)
        notice = notices.get(issued, {})
        row = {
            "turn": pos["turn"],
            "issued": issued,
            "returned": returned[cid],
            "visible_from": pos["visible_from"],
            "status": status,
            "null_time_error": time_error,
            "any_notice": bool(notice),
            "time_notice": notice.get("reason") == "literal_end_time",
        }
        yield kind, row


def _group(paths):
    keys = (
        "calls",
        "success",
        "no_data",
        "error",
        "null_time_error",
        "any_notice",
        "time_notice",
    )
    counts = {k: dict.fromkeys(keys, 0) for k in _KINDS}
    targets = []
    for number, path in enumerate(paths, 1):
        for kind, row in _rows(holmes_io.read_response(path)):
            bucket = counts[kind]
            bucket["calls"] += 1
            bucket[row["status"]] += 1
            for key in ("null_time_error", "any_notice", "time_notice"):
                bucket[key] += int(row[key])
            if kind == "string_null":
                targets.append({"trace": number, **row})
    return {
        "traces": len(paths),
        "logs": sum(b["calls"] for b in counts.values()),
        "by_end": counts,
        "targets": targets,
    }


def _paths():
    paths = trajectory_cost.sources(trajectory_cost.DEFAULT)
    _require(len(paths) == 24 and tuple(p.name for p in paths) == trajectory_cost.FILES)
    for path in (_ALERT, *_ALERT.parents):
        _require(
            not path.is_symlink() and not getattr(path, "is_junction", lambda: False)()
        )
    return paths


def run():
    paths = _paths()
    return {"learn": _group(paths), "incident": _group([_ALERT])}


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        sys.exit("Could not verify the local log replay.")
