"""Replay two synthetic pending batches through pinned Holmes dispatch. No model or cluster."""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from contextlib import nullcontext
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import coach_dispatch, endpoint_controls
from scripts import endpoint_dispatch_repro as addresses
from scripts import query_argument_controls as queries
from scripts import table_column_controls as tables
from triage import (
    coach_feedback,
    dispatch_draft,
    dispatch_review,
    holmes_io,
    log_precision,
    query_review,
    turn_replay,
)

_LOG = "fetch_pod_logs"
_TABLE = "kubernetes_tabular_query"
_JQ = "kubernetes_jq_query"
_SAMPLE = {
    "namespace": "boutique",
    "pod_name": "frontend-synthetic",
    "limit": 12,
    "filter": "synthetic",
    "exclude_filter": "health",
    "start_time": "2025-01-01T00:00:00Z",
    "end_time": "2025-01-01T00:01:00Z",
}


def _require(ok):
    if not ok:
        raise ValueError("unexpected synthetic batch")


def _call(label, name, args):
    return {"id": label, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


def _positions(kind, projections_only):
    edits = (2,) if projections_only else (2, 3)
    return edits + (4,) if kind == "services" else edits


def _inputs(group, *, correct):
    failure, dropped, repaired = group
    table = _call("columns", _TABLE, tables._params(failure))
    address = _call("address", _JQ, addresses._params(addresses._INITIAL))
    peer = _call("peer", _TABLE, queries._params("table"))
    retry = _call("retry", _JQ, addresses._params(addresses._CORRECT if correct else addresses._REPEATED))
    log = _call("log", _LOG, _SAMPLE)
    repair_table = correct and failure["kind"] == "services"
    follow = _call("follow", _TABLE, tables._params(repaired if repair_table else dropped))
    if not correct:
        fn = log["function"]
        fn["arguments"] = fn["arguments"].replace('"synthetic"', "synthetic")
    return addresses._assistant(table, address), addresses._assistant(peer, retry, log, follow)


def _data(folder, template, run, group, label, params, *, correct):
    # Choose only handwritten expressions and digest-checked table fixtures. Never run
    # an expression received from a planner, client record or model.
    if label == "peer":
        fixed = queries._compact(queries._params("table"))
        _require(params == fixed)
        out = queries._reply(folder, template, "table", fixed, True)
        _require(holmes_io.parse_object(out)["rows"] == ["north Pending"])
        return out
    if label in {"columns", "follow"}:
        repair_table = correct and group[0]["kind"] == "services"
        item = group[0 if label == "columns" else 2 if repair_table else 1]
        _require(params == queries._compact(tables._params(item)))
        out = tables._reply(folder, template, item)
        tables._check_reply(item, out)
        return json.dumps(out)
    _require(label in {"address", "retry"})
    expr = (
        addresses._INITIAL if label == "address" else addresses._CORRECT if correct else addresses._REPEATED
    )
    fixed = addresses._params(expr)
    _require(params == queries._compact(fixed))
    return json.dumps(addresses._backend(run, fixed))


def _dispatch(api, request, earlier, backend):
    name = request["function"]["name"]
    executor = api.invoke.__self__.tool_executor
    original = executor.get_tool_by_name
    reached = []
    if name != _LOG:
        fields = queries._params(query_review.TOOLS[name])
        tool = api.tool_type(
            name=name,
            parameters={
                k: {
                    "type": "string",
                    "required": k in {"kind", query_review._FIELD[query_review.TOOLS[name]]},
                }
                for k in fields
            },
            get_parameterized_one_liner=lambda _: "",
        )

        def invoke(params, context):
            _require(context.tool_name == name and context.tool_call_id == request["id"])
            reached.append(context.tool_call_id)
            return api.structured_type(status="success", params=params, data=backend(request["id"], params))

        tool._invoke = invoke
        executor.get_tool_by_name = lambda *a, **kw: tool
    span = SimpleNamespace(start_span=lambda **kw: nullcontext(SimpleNamespace(log=lambda **k: None)))
    try:
        call = api.invoke(coach_dispatch._worker(request), earlier, trace_span=span)
        reply, client = call.to_llm_message(), call.to_client_dict()
        _require(client["tool_call_id"] == request["id"] == reply["tool_call_id"])
        _require(client["tool_name"] == name == reply["name"])
        _require(reached == ([] if name == _LOG else [request["id"]]))
        if name != _LOG:
            _require(coach_feedback.bound(request, reply, client))
        return reply, client
    finally:
        executor.get_tool_by_name = original


@dataclass(frozen=True)
class _Outcome:
    stats: dict
    shared: tuple = field(repr=False)
    log: tuple = field(repr=False)
    projections: tuple = field(repr=False)


def _arm(source, folder, template, run, group, *, adopt, projections_only=False, pool=None):
    _require(not projections_only or adopt)
    repair_log = adopt and not projections_only
    api = coach_dispatch._dispatcher(source, with_log_line=True)
    first, pending = _inputs(group, correct=False)
    baseline = deepcopy((first, pending))
    reads = []
    history = []

    def backend(label, params):
        reads.append(label)
        return _data(folder, template, run, group, label, params, correct=adopt)

    def send(message, original):
        if pool is not None:
            return pool.send(api, original, message, history, backend)
        # All siblings see only the history of completed batches. Deliver replies in reverse.
        pairs = [_dispatch(api, req, list(history), backend) for req in message["tool_calls"]]
        history.extend(client for _, client in pairs)
        return [reply for reply, _ in reversed(pairs)]

    replies = send(first, first)
    prefix = [first, *replies, pending]
    decisions = dispatch_review.plan(prefix)
    _require(
        [item.summary["category"] for item in decisions.items] == ["endpoint", "arguments", "table_columns"]
    )
    draft = dispatch_draft.prepare(prefix, projections_only=projections_only)
    expected = _inputs(group, correct=True)[1]
    if projections_only:
        expected["tool_calls"][2] = deepcopy(pending["tool_calls"][2])
    service = group[0]["kind"] == "services"
    _require(draft.state == "ready" and draft.positions == _positions(group[0]["kind"], projections_only))
    _require(holmes_io._same_json(draft.message, expected))
    effective = draft.message if adopt else pending
    last = send(effective, pending)
    _require((first, pending) == baseline)
    expected_reads = ["columns", "address", "peer", "retry", "follow"]
    if pool is not None:
        # Restore the legacy assertion order by ID only after both actual batches have been recorded.
        by_id = {r["tool_call_id"]: r for r in last}
        _require(len(by_id) == len(last) == 4)
        last = [by_id[req["id"]] for req in reversed(effective["tool_calls"])]
        if pool.reverse:
            expected_reads = ["address", "columns", "follow", "retry", "peer"]
    _require(reads == expected_reads)
    _require(api.counts.backend_calls == int(repair_log))
    _require(len(history) == 6 and len(last) == 4)
    calls = {r["tool_call_id"]: r for r in history}
    log = calls["log"]["result"]
    if adopt:
        # Changing only the worker and leaving the old assistant message must not pass reconciliation.
        _require(not coach_feedback.bound(pending["tool_calls"][1], last[2], calls["retry"]))
        _require(coach_feedback.bound(pending["tool_calls"][3], last[0], calls["follow"]) == (not service))
    issued = effective["tool_calls"]
    old = query_review._object(pending["tool_calls"][2]["function"]["arguments"])
    current = query_review._object(issued[2]["function"]["arguments"])
    _require(old is None)
    if repair_log:
        _require(holmes_io._same_json(current, _SAMPLE))
        state, shown = turn_replay.visible_body(current, last[1], _LOG)
        _require(turn_replay.visible_body(old, last[1], _LOG)[0] != "verified")
        _require(state == "verified" and shown == log["data"])
        _require(
            log["status"] == "success" and log["params"] == _SAMPLE and "synthetic log line" in log["data"]
        )
    else:
        _require(current is None)
        _require(
            log["status"] == "error"
            and coach_feedback.supports_hint(
                pending["tool_calls"][2], last[1], calls["log"], mode=coach_feedback.ARGUMENT_MODE
            )
        )
    data = {k: holmes_io.parse_object(c["result"]["data"]) for k, c in calls.items() if k != "log"}
    table = data["follow"]
    _require(table["count"] == 2 and data["peer"]["rows"] == ["north Pending"])
    targets = tables._target(group[0]["kind"], table)
    _require(targets == (adopt and group[0]["case"] == "service_complete"))
    _require(bool(data["retry"]["stderr"]) != adopt)
    _require(bool(data["columns"]["stderr"]) and bool(data["address"]["stderr"]))
    count = sum(len(row["peers"]) for row in data["retry"]["results"])
    _require(count == (4 if adopt else 0))
    stats = {
        "requests": len(history),
        "outer_success": sum(c["result"]["status"] == "success" for c in history),
        "query_errors": sum(bool(r["stderr"]) for r in data.values()),
        "query_reads": len(reads),
        "log_reads": api.counts.backend_calls,
        "addresses": count,
        "table_rows": table["count"],
        "table_target": int(targets),
    }
    return _Outcome(
        stats,
        (first, replies, pending, issued[0], calls["peer"], last[-1]),
        (issued[2], calls["log"], last[1]),
        (issued[1], calls["retry"], last[2], issued[3], calls["follow"], last[0]),
    )


def _identical(left, right):
    # Each isolated dispatcher owns its status enum type. Compare serialized client
    # records and the actual message text, including field order.
    _require(json.dumps(left, allow_nan=False) == json.dumps(right, allow_nan=False))


def _study(source, folder, template, run, items, *, compare_projections=False, arm=None):
    if arm is None:
        arm = _arm
    groups = {}
    for item in items:
        groups.setdefault(item["case"], []).append(item)
    _require(len(groups) == 4)
    before, after, limited = Counter(), Counter(), Counter()
    for group in groups.values():
        original = arm(source, folder, template, run, group, adopt=False)
        candidate = arm(source, folder, template, run, group, adopt=True)
        _identical(original.shared, candidate.shared)
        before.update(original.stats)
        after.update(candidate.stats)
        if compare_projections:
            selected = arm(source, folder, template, run, group, adopt=True, projections_only=True)
            _identical(selected.shared, original.shared)
            _identical(selected.log, original.log)
            _identical(selected.projections, candidate.projections)
            limited.update(selected.stats)
    _require(
        before
        == {
            "requests": 24,
            "outer_success": 20,
            "query_errors": 12,
            "query_reads": 20,
            "log_reads": 0,
            "addresses": 0,
            "table_rows": 8,
            "table_target": 0,
        }
    )
    _require(
        after
        == {
            "requests": 24,
            "outer_success": 24,
            "query_errors": 8,
            "query_reads": 20,
            "log_reads": 4,
            "addresses": 16,
            "table_rows": 8,
            "table_target": 1,
        }
    )
    report = {"pairs": len(groups), "original": dict(before), "adopted": dict(after)}
    if compare_projections:
        _require(limited == {**after, "outer_success": 20, "log_reads": 0})
        report["projections_only"] = dict(limited)
    return report


def reproduce(source, jq, printer, *, compare_projections=False):
    items = tables._load(printer)
    template = tables.table._template(source)
    with endpoint_controls._verified_jq(jq) as run, tables.table._sandbox(jq) as folder:
        result = _study(source, folder, template, run, items, compare_projections=compare_projections)
    return {
        "version": 2 if compare_projections else 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": log_precision.SHA,
        "jq_version": endpoint_controls._VERSION,
        "printer_sha256": tables._DIGEST,
        **result,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for key in ("source", "jq", "printer", "out"):
        cli.add_argument("--" + key, type=Path, required=True)
    cli.add_argument("--compare-projections", action="store_true", help="also retain malformed log arguments")
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output path")
    try:
        result = reproduce(args.source, args.jq, args.printer, compare_projections=args.compare_projections)
        text = json.dumps(result, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as dest:
            dest.write(text + "\n")
    except Exception:  # noqa: BLE001 - upstream exceptions can contain arguments
        cli.exit(2, "Cannot verify the fixed controls or write their report.\n")
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
