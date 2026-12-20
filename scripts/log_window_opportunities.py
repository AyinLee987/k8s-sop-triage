"""Static upper bounds on observable filter windows, never inferred or replayed execution receipts."""

from __future__ import annotations

import json
from collections import Counter, defaultdict

from scripts import redecision, tool_coach_replay
from triage import (
    decision_windows,
    holmes_io,
    log_control,
    log_handoff,
    log_pages,
    log_preview,
    log_retry_bounds,
    log_severity,
    log_stages,
    tool_evidence,
)
from triage.redecision import require


def shape(window):
    if window.disjoint:
        return "disjoint"
    if window.effective[1] < window.requested[1]:
        return "short_tail"
    return "start_only" if window.effective != window.requested else "whole_seconds"


def _echo(call, reply):
    params = call["result"]["params"]
    meta = {"tool_name": call["tool_name"], "tool_call_id": call["tool_call_id"]}
    text = (
        tool_evidence._ECHO + json.dumps(params) + tool_evidence._END + tool_evidence._META + json.dumps(meta)
    )
    return {k: v for k, v in reply.items() if k != "token_count"} == {
        "role": "tool",
        "name": call["tool_name"],
        "tool_call_id": call["tool_call_id"],
        "content": text + call["result"]["data"],
    }


def classify(row, params, call, reply):
    """Apply only necessary conditions knowable from an archived handoff."""
    if row["state"] not in ("displayed", "empty"):
        return row["state"]
    if row["multiple_containers"]:
        return "multiple"
    if not log_control._identified(params["namespace"], params["pod_name"], log_stages._scope(params)):
        return "target"
    if not 0 < row["total"] <= log_severity._MAX_ROWS:
        return "source_size"
    if any(
        value and not log_retry_bounds._literals(value)
        for value in (params["filter"], params["exclude_filter"])
    ):
        return "pattern"
    if not holmes_io._same_json(params, call["result"]["params"]) or not _echo(call, reply):
        return "echo"
    _, footer = log_preview.split_output(call["result"]["data"].replace("\r\n", "\n"))
    if not footer or not log_pages._time_bounds(params, footer, require_closed=True):
        return "clock"
    if row["state"] == "empty":
        return "empty_after_time" if row["losses"]["time"] else "empty_before_time"
    return "displayed_candidate"


def analyze(history, archive):
    for turn, kind, reason, *_ in details(history, archive):
        yield turn, kind, reason


def details(history, archive):
    """Internal inputs for size estimates. Never serialize per-request data."""
    evidence = log_handoff.inspect(
        {"messages": history, "tool_calls": archive, "result": history[-1]["content"]}
    )
    rows = {r["call"]: r for r in evidence["rows"]} if evidence else {}
    requests, replies = holmes_io.completed_tools(history)
    for slot, turn, name, args in tool_coach_replay._requests(history, archive):
        if name != "fetch_pod_logs":
            continue
        call = archive[slot - 1]
        cid = call["tool_call_id"]
        params = decision_windows.parameters(requests[cid])
        window = decision_windows.compare(params)
        if window is None:
            yield turn, "outside", None, slot, None, 0
            continue
        require(holmes_io._same_json(log_stages.log_parameters(args), params))
        row = rows[slot]
        require(row["turn"] == turn and row["visible_from"] == turn + 1)
        yield (
            turn,
            shape(window),
            classify(row, params, call, replies[cid]),
            slot,
            window,
            row.get("losses", {}).get("time", 0),
        )


def run():
    table = defaultdict(Counter)
    totals = Counter()
    by_batch = defaultdict(set)
    for i, (_, history, archive) in enumerate(redecision.histories()):
        totals["runs"] += 1
        for turn, kind, reason in analyze(history, archive):
            totals["calls"] += 1
            if kind == "outside":
                totals["outside"] += 1
                continue
            table[kind][reason] += 1
            if reason in ("displayed_candidate", "empty_after_time"):
                by_batch[kind + "/" + reason].add((i, turn))
    require((totals["runs"], totals["calls"], totals["outside"]) == (24, 546, 368))
    require(
        {k: v.total() for k, v in table.items()}
        == {"whole_seconds": 155, "disjoint": 9, "short_tail": 12, "start_only": 2}
    )
    for label in ("displayed_candidate", "empty_after_time"):
        batches = set()
        for kind in ("short_tail", "disjoint"):
            batches.update(by_batch.get(kind + "/" + label, ()))
        by_batch["risk/" + label] = batches
    by_batch["risk/both"] = by_batch["risk/displayed_candidate"] | by_batch["risk/empty_after_time"]
    return {
        "totals": totals,
        "by_shape": dict(table),
        "opportunities": {
            k: {"runs": len({i for i, _ in batch}), "batches": len(batch)} for k, batch in by_batch.items()
        },
    }


if __name__ == "__main__":
    try:
        print(json.dumps(run(), sort_keys=True))
    except Exception:  # noqa: BLE001 - never emit private text on error
        raise SystemExit("Unable to verify window opportunities.") from None
